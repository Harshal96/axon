"""Read-only, versioned API relationships for the workspace UI and external tools."""

from __future__ import annotations

import hashlib
import json
from collections import deque
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from axon.v1.graph import GraphSnapshot
from axon.v1.linker import base_reference, url_path
from axon.v1.models import (
    AsyncFlow,
    Confidence,
    GraphEdge,
    GraphNode,
    NodeKind,
    call_target_scope,
    endpoint_label,
    is_graphql,
    repo_node_id,
    service_node_id,
)


class Handler(BaseModel):
    id: str
    file: str
    line: int
    end_line: int


class WorkspaceNode(BaseModel):
    id: str
    kind: Literal["repo", "service", "api", "external", "unresolved"]
    label: str
    repo_id: str = ""
    service_id: str = ""
    graph_status: str = ""
    file_degraded: int | None = None
    commit: str = ""
    dirty: str = ""
    provider: str = ""
    handled: bool = False
    handlers: list[Handler] = Field(default_factory=list)


class WorkspaceCall(BaseModel):
    plugin: str = ""
    source_ids: list[str]
    target_id: str
    caller_id: str
    caller: str
    repo_id: str
    service_id: str
    file: str
    line: int
    column: int
    rule: str
    confidence: Confidence
    pinned_legacy: bool


class WorkspaceQuery(BaseModel):
    # A misspelt filter must never silently export the full catalog to a plugin.
    model_config = ConfigDict(extra="forbid")

    target_repo: str | None = Field(None, min_length=1)
    target_service: str | None = Field(None, min_length=1)
    endpoint_id: str | None = Field(None, min_length=1)
    transitive: bool = False


class WorkspaceFlow(AsyncFlow):
    source_repo: str
    source_service: str
    target_repo: str
    target_service: str


class WorkspaceGraph(BaseModel):
    format_version: Literal[1] = 1
    publication_id: str
    query: WorkspaceQuery
    nodes: list[WorkspaceNode]
    calls: list[WorkspaceCall]
    index_plugins: list[str] = Field(default_factory=list)
    async_flows: list[WorkspaceFlow] = Field(default_factory=list)
    limitations: list[str]


def _count(value: str) -> int | None:
    return int(value) if len(value) <= 10 and value.isdecimal() else None


def _owned_node(snap: GraphSnapshot, node: GraphNode) -> WorkspaceNode:
    if node.kind == NodeKind.REPO:
        props = node.props
        degraded = _count(props.get("file_degraded", ""))
        status = props.get("graph_status", "unknown")
        if props.get("graph_unsound") == "true":
            status = "unsound"
        elif degraded and status != "unsound":
            status = "partial"
        return WorkspaceNode(
            id=node.id,
            kind="repo",
            label=node.name or node.repo_id,
            repo_id=node.repo_id,
            graph_status=status,
            file_degraded=degraded,
            commit=props.get("commit", ""),
            dirty=props.get("dirty", "unknown"),
        )
    if node.kind == NodeKind.SERVICE:
        return WorkspaceNode(
            id=node.id,
            kind="service",
            label=node.name or node.service_id,
            repo_id=node.repo_id,
            service_id=node.service_id,
        )
    handlers = [
        Handler(id=h.id, file=h.file, line=h.line_start, end_line=h.line_end)
        for h in sorted(snap.handlers_of(node.id), key=lambda h: h.id)
    ]
    return WorkspaceNode(
        id=node.id,
        kind="api",
        label=endpoint_label(node),
        repo_id=node.repo_id,
        service_id=node.service_id,
        handled=bool(handlers),
        handlers=handlers,
    )


def _external_node(target: GraphNode, edge: GraphEdge) -> WorkspaceNode:
    # External IDs may contain userinfo, query strings or encoded GraphQL URIs.
    # Keep distinct intended scopes without turning a hint into an indexed owner.
    repo, service = call_target_scope(edge, target)
    provider = edge.props.get("external_provider", "")
    key = json.dumps([target.id, repo, service] + ([provider] if provider else [])).encode()
    identity = "external::" + hashlib.sha256(key).hexdigest()
    if target.props.get("kind") == "sdk":
        provider = target.props.get("provider", "")
        return WorkspaceNode(
            id=identity,
            kind="external",
            provider=provider,
            label=f"{provider} {target.name}".strip(),
        )
    if provider:
        return WorkspaceNode(id=identity, kind="external", provider=provider, label=provider)
    if is_graphql(target):
        label = "GraphQL " + (edge.props.get("operation_name") or "unknown")
    else:
        url = (
            edge.props.get("url") or target.props.get("url") or target.props.get("path", "")
        ).strip()
        method = edge.props.get("method") or target.props.get("method") or "ANY"
        # The HTTP linker only removes HTTP(S) and scheme-relative authorities.
        # Other schemes can also contain credentials. Omit those URLs entirely.
        destination = ""
        if url.startswith(("/", "{")) or url.lower().startswith(("http://", "https://")):
            destination = base_reference(url).rsplit("@", 1)[-1] + url_path(url)
        label = f"{method} {destination or target.props.get('call_name') or 'unknown'}"
    if repo or service:
        intended = "::".join(s for s in (repo, service) if s)
        label += f" (intended for {intended})"
    return WorkspaceNode(id=identity, kind="unresolved", label=label)


def _rule(rule: str) -> str:
    if rule.startswith(("base-url:", "path-fallback:")):
        kind, _, ref = rule.partition(":")
        return kind + ":" + ref.partition("?")[0].partition("#")[0].rsplit("@", 1)[-1]
    return rule


