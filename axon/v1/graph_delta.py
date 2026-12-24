"""Copy-on-write graph changes; logical node identifiers remain unchanged.

Published snapshots are read-only by convention. Unchanged model objects are
shared, while containers and traversal caches always belong to one publication.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field

from axon.v1.graph import GraphSnapshot
from axon.v1.link_inputs import RepoLinkInputs, RepoLinkReport
from axon.v1.models import AsyncFlow, EdgeKind, GraphEdge, GraphNode, NodeKind


def edge_key(edge: GraphEdge) -> str:
    """Complete edge identity, including distinct evidence and properties."""
    import json

    return json.dumps(edge.model_dump(mode="json"), sort_keys=True)


@dataclass
class GraphDelta:
    upsert_nodes: dict[str, GraphNode] = field(default_factory=dict)
    remove_node_ids: set[str] = field(default_factory=set)
    add_edges: list[GraphEdge] = field(default_factory=list)
    remove_edge_keys: set[str] = field(default_factory=set)
    unresolved: list[str] | None = None
    diagnostics: list[str] | None = None
    commit: str | None = None
    link_inputs: dict[str, RepoLinkInputs] | None = None
    changed_link_input_repos: set[str] | None = None
    link_reports: dict[str, RepoLinkReport] | None = None
    publication_id: str | None = None
    schema_version: int | None = None
    index_plugins: list[str] | None = None
    async_flows: list[AsyncFlow] | None = None

    def apply(self, base: GraphSnapshot) -> GraphSnapshot:
        nodes = {k: v for k, v in base.nodes.items() if k not in self.remove_node_ids}
        nodes.update(self.upsert_nodes)
        edges = [
            e
            for e in base.edges
            if e.from_id not in self.remove_node_ids
            and e.to_id not in self.remove_node_ids
            and (not self.remove_edge_keys or edge_key(e) not in self.remove_edge_keys)
        ]
        edges.extend(self.add_edges)
        return GraphSnapshot(
            schema_version=base.schema_version
            if self.schema_version is None
            else self.schema_version,
            nodes=nodes,
            edges=edges,
            index_plugins=list(
                base.index_plugins if self.index_plugins is None else self.index_plugins
            ),
            async_flows=deepcopy(
                base.async_flows if self.async_flows is None else self.async_flows
            ),
            unresolved=list(base.unresolved if self.unresolved is None else self.unresolved),
            diagnostics=list(base.diagnostics if self.diagnostics is None else self.diagnostics),
            commit=base.commit if self.commit is None else self.commit,
            link_inputs=deepcopy(
                base.link_inputs if self.link_inputs is None else self.link_inputs
            ),
            link_reports=deepcopy(
                base.link_reports if self.link_reports is None else self.link_reports
            ),
            publication_id=base.publication_id
            if self.publication_id is None
            else self.publication_id,
        )

    @classmethod
    def between(cls, base: GraphSnapshot, target: GraphSnapshot) -> GraphDelta:
        """Diff complete snapshots; changed edges retain all evidence fields."""
        from hashlib import sha256

        # Hold fixed-size fingerprints instead of two serialized copies of all
        # evidence/property payloads. Exact keys are needed only for removals.
        before = {sha256(edge_key(e).encode()).digest(): e for e in base.edges}
        after = {sha256(edge_key(e).encode()).digest(): e for e in target.edges}
        return cls(
            upsert_nodes={k: v for k, v in target.nodes.items() if base.nodes.get(k) != v},
            remove_node_ids=base.nodes.keys() - target.nodes.keys(),
            add_edges=[e for k, e in after.items() if k not in before],
            remove_edge_keys={edge_key(before[key]) for key in before.keys() - after.keys()},
            unresolved=target.unresolved,
            diagnostics=target.diagnostics,
            commit=target.commit,
            link_inputs=target.link_inputs,
            changed_link_input_repos={
                repo
                for repo in base.link_inputs.keys() | target.link_inputs.keys()
                if base.link_inputs.get(repo) != target.link_inputs.get(repo)
            },
            link_reports=target.link_reports,
            publication_id=target.publication_id,
            schema_version=target.schema_version,
            index_plugins=list(target.index_plugins),
            async_flows=deepcopy(target.async_flows),
        )


def lost_cross_repo_links(
    before: GraphSnapshot, after: GraphSnapshot, replaced: set[str]
) -> list[dict[str, str | int]]:
    """Previously resolved call sites that changed targets during retained replay."""

    def location(edge: GraphEdge) -> tuple[str, str, str, int, str, str]:
        return (
            edge.from_id,
            edge.to_id,
            edge.evidence.file,
            edge.evidence.line,
            edge.props.get("operation_location", ""),
            edge.props.get("column", ""),
        )

    resolved = Counter(
        location(edge)
        for edge in after.edges
        if edge.kind == EdgeKind.CALLS_API
        and (target := after.nodes.get(edge.to_id)) is not None
        and target.kind == NodeKind.API_ENDPOINT
    )
    lost: list[dict[str, str | int]] = []
    # Match exact coordinates before accommodating older inputs without columns.
    previous = (edge for edge in before.edges if edge.kind == EdgeKind.CALLS_API)
    for edge in sorted(previous, key=location, reverse=True):
        caller = before.nodes.get(edge.from_id)
        target = before.nodes.get(edge.to_id)
        if (
            caller is None
            or target is None
            or caller.repo_id in replaced
            or caller.id not in after.nodes
            or target.kind != NodeKind.API_ENDPOINT
            or caller.repo_id == target.repo_id
        ):
            continue
        key = location(edge)
        if not key[-1] and not resolved[key]:
            key = next((k for k, n in resolved.items() if n and k[:-1] == key[:-1]), key)
        if resolved[key]:
            resolved[key] -= 1
        else:
            lost.append(
                {
                    "caller_id": caller.id,
                    "caller_repo": caller.repo_id,
                    "target_id": target.id,
                    "file": edge.evidence.file,
                    "line": edge.evidence.line,
                    **({"column": key[-1]} if key[-1] else {}),
                }
            )
    return list(reversed(lost))


def replace_repositories(
    base: GraphSnapshot, incoming: GraphSnapshot, *, repo_ids: set[str] | None = None
) -> GraphSnapshot:
    """Structural replacement only, without mutating base containers or models.

    Publication that needs shared-catalog outbound replay should use
    repository_links.reconcile_repositories, then GraphDelta.between.
    """
    repos = (
        repo_ids
        if repo_ids is not None
        else {n.repo_id for n in incoming.nodes.values() if n.kind == NodeKind.REPO and n.repo_id}
    )
    drop = {k for k, n in base.nodes.items() if n.repo_id in repos}
    nodes = {k: n for k, n in base.nodes.items() if k not in drop}
    nodes.update(incoming.nodes)
    edges = [
        e for e in base.edges if e.from_id not in drop and e.from_id in nodes and e.to_id in nodes
    ]
    edges.extend(e for e in incoming.edges if e.from_id in nodes and e.to_id in nodes)
    retained_repos = any(n.repo_id and n.repo_id not in repos for n in base.nodes.values())
    result = GraphDelta(
        upsert_nodes=incoming.nodes,
        remove_node_ids=drop,
        add_edges=edges,
        remove_edge_keys={edge_key(e) for e in base.edges},
        unresolved=incoming.unresolved,
        diagnostics=incoming.diagnostics,
        commit=incoming.commit,
        link_inputs={
            **{k: v for k, v in base.link_inputs.items() if k not in repos},
            **{k: v for k, v in incoming.link_inputs.items() if k in repos},
        },
        link_reports={
            **{k: v for k, v in base.link_reports.items() if k not in repos},
            **{k: v for k, v in incoming.link_reports.items() if k in repos},
        },
        publication_id=incoming.publication_id or base.publication_id,
        schema_version=(
            max(base.schema_version, incoming.schema_version)
            if retained_repos
            else incoming.schema_version
        ),
    ).apply(base)

    referenced = {endpoint for e in result.edges for endpoint in (e.from_id, e.to_id)}
    result.nodes = {
        key: node
        for key, node in result.nodes.items()
        if node.kind != NodeKind.EXTERNAL_API or node.repo_id or key in referenced
    }
    return result
