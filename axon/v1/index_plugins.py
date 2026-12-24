"""Trusted local extensions for atomic, replayable graph publication."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from axon.v1.graph import GraphSnapshot
from axon.v1.models import EdgeKind, GraphEdge, GraphNode, NodeKind, repo_node_id, service_node_id


@dataclass(frozen=True)
class IndexPlugin:
    """Operator-supplied Python code. Names in snapshots never load code."""

    name: str
    enrich: Callable[[GraphSnapshot], None]

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", self.name) or not callable(
            self.enrich
        ):
            raise ValueError("Invalid index plugin name or entry point")


def native_inputs(snap: GraphSnapshot, plugins: Sequence[IndexPlugin]) -> GraphSnapshot:
    """Discard derived rows before replay. Calls are rebuilt from native link inputs."""
    if not snap.index_plugins:
        if (
            snap.async_flows
            or any("index_plugin" in e.props for e in snap.edges)
            or any("index_plugin" in n.props for n in snap.nodes.values())
        ):
            raise ValueError("Missing index plugin metadata on derived rows")
        return snap
    if snap.index_plugins != [p.name for p in plugins]:
        raise ValueError("Reindex requires the same ordered index plugins or a fresh workspace")
    return GraphSnapshot(
        nodes={key: node for key, node in snap.nodes.items() if "index_plugin" not in node.props},
        edges=[e for e in snap.edges if "index_plugin" not in e.props],
        diagnostics=snap.diagnostics,
        unresolved=snap.unresolved,
        link_reports=snap.link_reports,
        link_inputs=snap.link_inputs,
        commit=snap.commit,
        publication_id=snap.publication_id,
    )


def _site(node: GraphNode | None, file: str, line: int) -> None:
    if (
        node is None
        or node.kind != NodeKind.SYMBOL
        or not file
        or node.file != file
        or line <= 0
        or not node.line_start <= line <= node.line_end
    ):
        raise ValueError("Index plugin evidence must point inside the referenced symbol")


def _check_edge(snap: GraphSnapshot, edge: GraphEdge) -> None:
    source = snap.nodes.get(edge.from_id)
    target = snap.nodes.get(edge.to_id)
    ev = edge.evidence
    if not source or not target or not ev.file or not ev.rule or ev.line <= 0:
        raise ValueError("Index plugin edge needs existing endpoints and file, line and rule")
    if edge.kind == EdgeKind.CALLS_API:
        _site(source, ev.file, ev.line)
        if target.kind not in (NodeKind.API_ENDPOINT, NodeKind.EXTERNAL_API):
            raise ValueError("Expected an API target")
    if "external_provider" in edge.props and (
        edge.kind != EdgeKind.CALLS_API
        or target.kind != NodeKind.EXTERNAL_API
        or not re.fullmatch(r"[\w][\w .-]{0,119}", edge.props["external_provider"])
    ):
        raise ValueError("Expected a plain provider label on an external API call")


def _resolved_sites(snap: GraphSnapshot) -> Counter[tuple[str, str, str, int, str, str]]:
    return Counter(
        (
            edge.from_id,
            edge.to_id,
            edge.evidence.file,
            edge.evidence.line,
            edge.props.get("column", ""),
            edge.props.get("operation_location", ""),
        )
        for edge in snap.edges
        if edge.kind == EdgeKind.CALLS_API
        and (target := snap.nodes.get(edge.to_id)) is not None
        and target.kind == NodeKind.API_ENDPOINT
    )


def _run(snap: GraphSnapshot, plugin: IndexPlugin) -> None:
    # Keep references so that IDs cannot be reused after a transport is retired.
    existing = {id(edge): edge for edge in snap.edges}
    calls = {
        key: edge.model_dump_json()
        for key, edge in existing.items()
        if edge.kind == EdgeKind.CALLS_API
    }
    nodes = set(snap.nodes)
    previous = [flow.model_dump_json() for flow in snap.async_flows]
    resolved = _resolved_sites(snap)
    plugin.enrich(snap)
    if previous != [flow.model_dump_json() for flow in snap.async_flows[: len(previous)]]:
        raise ValueError("Index plugins must preserve previous asynchronous flows")
    for key in snap.nodes.keys() - nodes:
        node = snap.nodes[key]
        if key != node.id or node.kind in (NodeKind.REPO, NodeKind.SERVICE):
            raise ValueError("Index plugins cannot declare ownership")
        if node.kind != NodeKind.EXTERNAL_API and repo_node_id(node.repo_id) not in nodes:
            raise ValueError("Plugin node requires an indexed repository")
        if node.service_id and service_node_id(node.repo_id, node.service_id) not in nodes:
            raise ValueError("Plugin node requires an indexed service")
        node.props["index_plugin"] = plugin.name
    for edge in snap.edges:
        if id(edge) not in existing or (
            id(edge) in calls and edge.model_dump_json() != calls[id(edge)]
        ):
            _check_edge(snap, edge)
            edge.props["index_plugin"] = plugin.name
    for flow in snap.async_flows[len(previous) :]:
        flow.plugin = plugin.name
    snap.dedupe_edges()
    snap.prune_orphaned_externals()
    if resolved - _resolved_sites(snap):
        raise ValueError("Index plugins must preserve resolved API calls")


def enrich_publication(native: GraphSnapshot, plugins: Sequence[IndexPlugin]) -> GraphSnapshot:
    """Publish only after every plugin and downstream validation succeeds."""
    if not plugins:
        return native
    from axon.v1.repository_links import unresolved_messages

    # Reconciliation shares retained objects with the live graph. Detach them
    # before invoking callbacks, without copying locks or populated query caches.
    snap = GraphSnapshot.model_validate_json(native.model_dump_json())
    for plugin in plugins:
        _run(snap, plugin)
    if (
        snap.link_inputs != native.link_inputs
        or snap.link_reports.keys() != native.link_reports.keys()
        or any(
            snap.nodes.get(key) != node
            for key, node in native.nodes.items()
            if node.kind != NodeKind.EXTERNAL_API
        )
    ):
        raise ValueError("Index plugins must preserve native nodes and replay inputs")
    structural = {edge.model_dump_json() for edge in snap.edges if edge.kind != EdgeKind.CALLS_API}
    if any(
        edge.kind != EdgeKind.CALLS_API and edge.model_dump_json() not in structural
        for edge in native.edges
    ):
        raise ValueError("Index plugins must preserve native structural edges")
    snap.index_plugins = [p.name for p in plugins]
    snap.publication_id = native.publication_id
    for flow in snap.async_flows:
        _site(snap.nodes.get(flow.source_id), flow.file, flow.line)
        _site(snap.nodes.get(flow.target_id), flow.target_file, flow.target_line)
    by_repo: dict[str, list[GraphEdge]] = defaultdict(list)
    for edge in snap.edges:
        if edge.from_id not in snap.nodes or edge.to_id not in snap.nodes:
            raise ValueError("Index plugin left a dangling edge")
        if edge.kind == EdgeKind.CALLS_API:
            by_repo[snap.nodes[edge.from_id].repo_id].append(edge)
    previous = {line for report in native.link_reports.values() for line in report.unresolved}
    snap.unresolved = [line for line in native.unresolved if line not in previous]
    for repo, report in snap.link_reports.items():
        report.unresolved = unresolved_messages(snap, by_repo[repo])
        report.coverage = snap.coverage_by_service(repo)
        snap.unresolved.extend(report.unresolved)
    return snap
