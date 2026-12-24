"""PR impact: changed files -> changed symbols -> affected APIs/services."""

from __future__ import annotations

import subprocess
from collections import deque
from pathlib import Path

from pydantic import BaseModel, Field

from axon.v1.graph import GraphSnapshot
from axon.v1.graphql_inputs import graphql_dependency_paths
from axon.v1.models import EdgeKind, NodeKind, endpoint_label, is_graphql, repo_node_id
from axon.v1.repository_links import unresolved_messages


class ImpactResult(BaseModel):
    publication_id: str = ""
    indexed_commit: str = ""
    affected_endpoint_ids: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(
        default_factory=lambda: [
            "Indexed graph only; no baseline comparison is performed.",
            "Deleted endpoints absent from the indexed graph cannot be covered without a baseline.",
            "Changed paths alone do not establish checkout freshness or the current revision.",
            "External callers and runtime-only dispatch are unknown.",
        ]
    )
    changed_files: list[str] = Field(default_factory=list)
    changed_symbols: list[str] = Field(default_factory=list)
    direct_apis: list[str] = Field(default_factory=list)
    affected_apis: list[str] = Field(default_factory=list)
    affected_services: list[str] = Field(default_factory=list)
    affected_repos: list[str] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)


def git_changed_files(repo: str | Path, base: str, head: str = "HEAD") -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...{head}"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.strip() for line in out.stdout.splitlines() if line.strip()]


