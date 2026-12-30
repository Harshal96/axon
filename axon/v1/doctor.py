"""Static setup checks; target code and build files are never executed."""

import ast
import re
import warnings
from pathlib import Path
from typing import Any

from axon.v1.graph import GraphSnapshot
from axon.v1.graphql_schema import build_schemas
from axon.v1.indexer import _is_spec, _is_test_path, collect_files
from axon.v1.parse_graphql import parse_graphql
from axon.v1.servicemap import ServiceMap, load_service_map, owner_of
from axon.v1.source_languages import GRAPHQL_SUFFIXES
from axon.v1.swagger import parse_swagger_file


def _client_dependencies(root: Path, files: list[str]) -> tuple[set[str], str]:
    imports: set[str] = set()
    build_text = []
    for rel in files:
        path = root / rel
        if path.name in {"BUILD", "BUILD.bazel"}:
            build_text.append(path.read_text(errors="replace"))
        elif path.suffix == ".py":
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", SyntaxWarning)
                    tree = ast.parse(path.read_text(errors="replace"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imports.add(node.module)
                    imports.update(node.module + "." + alias.name for alias in node.names)
        elif path.suffix in {".java", ".go"}:
            imports.update(
                re.findall(
                    r'(?:import\s+|import\s*\(\s*)["\s]*([\w./]+)',
                    path.read_text(errors="replace"),
                )
            )
    return imports, "\n".join(build_text)


def doctor(
    root: Path,
    *,
    service_map: ServiceMap | None = None,
    snapshot: GraphSnapshot | None = None,
    include_advice: bool = True,
) -> dict[str, Any]:
    root = root.resolve()
    sm = service_map or load_service_map(root)
    issues: list[dict[str, str]] = []

    def issue(code: str, message: str, severity: str = "error") -> None:
        issues.append({"code": code, "message": message, "severity": severity})

    files = collect_files(root, sm)
    # Keep spec ownership checks in sync with the indexer. Source-based
    # recommendations should follow the configured test scope.
    advice_files = [
        rel
        for rel in files
        if include_advice and (not sm.index.exclude_tests or not _is_test_path(rel))
    ]
    imports: set[str] = set()
    dependencies = ""
    if include_advice and any(s.clients for s in sm.services):
        from axon.v1.client_discovery import discover_clients

        imports, dependencies = _client_dependencies(root, advice_files)
        enriched = discover_clients(root, sm, advice_files)
        for service, discovered in zip(sm.services, enriched.services, strict=True):
            for client, located in zip(service.clients, discovered.clients, strict=False):
                if not client.paths and located.paths:
                    issue(
                        "client-source-paths",
                        f"{service.id}/{client.id}: suggested paths: {located.paths}",
                        "warning",
                    )
    service_ids = {s.id for s in sm.services}
    spec_owners: dict[str, list[str]] = {}
    for service in sm.services:
        for pattern in service.roots:
            if pattern not in (".", "./") and not list(root.glob(pattern)):
                issue("missing-root", f"{service.id}: {pattern}")
            if any(pattern.rstrip("/") == shared.rstrip("/") for shared in sm.shared):
                issue(
                    "root-inside-shared",
                    f"{service.id}: {pattern} is also declared shared; "
                    "service wins equal-root ties",
                    "warning",
                )
        for spec in service.specs:
            spec_owners.setdefault(spec, []).append(service.id)
        for client in service.clients:
            if (
                client.target_service
                and client.target_repo in {"", sm.repo}
                and client.target_service not in service_ids
            ):
                issue("unknown-target", f"{service.id}/{client.id}: {client.target_service}")
            used = any(
                any(name == package or name.startswith(package + ".") for name in imports)
                or package in dependencies
                for package in client.packages
            )
            if include_advice and client.packages and not used:
                issue(
                    "unused-client",
                    f"{service.id}/{client.id}: no import or BUILD dependency",
                    "warning",
                )
    for rel in files:
        if _is_spec(rel) and rel not in spec_owners:
            kind, service_id = owner_of(sm, rel)
            spec_owners[rel] = [service_id] if kind == "service" else []
    for service in sm.services:
        for client in service.clients:
            if client.spec and "::" not in client.spec and client.spec not in spec_owners:
                spec_owners[client.spec] = []
    graphql_files = []
    for spec, owners in spec_owners.items():
        graphql = Path(spec).suffix.lower() in GRAPHQL_SUFFIXES
        # SDL fragments can be shared between independently assembled schemas.
        if not owners or (not graphql and len(owners) != 1):
            issue("spec-owners", f"{spec}: expected one owner, found {owners}")
        if not (root / spec).is_file():
            issue("missing-spec", spec)
        elif graphql:
            try:
                path = (root / spec).resolve()
                path.relative_to(root)
                graphql_files.append(parse_graphql(spec, path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                issue("invalid-spec", f"{spec}: cannot read SDL in repository")
        else:
            try:
                if not parse_swagger_file(spec, str(root)):
                    issue("invalid-spec", spec)
            except Exception as exc:
                issue("invalid-spec", f"{spec}: {exc}")
    if graphql_files:
        # Validate complete schemas, not individual SDL files in isolation.
        check = GraphSnapshot()
        providers = build_schemas(check, sm.repo, sm, graphql_files, [])
        for message in check.diagnostics:
            if not message.endswith(": declared SDL unavailable"):
                issue("invalid-spec", message)
        for sid, provider in providers.items():
            if not provider.roots and not any(f"({sid}):" in m for m in check.diagnostics):
                issue("invalid-spec", f"{sid}: expected GraphQL SDL with a root type")
    from axon.v1.client_discovery import suggest_base_urls
    from axon.v1.onboard import hidden_service_notes
    from axon.v1.onboard_suggestions import path_base_url_suggestions

    suggestions: list[str] = []
    if include_advice:
        for note in hidden_service_notes(root, sm, advice_files):
            issue("hidden-service", note, "warning")
        suggestions.extend(suggest_base_urls(root, sm, advice_files))
        suggestions.extend(path_base_url_suggestions(root, sm, advice_files))
    for service in sm.services:
        for call in service.calls:
            path = (root / call.evidence.file).resolve()
            try:
                path.relative_to(root)
                lines = path.read_text(errors="replace").splitlines()
                valid = (
                    call.evidence.line <= len(lines)
                    and call.evidence.text in lines[call.evidence.line - 1]
                )
            except (OSError, ValueError):
                valid = False
            if not valid:
                issue(
                    "stale-call-evidence",
                    f"{service.id}/{call.id}: {call.evidence.file}:{call.evidence.line}",
                    "warning",
                )
    # Evaluate graph-sensitive stale checks only when corrections are present.
    if service_map is None and (
        sm.links or any(s.links or s.endpoints or s.suppress or s.handlers for s in sm.services)
    ):
        from axon.v1.indexer import index_repo

        snap, _ = index_repo(root, workers=1)
        rules = {e.evidence.rule for e in snap.edges}
        from axon.v1.manual_corrections import manual_sources, provenance

        sources = manual_sources(root)
        for scope, link in [("", link) for link in sm.links] + [
            (s.id, link) for s in sm.services for link in s.links
        ]:
            rule, _ = provenance(sources, f"link:{scope + '/' if scope else ''}{link.id}", link.id)
            if not any(r == rule or (not link.id and r == rule.rsplit("#", 1)[0]) for r in rules):
                issue(
                    "unmatched-link",
                    f"{scope}/{link.id or link.call_name}: matches zero indexed calls",
                    "warning",
                )
        for diagnostic in snap.diagnostics:
            code = diagnostic.split(":", 1)[0].split("#", 1)[0]
            if code in {
                "unmatched-suppress",
                "redundant-endpoint",
                "unmatched-handler",
                "unresolved-handler",
                "unmatched-call",
            }:
                issue(code, diagnostic, "warning")
    graph_issues = []
    graph_suggestions = []
    graph_state: dict[str, Any] = {"pinned_legacy": 0, "fresh_matching_unknown": False}
    if snapshot is not None:
        from axon.v1.diagnose import base_url_suggestions, link_diagnosis, matching_status
        from axon.v1.models import EdgeKind

        graph_state = matching_status(snapshot, sm.repo)
        if graph_state["fresh_matching_unknown"]:
            issue(
                "link-inputs-missing",
                "Pinned legacy rows cannot prove fresh matching or complete coverage; "
                "re-index this repository.",
                "warning",
            )
        for edge in snapshot.edges:
            caller = snapshot.nodes.get(edge.from_id)
            if edge.kind != EdgeKind.CALLS_API or not caller or caller.repo_id != sm.repo:
                continue
            detail = link_diagnosis(snapshot, edge)
            if detail["reason"] not in {"resolved", "external-dependency"}:
                graph_issues.append({"from_id": edge.from_id, "to_id": edge.to_id, **detail})
        graph_suggestions = [
            row for row in base_url_suggestions(snapshot) if row["repo_id"] == sm.repo
        ]
    return {
        "publication_id": snapshot.publication_id if snapshot else "",
        **graph_state,
        "graph_issues": graph_issues,
        "scoped_base_url_suggestions": graph_suggestions,
        "base_url_suggestions": suggestions,
        "ok": not any(i["severity"] == "error" for i in issues),
        "issues": issues,
        "suggested_ignores": ["**/migrations/**", "**/.venv/**", "**/node_modules/**"],
    }