def _destinations(snap: GraphSnapshot, query: WorkspaceQuery) -> set[str] | None:
    """Return the selected catalog rows. None alone means the entire workspace."""
    target_repo, target_service, endpoint_id = (
        query.target_repo,
        query.target_service,
        query.endpoint_id,
    )
    if endpoint_id and (target_repo or target_service):
        raise ValueError("Pass endpoint_id alone or select a repository and optional service.")
    if target_service and not target_repo:
        raise ValueError("target_service requires target_repo.")
    if endpoint_id:
        endpoint = snap.nodes.get(endpoint_id)
        if endpoint is None or endpoint.kind != NodeKind.API_ENDPOINT:
            raise LookupError("Unknown indexed endpoint.")
        return {endpoint.id}
    if not target_repo:
        if query.transitive:
            raise ValueError("transitive requires target_repo or endpoint_id.")
        return None
    if repo_node_id(target_repo) not in snap.nodes:
        raise LookupError("Unknown indexed repository.")
    if target_service and service_node_id(target_repo, target_service) not in snap.nodes:
        raise LookupError("Unknown indexed service in this repository.")
    return {
        node.id
        for kind in (NodeKind.REPO, NodeKind.SERVICE, NodeKind.API_ENDPOINT)
        for node in snap.by_kind(kind)
        if node.repo_id == target_repo and (not target_service or node.service_id == target_service)
    }


def workspace_graph(snap: GraphSnapshot, query: WorkspaceQuery) -> WorkspaceGraph:
    selected = _destinations(snap, query)
    owned = (
        {
            node.id
            for kind in (NodeKind.REPO, NodeKind.SERVICE, NodeKind.API_ENDPOINT)
            for node in snap.by_kind(kind)
        }
        if selected is None
        else selected
    )
    pending = deque(n for n in owned if snap.nodes[n].kind == NodeKind.API_ENDPOINT)
    if selected is None:
        pending.extend(n.id for n in snap.by_kind(NodeKind.EXTERNAL_API))

    def add_owner(node: GraphNode) -> None:
        if node.repo_id:
            owned.add(repo_node_id(node.repo_id))
            if node.service_id:
                owned.add(service_node_id(node.repo_id, node.service_id))

    usage = snap.symbol_usage()
    external: dict[str, WorkspaceNode] = {}
    calls: list[WorkspaceCall] = []
    visited: set[str] = set()
    # Follow endpoint IDs, never an aggregate service edge. In particular, two
    # unrelated handlers in the same service cannot create an indirect caller.
    while pending:
        dest = pending.popleft()
        if dest in visited:
            continue
        visited.add(dest)
        target = snap.nodes[dest]
        for edge, caller in snap.inbound_callers(dest):
            source_ids = sorted(usage.endpoint_ids[i] for i in usage.eps.get(caller.id, ()))
            if query.transitive:
                pending.extend(source_ids)
            owned.update(source_ids)
            add_owner(caller)
            target_id = dest
            if target.kind == NodeKind.EXTERNAL_API:
                placeholder = _external_node(target, edge)
                external[placeholder.id] = placeholder
                target_id = placeholder.id
            calls.append(
                WorkspaceCall(
                    plugin=edge.props.get("index_plugin", ""),
                    source_ids=source_ids,
                    target_id=target_id,
                    caller_id=caller.id,
                    caller=caller.props.get("qualified") or caller.name,
                    repo_id=caller.repo_id,
                    service_id=caller.service_id,
                    file=edge.evidence.file or caller.file,
                    line=edge.evidence.line,
                    column=_count(edge.props.get("column", "")) or 0,
                    rule=_rule(edge.evidence.rule),
                    confidence=edge.confidence,
                    pinned_legacy=edge.props.get("relink_status") == "pinned-legacy",
                )
            )

    flows = []
    # A handoff connects two symbols. It cannot establish an API caller
    # or extend the synchronous transitive closure.
    for flow in snap.async_flows:
        source, dest_node = snap.nodes[flow.source_id], snap.nodes[flow.target_id]
        if (
            query.endpoint_id
            or (query.target_repo and query.target_repo != dest_node.repo_id)
            or (query.target_service and query.target_service != dest_node.service_id)
        ):
            continue
        add_owner(source)
        add_owner(dest_node)
        flows.append(
            WorkspaceFlow(
                **flow.model_dump(),
                source_repo=source.repo_id,
                source_service=source.service_id,
                target_repo=dest_node.repo_id,
                target_service=dest_node.service_id,
            )
        )
    for node_id in list(owned):
        if node_id in snap.nodes:
            add_owner(snap.nodes[node_id])
    nodes = [_owned_node(snap, snap.nodes[n]) for n in sorted(owned) if n in snap.nodes]
    nodes.extend(external[n] for n in sorted(external))
    calls.sort(key=lambda c: (c.repo_id, c.file, c.line, c.column, c.caller_id, c.target_id))
    limitations = [
        "Static calls only. Runtime dispatch and callers outside the index are unknown.",
        "Source APIs follow up to 12 helper calls. Confidence describes the final call site.",
    ]
    # Even a repository outside the result can have missing callers.
    repos = snap.by_kind(NodeKind.REPO)
    if any(_owned_node(snap, n).graph_status != "complete" for n in repos):
        limitations.append(
            "Some repositories are partial, unsound or have unknown coverage. "
            "Missing links are unknown. Re-index before relying on these results."
        )
    if any(c.pinned_legacy for c in calls) or any(
        not snap.complete_link_inputs(n.repo_id) for n in repos
    ):
        limitations.append("Some caller inputs need re-indexing. Fresh matching is unknown.")
    return WorkspaceGraph(
        publication_id=snap.publication_id,
        query=query,
        nodes=nodes,
        calls=calls,
        index_plugins=snap.index_plugins,
        async_flows=flows,
        limitations=limitations,
    )
