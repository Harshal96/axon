"""In-memory graph snapshot + API-first traversals.

The same query functions serve the memory store, snapshot files loaded by
the CLI/Action, and snapshots hydrated from Neo4j.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, PrivateAttr, field_validator

from axon.v1.diagram import caller_pages, handler_pages, page_at
from axon.v1.link_inputs import PublicationStats, RepoLinkInputs, RepoLinkReport
from axon.v1.models import (
    GRAPH_SCHEMA_VERSION,
    AsyncFlow,
    EdgeKind,
    GraphEdge,
    GraphNode,
    NodeKind,
    check_graph_schema,
    is_graphql,
)


@dataclass
class SnapshotIndex:
    services_by_token: dict[str, list[GraphNode]]
    symbols_by_name: dict[str, list[GraphNode]]
    endpoints_by_service: dict[tuple[str, str], list[GraphNode]]
    endpoints_by_name: dict[str, list[GraphNode]]
    graphql_by_coordinate: dict[str, list[GraphNode]]
    handled_by: dict[str, list[str]]
    files_by_service: dict[tuple[str, str], set[str]]


def service_token(value: str) -> str:
    return " ".join(value.lower().replace("-", " ").replace("_", " ").split())


@dataclass(frozen=True)
class SymbolUsage:
    endpoint_ids: list[str]
    eps: dict[str, frozenset[int]]
    min_depth: dict[str, int]
    min_depth_by_service: dict[str, dict[tuple[str, str], int]]
    callers: dict[str, frozenset[str]]


class GraphSnapshot(BaseModel):
    schema_version: int = GRAPH_SCHEMA_VERSION
    nodes: dict[str, GraphNode] = Field(default_factory=dict)
    edges: list[GraphEdge] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)
    # Parse diagnostics from target code; persisted with publication reports.
    diagnostics: list[str] = Field(default_factory=list)
    commit: str = ""
    link_inputs: dict[str, RepoLinkInputs] = Field(default_factory=dict)
    link_reports: dict[str, RepoLinkReport] = Field(default_factory=dict)
    publication_id: str = ""
    index_plugins: list[str] = Field(default_factory=list)
    async_flows: list[AsyncFlow] = Field(default_factory=list)
    publication_stats: PublicationStats = Field(default_factory=PublicationStats)

    @field_validator("schema_version", mode="before")
    @classmethod
    def _check_schema_version(cls, value: object) -> int:
        return check_graph_schema(value, "graph snapshot")

    def complete_link_inputs(self, repo: str) -> bool:
        inputs = self.link_inputs.get(repo)
        return bool(
            inputs
            and inputs.complete
            and inputs.origin == "prepared"
            and not inputs.pinned
            and not inputs.graphql_calls
        )

    def source_diagnostics(self, repo: str) -> list[str]:
        """Source-generation warnings, with conservative adoption for old snapshots."""
        inputs = self.link_inputs.get(repo)
        if inputs is not None and inputs.structural_diagnostics is not None:
            return list(inputs.structural_diagnostics)
        outbound = {line for report in self.link_reports.values() for line in report.diagnostics}
        repos = {n.repo_id for n in self.nodes.values() if n.kind == NodeKind.REPO}
        result = []
        for line in self.diagnostics:
            if line in outbound:
                continue
            prefix = line.split(":", 1)[0]
            owners = {
                n.repo_id
                for n in self.nodes.values()
                if n.repo_id and (n.file == prefix or n.service_id == prefix)
            }
            # Older aggregates have no explicit owner for some warnings. Retain
            # those conservatively until each possible source has been replaced.
            if repo in owners or not owners or repos == {repo}:
                result.append(line)
        return result

    _kind_cache: dict[NodeKind, list[GraphNode]] = PrivateAttr(default_factory=dict)
    # Lazily built edge indexes; None means dirty. Cleared by add_edge,
    # dedupe_edges, and any direct edges-list mutation (store.save).
    _out_index: dict[str, list[GraphEdge]] | None = PrivateAttr(default=None)
    _in_index: dict[str, list[GraphEdge]] | None = PrivateAttr(default=None)
    _calls_adj: dict[str, list[str]] | None = PrivateAttr(default=None)
    _calls_rev: dict[str, list[str]] | None = PrivateAttr(default=None)
    _api_adj: dict[str, list[tuple[GraphEdge, GraphNode]]] | None = PrivateAttr(default=None)
    _closure_cache: dict[tuple[str, int], dict[str, int]] = PrivateAttr(default_factory=dict)
    _targets_memo: dict[tuple[str, int], frozenset[tuple[str, str]]] = PrivateAttr(
        default_factory=dict
    )

    _snapshot_index: SnapshotIndex | None = PrivateAttr(default=None)

    _usage: SymbolUsage | None = PrivateAttr(default=None)
    _usage_lock: Any = PrivateAttr(default_factory=threading.Lock)

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> GraphSnapshot:
        # Incremental publication copies snapshots; thread locks cannot be copied.
        if memo is None:
            memo = {}
        memo[id(self._usage_lock)] = threading.Lock()
        return super().__deepcopy__(memo)

    def _invalidate_edge_indexes(self) -> None:
        self._snapshot_index = None
        self._usage = None
        self._out_index = None
        self._in_index = None
        self._calls_adj = None
        self._calls_rev = None
        self._api_adj = None
        self._closure_cache.clear()
        self._targets_memo.clear()

    # -- construction ------------------------------------------------------
    def add_node(self, node: GraphNode) -> GraphNode:
        self._snapshot_index = None
        self._usage = None
        self._kind_cache.clear()
        existing = self.nodes.get(node.id)
        if existing is not None:
            # Merge props; first non-empty scalar wins.
            for k, v in node.props.items():
                existing.props.setdefault(k, v)
            if not existing.name:
                existing.name = node.name
            return existing
        self.nodes[node.id] = node
        return node

    def add_edge(self, edge: GraphEdge) -> None:
        self.edges.append(edge)
        if (
            self._snapshot_index is not None
            or self._out_index is not None
            or self._in_index is not None
        ):
            self._invalidate_edge_indexes()

    def prune_orphaned_externals(self) -> None:
        """Refresh graph indexes after linking retargets external placeholders."""
        used = {edge.to_id for edge in self.edges} | {edge.from_id for edge in self.edges}
        self.nodes = {
            key: node
            for key, node in self.nodes.items()
            if node.kind != NodeKind.EXTERNAL_API or key in used
        }
        self._kind_cache.clear()
        self._invalidate_edge_indexes()

    def dedupe_edges(self) -> None:
        seen: set[tuple[str, str, str, int, str, str]] = set()
        out: list[GraphEdge] = []
        for e in self.edges:
            column = e.props.get("column", "") if e.kind == EdgeKind.CALLS_API else ""
            # Alternatives of a conditional document can select the same
            # field from distinct source definitions at one invocation.
            operation = e.props.get("operation_location", "") if column else ""
            key = (e.from_id, e.to_id, e.kind.value, e.evidence.line, column, operation)
            if key not in seen:
                seen.add(key)
                out.append(e)
        self.edges = out
        self._invalidate_edge_indexes()

    # -- indexes ------------------------------------------------------------
    # Built once per snapshot state. Previously _out()/_in() rebuilt the
    # full edge index on every call, which made per-endpoint traversals
    # O(endpoints x edges) and wedged the API server on large graphs.
    def _out(self) -> dict[str, list[GraphEdge]]:
        if self._out_index is None:
            idx: dict[str, list[GraphEdge]] = defaultdict(list)
            for e in self.edges:
                idx[e.from_id].append(e)
            self._out_index = idx
        return self._out_index

    def _in(self) -> dict[str, list[GraphEdge]]:
        if self._in_index is None:
            idx: dict[str, list[GraphEdge]] = defaultdict(list)
            for e in self.edges:
                idx[e.to_id].append(e)
            self._in_index = idx
        return self._in_index

    def _build_call_adjacency(self) -> None:
        """CALLS-only forward/reverse adjacency plus per-symbol API targets."""
        calls_adj: dict[str, list[str]] = defaultdict(list)
        calls_rev: dict[str, list[str]] = defaultdict(list)
        api_adj: dict[str, list[tuple[GraphEdge, GraphNode]]] = defaultdict(list)
        for e in self.edges:
            if e.kind == EdgeKind.CALLS:
                calls_adj[e.from_id].append(e.to_id)
                calls_rev[e.to_id].append(e.from_id)
            elif e.kind == EdgeKind.CALLS_API:
                target = self.nodes.get(e.to_id)
                if target is not None:
                    api_adj[e.from_id].append((e, target))
        self._calls_adj = calls_adj
        self._calls_rev = calls_rev
        self._api_adj = api_adj

    def _targets_within(self, sym: str, k: int) -> frozenset[tuple[str, str]]:
        """(caller_sym, target_id) CALLS_API pairs reachable within k CALLS hops.

        Memoized on (sym, k): shared library subtrees are computed once
        per remaining depth instead of once per endpoint handler.
        Recursion depth is bounded by k (<= 12 by callers).
        """
        if self._api_adj is None:
            self._build_call_adjacency()
        assert self._calls_adj is not None and self._api_adj is not None
        key = (sym, k)
        if key in self._targets_memo:
            return self._targets_memo[key]
        result: set[tuple[str, str]] = {
            (sym, target.id) for _e, target in self._api_adj.get(sym, [])
        }
        if k > 0:
            for callee in self._calls_adj.get(sym, []):
                result |= self._targets_within(callee, k - 1)
        frozen = frozenset(result)
        self._targets_memo[key] = frozen
        return frozen

    def by_kind(self, kind: NodeKind) -> list[GraphNode]:
        if kind not in self._kind_cache:
            self._kind_cache[kind] = sorted(
                (n for n in self.nodes.values() if n.kind == kind),
                key=lambda n: n.id,
            )
        return self._kind_cache[kind]

    def snapshot_index(self) -> SnapshotIndex:
        if self._snapshot_index is None:
            services: dict[str, list[GraphNode]] = defaultdict(list)
            symbols: dict[str, list[GraphNode]] = defaultdict(list)
            endpoints: dict[tuple[str, str], list[GraphNode]] = defaultdict(list)
            names: dict[str, list[GraphNode]] = defaultdict(list)
            coordinates: dict[str, list[GraphNode]] = defaultdict(list)
            handled: dict[str, list[str]] = defaultdict(list)
            files: dict[tuple[str, str], set[str]] = defaultdict(set)
            for node in self.nodes.values():
                if node.file:
                    files[(node.repo_id, node.service_id)].add(node.file)
                if node.kind == NodeKind.SERVICE:
                    for alias in {
                        service_token(node.service_id),
                        service_token(node.name),
                        service_token(f"{node.repo_id}::{node.service_id}"),
                    } - {""}:
                        services[alias].append(node)
                elif node.kind == NodeKind.SYMBOL:
                    qualified = node.props.get("qualified", "")
                    for alias in {
                        node.name.lower(),
                        qualified.lower(),
                        qualified.rsplit(".", 1)[-1].lower(),
                    } - {""}:
                        symbols[alias].append(node)
                elif node.kind == NodeKind.API_ENDPOINT:
                    endpoints[(node.repo_id, node.service_id)].append(node)
                    if is_graphql(node):
                        if coordinate := node.props.get("coordinate"):
                            coordinates[coordinate].append(node)
                        continue
                    for alias in {
                        node.props.get("path", "").lower(),
                        node.props.get("operation_id", "").lower(),
                    } - {""}:
                        names[alias].append(node)
            for edge in self.edges:
                if edge.kind == EdgeKind.HANDLES:
                    handled[edge.from_id].append(edge.to_id)
            self._snapshot_index = SnapshotIndex(
                dict(services),
                dict(symbols),
                dict(endpoints),
                dict(names),
                dict(coordinates),
                dict(handled),
                dict(files),
            )
        return self._snapshot_index

    # -- lookups --------------------------------------------------------------
    def find_endpoints(self, query: str) -> list[GraphNode]:
        q = query.strip().lower()
        scored: list[tuple[int, GraphNode]] = []
        for n in self.by_kind(NodeKind.API_ENDPOINT):
            hay = " ".join(
                [
                    n.id,
                    n.name,
                    n.props.get("path", ""),
                    n.props.get("operation_id", ""),
                    n.props.get("method", ""),
                    n.props.get("coordinate", ""),
                    n.service_id,
                ]
            ).lower()
            if q and q in hay:
                score = 3 if n.props.get("path", "").lower() == q else 2
                if n.props.get("operation_id", "").lower() == q:
                    score = 3
                if n.props.get("coordinate") == query.strip():
                    score = 3
                scored.append((score, n))
            elif q and all(part in hay for part in q.split() if len(part) > 1):
                scored.append((1, n))
        scored.sort(key=lambda t: (-t[0], t[1].id))
        return [n for _, n in scored]

    def find_symbols(self, query: str) -> list[GraphNode]:
        q = query.strip().lower()
        out = []
        for n in self.by_kind(NodeKind.SYMBOL):
            if q in n.name.lower() or q in n.props.get("qualified", "").lower():
                out.append(n)
        out.sort(key=lambda n: (n.name.lower() != q, n.id))
        return out

    # -- traversal helpers ------------------------------------------------------
    def handlers_of(
        self, endpoint_id: str, _in: dict[str, list[GraphEdge]] | None = None
    ) -> list[GraphNode]:
        inn = self._in() if _in is None else _in
        ids = dict.fromkeys(
            e.from_id for e in inn.get(endpoint_id, []) if e.kind == EdgeKind.HANDLES
        )
        return [self.nodes[sid] for sid in ids if sid in self.nodes]

    def handler_of(
        self, endpoint_id: str, _in: dict[str, list[GraphEdge]] | None = None
    ) -> GraphNode | None:
        handlers = self.handlers_of(endpoint_id, _in)
        return handlers[0] if handlers else None

    def resolution_report(self, repo_id: str = "") -> dict[str, dict[str, Any]]:
        """Coverage plus unresolved evidence buckets, including empty services."""
        coverage = self.coverage_by_service(repo_id)
        out: dict[str, dict[str, Any]] = {}
        for service in self.by_kind(NodeKind.SERVICE):
            if repo_id and service.repo_id != repo_id:
                continue
            cov = coverage.get(
                service.service_id if repo_id else f"{service.repo_id}::{service.service_id}",
                {
                    "endpoints": 0,
                    "with_handler": 0,
                    "outbound_resolved": 0,
                    "outbound_external": 0,
                },
            )
            out[service.service_id if repo_id else f"{service.repo_id}::{service.service_id}"] = {
                **cov,
                "handler_percent": round(100 * cov["with_handler"] / cov["endpoints"], 1)
                if cov["endpoints"]
                else 0,
                "unresolved_rules": {},
                "zero_endpoints": not bool(cov["endpoints"]),
                "pinned_legacy": 0,
                "fresh_matching_unknown": not self.complete_link_inputs(service.repo_id),
            }
        for edge in self.edges:
            caller = self.nodes.get(edge.from_id)
            if (
                edge.kind == EdgeKind.CALLS_API
                and caller
                and (not repo_id or caller.repo_id == repo_id)
            ):
                key = caller.service_id if repo_id else f"{caller.repo_id}::{caller.service_id}"
                if key in out and (
                    caller.repo_id not in self.link_inputs
                    or edge.props.get("relink_status") == "pinned-legacy"
                ):
                    out[key]["pinned_legacy"] += 1
                    out[key]["fresh_matching_unknown"] = True
            target = self.nodes.get(edge.to_id)
            if (
                edge.kind != EdgeKind.CALLS_API
                or target is None
                or target.kind != NodeKind.EXTERNAL_API
                or target.props.get("kind") == "sdk"
                or edge.props.get("external_provider")
            ):
                continue
            caller = self.nodes.get(edge.from_id)
            if caller is None or (repo_id and caller.repo_id != repo_id):
                continue
            key = caller.service_id if repo_id else f"{caller.repo_id}::{caller.service_id}"
            if key in out and caller.props.get("owner_kind") != "client":
                buckets = out[key]["unresolved_rules"]
                buckets[edge.evidence.rule] = buckets.get(edge.evidence.rule, 0) + 1
        return out

    def coverage_by_service(self, repo_id: str = "") -> dict[str, dict[str, int]]:
        """Per-service link coverage: endpoints with a handler, and
        outbound CALLS_API edges split resolved vs ExternalApi.

        Cheap edge counts (no closure walks), so this is safe to run on
        every index result even for very large graphs.
        """
        handled = {e.to_id for e in self.edges if e.kind == EdgeKind.HANDLES}
        out: dict[str, dict[str, int]] = {}
        for ep in self.by_kind(NodeKind.API_ENDPOINT):
            if repo_id and ep.repo_id != repo_id:
                continue
            cov = out.setdefault(
                ep.service_id if repo_id else f"{ep.repo_id}::{ep.service_id}",
                {
                    "endpoints": 0,
                    "with_handler": 0,
                    "outbound_resolved": 0,
                    "outbound_external": 0,
                },
            )
            cov["endpoints"] += 1
            if ep.id in handled:
                cov["with_handler"] += 1
        for e in self.edges:
            if e.kind != EdgeKind.CALLS_API:
                continue
            caller = self.nodes.get(e.from_id)
            target = self.nodes.get(e.to_id)
            if caller is None or target is None:
                continue
            if caller.props.get("owner_kind") == "client":
                continue
            if repo_id and caller.repo_id != repo_id:
                continue
            cov = out.setdefault(
                caller.service_id if repo_id else f"{caller.repo_id}::{caller.service_id}",
                {
                    "endpoints": 0,
                    "with_handler": 0,
                    "outbound_resolved": 0,
                    "outbound_external": 0,
                },
            )
            if target.props.get("kind") == "sdk" or e.props.get("external_provider"):
                cov["external_dependencies"] = cov.get("external_dependencies", 0) + 1
                continue
            if target.kind == NodeKind.API_ENDPOINT:
                cov["outbound_resolved"] += 1
            else:
                cov["outbound_external"] += 1
        return out

    def call_closure(self, start_symbol_id: str, max_depth: int = 12) -> dict[str, int]:
        """BFS over Symbol -CALLS-> Symbol. Returns {symbol_id: depth}.

        Memoized per (symbol, max_depth); callers get a copy.
        """
        key = (start_symbol_id, max_depth)
        if key in self._closure_cache:
            return dict(self._closure_cache[key])
        out = self._out()
        depths: dict[str, int] = {start_symbol_id: 0}
        queue: deque[tuple[str, int]] = deque([(start_symbol_id, 0)])
        while queue:
            cur, d = queue.popleft()
            if d >= max_depth:
                continue
            for e in out.get(cur, []):
                if e.kind == EdgeKind.CALLS and e.to_id not in depths:
                    depths[e.to_id] = d + 1
                    queue.append((e.to_id, d + 1))
        self._closure_cache[key] = depths
        return dict(depths)

    def outbound_calls(
        self, endpoint_id: str, *, all_sites: bool = False
    ) -> list[tuple[GraphEdge, GraphNode]]:
        """Return reachable calls, with one representative per pair by default."""
        handlers = self.handlers_of(endpoint_id)
        if not handlers:
            return []
        if self._api_adj is None:
            self._build_call_adjacency()
        assert self._api_adj is not None
        found: list[tuple[GraphEdge, GraphNode]] = []
        pairs = set().union(*(self._targets_within(h.id, 12) for h in handlers))
        for sym_id in {sym for sym, _ in pairs}:
            seen: set[str] = set()
            for edge, target in self._api_adj.get(sym_id, []):
                if (sym_id, target.id) not in pairs or target.id == endpoint_id:
                    continue
                if not all_sites and target.id in seen:
                    continue
                seen.add(target.id)
                found.append((edge, target))
        found.sort(key=lambda t: (t[1].id, t[0].from_id, t[0].evidence.file, t[0].evidence.line))
        return found

    def outbound_endpoints(self, endpoint_id: str, transitive: bool = False) -> list[GraphNode]:
        direct = list({t.id: t for _, t in self.outbound_calls(endpoint_id)}.values())
        if not transitive:
            return direct
        seen = {endpoint_id}
        result: list[GraphNode] = []
        queue: deque[str] = deque(n.id for n in direct)
        while queue:
            cur = queue.popleft()
            if cur in seen:
                continue
            seen.add(cur)
            node = self.nodes.get(cur)
            if node is not None:
                result.append(node)
                if node.kind == NodeKind.API_ENDPOINT:
                    queue.extend(t.id for _, t in self.outbound_calls(cur))
        return result

    def inbound_callers(self, endpoint_id: str) -> list[tuple[GraphEdge, GraphNode]]:
        """Symbols that call this endpoint, with their owning endpoint if any."""
        inn = self._in()
        found = []
        for e in inn.get(endpoint_id, []):
            if e.kind == EdgeKind.CALLS_API:
                caller = self.nodes.get(e.from_id)
                if caller is not None:
                    found.append((e, caller))
        found.sort(key=lambda t: t[1].id)
        return found

    def symbol_usage(self) -> SymbolUsage:
        """Lazily invert bounded handler closures without retaining closure caches."""
        if self._usage is not None:
            return self._usage
        with self._usage_lock:
            if self._usage is not None:
                return self._usage
            started = time.perf_counter()
            if self._calls_adj is None:
                self._build_call_adjacency()
            assert self._calls_adj is not None and self._calls_rev is not None
            endpoints = self.by_kind(NodeKind.API_ENDPOINT)
            incoming = self._in()
            eps: dict[str, set[int]] = defaultdict(set)
            minimum: dict[str, int] = {}
            by_service: dict[str, dict[tuple[str, str], int]] = defaultdict(dict)
            closures: dict[str, dict[str, int]] = {}
            for index, endpoint in enumerate(endpoints):
                for handler in self.handlers_of(endpoint.id, incoming):
                    if handler.id not in closures:
                        closure = {handler.id: 0}
                        queue = deque([handler.id])
                        while queue:
                            current = queue.popleft()
                            depth = closure[current]
                            if depth >= 12:
                                continue
                            for child in self._calls_adj.get(current, []):
                                if child not in closure:
                                    closure[child] = depth + 1
                                    queue.append(child)
                        closures[handler.id] = closure
                    for symbol, depth in closures[handler.id].items():
                        eps[symbol].add(index)
                        minimum[symbol] = min(minimum.get(symbol, 13), depth)
                        service = (endpoint.repo_id, endpoint.service_id)
                        by_service[symbol][service] = min(
                            by_service[symbol].get(service, 13), depth
                        )
            self._usage = SymbolUsage(
                [endpoint.id for endpoint in endpoints],
                {symbol: frozenset(ids) for symbol, ids in eps.items()},
                minimum,
                dict(by_service),
                {symbol: frozenset(ids) for symbol, ids in self._calls_rev.items()},
            )
            logging.getLogger(__name__).info(
                "Function usage index built in %.3fs: %d symbols, %d entries",
                time.perf_counter() - started,
                len(eps),
                sum(map(len, eps.values())),
            )
            return self._usage

    def endpoint_of_symbol(self, symbol_id: str) -> list[GraphNode]:
        """Endpoints whose handler closure contains this symbol.

        One reverse BFS from the symbol (callers within depth 12)
        instead of a forward closure per endpoint: symbol is in
        closure(handler) iff handler reaches it, i.e. handler is in
        the symbol's reverse closure at the same distance bound.
        """
        if self._calls_rev is None:
            self._build_call_adjacency()
        assert self._calls_rev is not None
        ancestors: dict[str, int] = {symbol_id: 0}
        queue: deque[tuple[str, int]] = deque([(symbol_id, 0)])
        while queue:
            cur, d = queue.popleft()
            if d >= 12:
                continue
            for caller in self._calls_rev.get(cur, []):
                if caller not in ancestors:
                    ancestors[caller] = d + 1
                    queue.append((caller, d + 1))
        handled = self.snapshot_index().handled_by
        endpoint_ids = {ep for sid in ancestors for ep in handled.get(sid, [])}
        return [self.nodes[eid] for eid in sorted(endpoint_ids) if eid in self.nodes]

    def api_graph(
        self,
        endpoint_id: str,
        depth: int = 2,
        max_symbols: int = 80,
        max_callers: int = 50,
        max_owners_per_caller: int = 4,
        graph_page: int = 0,
    ) -> dict[str, Any]:
        """Bounded ego-graph; outbound paths are admitted whole or omitted.

        Traversal metadata counts reachable symbols/callers before truncation.
        The caller band has an independent hard budget of 80 nodes, and the
        outbound target band is bounded by the symbol budget as well.
        Positive graph_page selects an expanded page with fixed budgets.
        """
        ep = self.nodes.get(endpoint_id)
        if ep is None:
            return {
                "endpoint": None,
                "nodes": [],
                "edges": [],
                "truncated": False,
                "total_symbols": 0,
                "total_callers": 0,
            }
        max_symbols = max(1, min(max_symbols, 500))
        max_callers = max(0, min(max_callers, 80))
        max_owners_per_caller = max(0, min(max_owners_per_caller, 10))
        nodes: dict[str, GraphNode] = {ep.id: ep}
        edges: dict[tuple[str, str, str], dict[str, Any]] = {}
        truncated = False

        def link(a: str, b: str, kind: str, sites: list[GraphEdge] | None = None) -> None:
            key = (a, b, kind)
            if key not in edges and a in nodes and b in nodes:
                edges[key] = {"from_id": a, "to_id": b, "kind": kind}
                if sites:
                    edges[key]["sites"] = [site.model_dump(mode="json") for site in sites]

        handlers = self.handlers_of(endpoint_id)
        out = self._out()
        # Multi-source BFS provides deterministic shortest path predecessors.
        parents: dict[str, str | None] = {h.id: None for h in handlers}
        distances = {h.id: 0 for h in handlers}
        queue = deque(parents)
        while queue:
            cur = queue.popleft()
            if distances[cur] >= 12:
                continue
            for edge in sorted(out.get(cur, []), key=lambda e: (e.to_id, e.kind)):
                if edge.kind != EdgeKind.CALLS or edge.to_id in parents:
                    continue
                if edge.to_id not in self.nodes:
                    continue
                parents[edge.to_id] = cur
                distances[edge.to_id] = distances[cur] + 1
                queue.append(edge.to_id)
        outbound = self.outbound_calls(endpoint_id)
        page_info: dict[str, int | bool] = {}
        internal_calls: set[tuple[str, str]] | None = None
        if graph_page > 0:
            page, number, more = page_at(handler_pages(parents, out, outbound), graph_page)
            selected = page.symbols
            internal_calls = page.calls
            accepted_outbound = page.outbound
        else:
            selected = {h.id for h in handlers[:max_symbols]}
            accepted_outbound = []
            target_ids: set[str] = set()
            for edge, target in sorted(
                outbound,
                key=lambda pair: (distances.get(pair[0].from_id, 13), pair[1].id, pair[0].from_id),
            ):
                spine: set[str] = set()
                ancestor: str | None = edge.from_id
                while ancestor is not None and ancestor in parents:
                    spine.add(ancestor)
                    ancestor = parents[ancestor]
                if (
                    not spine
                    or len(selected | spine) > max_symbols
                    or (target.id not in target_ids and len(target_ids) >= max_symbols)
                ):
                    truncated = True
                    continue
                selected |= spine
                target_ids.add(target.id)
                accepted_outbound.append((edge, target))
            # Fill with shallow helpers only after preserving outbound spines.
            display_depth = min(12, max(1, depth * 3))
            for sid in parents:
                if len(selected) >= max_symbols:
                    break
                parent = parents[sid]
                if distances[sid] <= display_depth and (parent is None or parent in selected):
                    selected.add(sid)
            truncated |= len(selected) < len(parents)
        for sid in parents:
            if sid in selected:
                nodes[sid] = self.nodes[sid]
        for handler in handlers:
            link(handler.id, ep.id, "HANDLES")
        for sid in parents:
            if sid not in selected:
                continue
            for edge in out.get(sid, []):
                if internal_calls is not None and (sid, edge.to_id) not in internal_calls:
                    continue
                if edge.kind == EdgeKind.CALLS and edge.to_id in selected:
                    link(sid, edge.to_id, "CALLS")
        call_sites: dict[tuple[str, str], list[GraphEdge]] = {}
        for sid in {e.from_id for e, _ in accepted_outbound}:
            for site in out.get(sid, []):
                if site.kind == EdgeKind.CALLS_API:
                    call_sites.setdefault((sid, site.to_id), []).append(site)
        for edge, target in accepted_outbound:
            nodes[target.id] = target
            link(edge.from_id, target.id, "CALLS_API", call_sites.get((edge.from_id, target.id)))

        callers = self.inbound_callers(endpoint_id)
        inbound_sites: dict[str, list[GraphEdge]] = {}
        for site, caller in callers:
            inbound_sites.setdefault(caller.id, []).append(site)
        caller_ids = list(inbound_sites)
        if graph_page > 0:
            chosen, caller_number, caller_more = page_at(
                caller_pages(caller_ids, self.endpoint_of_symbol), graph_page
            )
            page_info = {"page": max(number, caller_number), "has_more": more or caller_more}
            truncated = number > 1 or caller_number > 1 or more or caller_more
        else:
            chosen = {}
            band = set(caller_ids[:max_callers])
            for sid in caller_ids[:max_callers]:
                chosen[sid] = []
                owners = self.endpoint_of_symbol(sid)
                if len(owners) > max_owners_per_caller:
                    truncated = True
                for owner in owners[:max_owners_per_caller]:
                    if owner.id not in band and len(band) >= 80:
                        truncated = True
                        continue
                    band.add(owner.id)
                    chosen[sid].append(owner)
            truncated |= len(chosen) < len(caller_ids)
        for sid, owners in chosen.items():
            nodes[sid] = self.nodes[sid]
            link(sid, ep.id, "CALLS_API", inbound_sites[sid])
            for owner in owners:
                nodes[owner.id] = owner
                link(owner.id, sid, "HANDLES_CHAIN")
        svc = self.nodes.get(f"service::{ep.repo_id}::{ep.service_id}")
        if svc is not None:
            nodes[svc.id] = svc
            link(svc.id, ep.id, "EXPOSES")
        for source in {a for a, _, _ in edges}:
            for edge in out.get(source, []):
                item = edges.get((source, edge.to_id, edge.kind))
                if item is None:
                    continue
                if is_graphql(nodes[edge.to_id]) and edge.kind in {
                    EdgeKind.CALLS_API,
                    EdgeKind.HANDLES,
                }:
                    # The graph draws a pair once. Keep evidence for one execution on the pair.
                    if "evidence" not in item:
                        item["evidence"] = edge.evidence.model_dump()
                        item["props"] = edge.props.copy()
                elif edge.evidence.rule.startswith("framework:"):
                    item["evidence"] = edge.evidence.model_dump()
        return {
            "endpoint": ep.model_dump(mode="json"),
            "nodes": [n.model_dump(mode="json") for n in nodes.values()],
            "edges": list(edges.values()),
            "truncated": truncated,
            "total_symbols": len(parents),
            "total_callers": len(caller_ids),
            **page_info,
        }