def compute_impact(
    snap: GraphSnapshot, changed_files: list[str], repo_id: str = ""
) -> ImpactResult:
    repo = snap.nodes.get(repo_node_id(repo_id)) if repo_id else None
    if repo_id and repo is None:
        raise ValueError(f"unknown repository: {repo_id}")
    changed = set(changed_files)
    # Changed declarations, resolver registrations and executed documents may
    # live in different files from the caller and handler symbols themselves.
    symbols: list[str] = []
    direct: set[str] = set()
    for node in snap.nodes.values():
        if repo_id and node.repo_id != repo_id:
            continue
        if node.file not in changed:
            continue
        if node.kind == NodeKind.SYMBOL:
            symbols.append(node.id)
    caller_symbols = set(symbols)
    for edge in snap.edges:
        if edge.kind not in (EdgeKind.DEFINES, EdgeKind.HANDLES, EdgeKind.CALLS_API):
            continue
        source = snap.nodes.get(edge.from_id)
        target = snap.nodes.get(edge.to_id)
        if source is None or target is None or (repo_id and source.repo_id != repo_id):
            continue
        if edge.kind == EdgeKind.DEFINES:
            if (
                source.kind == NodeKind.API_SPEC
                and target.kind == NodeKind.API_ENDPOINT
                and (source.file in changed or edge.evidence.file in changed)
            ):
                direct.add(target.id)
        elif is_graphql(target):
            if edge.kind == EdgeKind.HANDLES and (
                edge.evidence.file in changed or edge.props.get("registration_file") in changed
            ):
                direct.add(target.id)
            if edge.kind == EdgeKind.CALLS_API and (
                edge.evidence.file in changed
                or not changed.isdisjoint(graphql_dependency_paths(edge, client_only=True))
            ):
                caller_symbols.add(source.id)
    for sym_id in caller_symbols:
        for ep in snap.endpoint_of_symbol(sym_id):
            direct.add(ep.id)
    # Reverse reachability over the endpoint call graph.
    affected: set[str] = set(direct)
    callers: set[str] = set()
    traversed_pinned_repos: set[str] = set()
    queue: deque[str] = deque(direct)
    while queue:
        cur = queue.popleft()
        for edge, caller_sym in snap.inbound_callers(cur):
            callers.add(caller_sym.id)
            if caller_sym.repo_id and (
                not snap.complete_link_inputs(caller_sym.repo_id)
                or edge.props.get("relink_status") == "pinned-legacy"
            ):
                traversed_pinned_repos.add(caller_sym.repo_id)
            for owner in snap.endpoint_of_symbol(caller_sym.id):
                if owner.id not in affected:
                    affected.add(owner.id)
                    queue.append(owner.id)
    services, repos = set(), set()
    for node_id in affected | callers:
        affected_node = snap.nodes.get(node_id)
        if affected_node is not None and affected_node.repo_id:
            repos.add(affected_node.repo_id)
            if affected_node.service_id:
                services.add(f"{affected_node.repo_id}::{affected_node.service_id}")
    relevant_symbols = caller_symbols | callers
    handlers = {h.id for ep_id in affected for h in snap.handlers_of(ep_id)}
    for handler in handlers:
        relevant_symbols.update(snap.call_closure(handler))
    unresolved = unresolved_messages(
        snap,
        [
            edge
            for edge in snap.edges
            if edge.kind == EdgeKind.CALLS_API
            and (caller := snap.nodes.get(edge.from_id)) is not None
            and (
                caller.id in relevant_symbols
                or (
                    (not repo_id or caller.repo_id == repo_id)
                    and (edge.props.get("owner_file") or edge.evidence.file) in changed
                )
            )
        ],
    )
    multi_repo = len(snap.by_kind(NodeKind.REPO)) > 1
    labels = []
    for ep_id in sorted(affected):
        n = snap.nodes.get(ep_id)
        if n is None:
            labels.append(ep_id)
            continue
        owner_label = f"{n.repo_id}::{n.service_id}" if multi_repo else n.service_id
        labels.append(f"{endpoint_label(n)} ({owner_label})")
    limitations = list(ImpactResult().limitations)
    # The walk proves only participation visible in retained rows. Missing inputs
    # or historical pins elsewhere can also hide callers; they are not affected
    # repo evidence and must not expand affected_repos/affected_endpoint_ids.
    missing_inputs = {
        node.repo_id
        for node in snap.by_kind(NodeKind.REPO)
        if not snap.complete_link_inputs(node.repo_id)
    }
    pinned_repos = {
        snap.nodes[edge.from_id].repo_id
        for edge in snap.edges
        if edge.kind == EdgeKind.CALLS_API
        and edge.from_id in snap.nodes
        and edge.props.get("relink_status") == "pinned-legacy"
    }
    for scope in sorted(traversed_pinned_repos):
        limitations.append(
            f"Known impact traversal uses pinned-legacy evidence from {scope}; "
            f"fresh matching is unknown. Re-index {scope}."
        )
    for scope in sorted(missing_inputs | pinned_repos):
        cause = (
            "retained link inputs missing"
            if scope in missing_inputs
            else "pinned-legacy calls remain"
        )
        limitations.append(
            f"{scope}: {cause}; fresh matching and caller coverage, including "
            f"possibly omitted callers, are unknown. Re-index {scope}. "
            "This does not establish participation in the change."
        )
    return ImpactResult(
        limitations=limitations,
        publication_id=snap.publication_id,
        indexed_commit=repo.props.get("commit", "") if repo else "",
        affected_endpoint_ids=sorted(affected),
        changed_files=sorted(changed),
        changed_symbols=sorted(symbols),
        direct_apis=sorted(direct),
        affected_apis=labels,
        affected_services=sorted(services),
        affected_repos=sorted(repos),
        unresolved=unresolved[:20],
    )


def render_markdown(result: ImpactResult) -> str:
    lines = ["## Axon API impact", ""]
    if not result.affected_apis:
        lines.append("No indexed APIs are affected by this change.")
    else:
        lines.append(f"**{len(result.affected_apis)} affected API(s)**")
        lines.append("")
        lines.extend(f"- `{api}`" for api in result.affected_apis)
    if result.affected_services:
        lines += ["", f"Affected services: {', '.join(result.affected_services)}."]
    if result.changed_files:
        lines += [
            "",
            f"Changed files: {len(result.changed_files)} ({len(result.changed_symbols)} symbols).",
        ]
    if result.unresolved:
        lines += [
            "",
            f"Unresolved outbound calls (need axon.yaml review): {len(result.unresolved)}.",
        ]
    lines += ["", *[f"_Limit: {limit}_" for limit in result.limitations]]
    return "\n".join(lines) + "\n"
