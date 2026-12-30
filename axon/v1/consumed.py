"""Caller-scoped API consumption, including symbols outside handler closures."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from typing import Any

from axon.v1.diagnose import link_diagnosis
from axon.v1.graph import GraphSnapshot
from axon.v1.models import EdgeKind, GraphEdge, GraphNode, NodeKind, endpoint_label


def _decode(value: str) -> Any:
    """Optional evidence can be absent or malformed in imported snapshots."""
    try:
        return json.loads(value) if value else None
    except (ValueError, RecursionError):
        return None


def _strings(value: str) -> list[str]:
    items = _decode(value)
    return [s for s in items if isinstance(s, str)] if isinstance(items, list) else []


def _number(value: object) -> int:
    if isinstance(value, int) and value >= 0:
        return value
    return int(value) if isinstance(value, str) and len(value) <= 10 and value.isdecimal() else 0


def _location(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "file": item.get("file", "") if isinstance(item.get("file"), str) else "",
        "line": _number(item.get("line")),
        "column": _number(item.get("column")),
    }


def _safe_url(url: str) -> str:
    # URLs in external IDs, query parameters and userinfo can contain credentials.
    url = url.partition("?")[0].partition("#")[0]
    return re.sub(r"//[^/]*@", "//", url)


def _rule(rule: str) -> str:
    if rule.startswith(("base-url:", "path-fallback:")):
        kind, _, ref = rule.partition(":")
        return f"{kind}:{_safe_url(ref).rsplit('@', 1)[-1]}"
    return rule


def _diagnostic(edge: GraphEdge, reason: str) -> str:
    # Validation messages can echo argument literals, and manual evidence can
    # include whole source lines. Only expose recognized schema identifiers.
    if reason in {"invalid-document", "unknown-field"}:
        match = re.search(
            r"Cannot query field '\w+' on type '\w+'\.|Unknown argument '\w+' on field '[\w.]+'\.|"
            r"No evidenced field '[\w.]+'\.",
            edge.evidence.detail,
        )
        if match:
            location = re.match(r"[\w./ -]+:\d+:\d+: ", edge.evidence.detail)
            return (location.group() if location else "") + match.group()
    return {
        "invalid-document": "The GraphQL document failed validation.",
        "unknown-field": "The selected field is missing from the indexed schema.",
        "unknown-root": "The operation has no indexed root type.",
        "unknown-target": "No unique route. Check the client binding and GraphQL mount.",
        "ambiguous-target": "Multiple providers match. Declare a client destination.",
        "dynamic-document": "The execution document is not statically bound.",
    }.get(reason, "")


def _site(source: GraphNode, edge: GraphEdge, reason: str) -> dict[str, Any]:
    props = edge.props
    operation = _decode(props.get("operation_location", ""))
    operation = _location(operation if isinstance(operation, dict) else {})
    raw = _decode(props.get("selections", ""))
    selections = [
        {
            **_location(s),
            "alias": s.get("alias", "") if isinstance(s.get("alias"), str) else "",
            "conditional": s.get("conditional") is True,
        }
        for s in (raw if isinstance(raw, list) else [])
        if isinstance(s, dict)
    ]
    selection = selections[0] if selections else _location({})
    return {
        "repo_id": source.repo_id,
        "service_id": source.service_id,
        "symbol_id": source.id,
        "plugin": props.get("index_plugin", ""),
        "symbol": source.props.get("qualified") or source.name,
        "file": edge.evidence.file or source.file,
        "line": edge.evidence.line,
        "column": _number(props.get("column")),
        "via": props.get("via", props.get("kind", "")),
        "confidence": edge.confidence.value,
        "rule": _rule(edge.evidence.rule),
        "reason": reason,
        "diagnostic": _diagnostic(edge, reason),
        "routing_rule": props.get("routing_rule", ""),
        "uri_ref": _safe_url(props.get("uri_ref", "")),
        "operation": props.get("operation_name", ""),
        "operation_kind": props.get("operation_kind", ""),
        "operation_file": operation["file"],
        "operation_line": operation["line"],
        "operation_column": operation["column"],
        "conditional": props.get("conditional") == "true",
        "conditional_invocation": props.get("conditional_invocation") == "true",
        "selections": selections,
        "selection_file": selection["file"],
        "selection_line": selection["line"],
        "selection_column": selection["column"],
        "attempted_coordinates": _strings(props.get("attempted_coordinates", "")),
        "provider_evidence": _strings(props.get("provider_evidence", "")),
        "client_evidence": _strings(props.get("client_evidence", "")),
    }


def _target(
    node: GraphNode, edge: GraphEdge, site: dict[str, Any], repo: str, service: str
) -> dict[str, Any]:
    resolved = node.kind == NodeKind.API_ENDPOINT
    sdk = node.props.get("kind") == "sdk"
    provider = edge.props.get("external_provider", "")
    protocol = "sdk" if sdk else node.props.get("protocol", edge.props.get("protocol", "http"))
    method = node.props.get("method", "")
    path = node.props.get("path", "")
    identity = node.id
    if resolved:
        name = endpoint_label(node)
    else:
        # One shared placeholder can represent different intended services.
        # Its graph ID can contain an entire URL, including encoded userinfo.
        scope = json.dumps([node.id, repo, service] + ([provider] if provider else [])).encode()
        identity = "external::" + hashlib.sha256(scope).hexdigest()
        if sdk:
            name = f"{node.props.get('provider', '')} {node.name}".strip()
        elif provider:
            name = provider
            path = _safe_url(path or edge.props.get("url") or node.props.get("url", ""))
        elif protocol == "graphql":
            name = ", ".join(site["attempted_coordinates"]) or site["operation"] or "Unknown"
        else:
            method = method or edge.props.get("method") or "ANY"
            path = _safe_url(path or edge.props.get("url") or node.props.get("url", ""))
            label = path or node.props.get("call_name") or node.props.get("target_endpoint")
            name = f"{method} {_safe_url(label or 'unknown')}"
    return {
        "id": identity,
        "name": name,
        "repo_id": repo,
        "service_id": service,
        "protocol": protocol,
        "method": method,
        "path": path,
        "coordinate": node.props.get("coordinate", "") if resolved else "",
        "operation_kind": node.props.get("operation_kind", site["operation_kind"]),
        "resolved": resolved,
        "status": "resolved" if resolved else "external" if sdk or provider else "unresolved",
        "provider": provider or node.props.get("provider", ""),
        "reason": site["reason"],
        "calls": [],
    }


def consumed_apis(snap: GraphSnapshot, repo_id: str = "", service_id: str = "") -> dict[str, Any]:
    """Count field edges and distinct invocation locations separately."""
    targets: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    invocations = set()
    for edge in snap.edges:
        if edge.kind != EdgeKind.CALLS_API:
            continue
        source = snap.nodes.get(edge.from_id)
        if (
            source is None
            or source.kind != NodeKind.SYMBOL
            or (repo_id and source.repo_id != repo_id)
            or (service_id and source.service_id != service_id)
        ):
            continue
        node = snap.nodes.get(edge.to_id)
        if node is None or node.kind not in {NodeKind.API_ENDPOINT, NodeKind.EXTERNAL_API}:
            continue
        diagnosis = link_diagnosis(snap, edge)
        repo, service = diagnosis["target_repo"], diagnosis["target_service"]
        reason = diagnosis["reason"]
        if edge.evidence.rule.startswith("unresolved:graphql-"):
            reason = edge.evidence.rule.removeprefix("unresolved:graphql-")
            services = _strings(edge.props.get("target_services", ""))
            if not service and len(services) == 1:
                service = services[0]
        site = _site(source, edge, reason)
        invocations.add((source.id, site["file"], site["line"], site["column"]))
        key = node.id, repo, service, edge.props.get("external_provider", "")
        if key not in targets:
            targets[key] = _target(node, edge, site, repo, service)
        targets[key]["calls"].append(site)

    rows = sorted(targets.values(), key=lambda t: (t["name"], t["id"]))
    for row in rows:
        row["calls"].sort(
            key=lambda s: (s["repo_id"], s["file"], s["line"], s["column"], s["symbol_id"])
        )
    counts = Counter(t["status"] for t in rows)
    return {
        "publication_id": snap.publication_id,
        "summary": {
            "targets": len(rows),
            "calls": sum(len(t["calls"]) for t in rows),
            "invocations": len(invocations),
            "resolved": counts["resolved"],
            "external": counts["external"],
            "unresolved": counts["unresolved"],
        },
        "targets": rows,
    }
