import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from axon.v1.consumed import consumed_apis
from axon.v1.graph import GraphSnapshot
from axon.v1.models import EdgeKind, Evidence, GraphEdge, GraphNode, NodeKind

pytestmark = pytest.mark.tier1


def test_consumption_includes_standalone_clients_and_all_graphql_selections(tmp_path, monkeypatch):
    from axon.api.app import create_app

    monkeypatch.setenv("AXON_STATE_DIR", str(tmp_path))
    fixture = Path(__file__).parents[1] / "fixtures/evals/typescript-apollo"
    with TestClient(create_app()) as client:
        result = client.post("/api/v1/index", json={"repo_path": str(fixture)})
        assert result.status_code == 200, result.text
        params = {"repo_id": "eval-typescript-apollo", "service_id": "shop"}
        response = client.get("/api/v1/consumed", params=params)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["publication_id"] == response.headers["X-Axon-Publication-Id"]
        assert body["summary"] == {
            "targets": 5,
            "resolved": 3,
            "external": 0,
            "unresolved": 2,
            "calls": 9,
            "invocations": 8,
        }
        resolved = {t["coordinate"]: t for t in body["targets"] if t["resolved"]}
        assert set(resolved) == {"Query.order", "Query.status", "Mutation.cancel"}
        target = resolved["Query.order"]
        assert target["service_id"] == "orders"
        assert target["protocol"] == "graphql"
        assert target["operation_kind"] == "query"
        (call,) = target["calls"]
        assert call["service_id"] == "shop"
        assert call["operation"] == "OrderPage"
        assert (call["file"], call["line"]) == ("shop/app.ts", 10)
        assert (call["operation_file"], call["operation_line"]) == ("shop/orderDocument.ts", 5)
        assert [(s["line"], s["alias"]) for s in call["selections"]] == [
            (6, "current"),
            (7, "repeated"),
        ]
        status = resolved["Query.status"]["calls"]
        assert len({s["column"] for s in status if s["symbol"] == "pollTwice"}) == 2
        fragment = next(s for s in status if s["operation"] == "OrderPage")
        assert (fragment["selection_file"], fragment["selection_line"]) == ("shop/fragment.ts", 5)
        assert {t["reason"] for t in body["targets"] if not t["resolved"]} == {
            "dynamic-document",
            "unknown-target",
        }
        assert client.get("/api/v1/consumed?repo_id=missing").json()["targets"] == []


def _call(snapshot, source, target, line, **props):
    snapshot.add_node(source)
    snapshot.add_node(target)
    snapshot.add_edge(
        GraphEdge(
            kind=EdgeKind.CALLS_API,
            from_id=source.id,
            to_id=target.id,
            evidence=Evidence(file="src/app.py", line=line),
            props=props,
        )
    )


def test_provider_schema_change_replaces_resolved_calls_with_one_diagnostic(tmp_path):
    from axon.v1.indexer import index_repo
    from axon.v1.store import MemoryStore
    from tests.v1.test_graphql_publication import checkout

    store = MemoryStore()
    store.save(checkout(tmp_path / "ui", "ui", "shop"))
    store.save(checkout(tmp_path / "api", "api", "orders"))
    before = consumed_apis(store.load(), "ui")
    (target,) = [t for t in before["targets"] if t["coordinate"] == "Query.order"]
    assert target["repo_id"] == "api"
    assert target["calls"][0]["repo_id"] == "ui"

    schema = tmp_path / "api/orders/orders.graphql"
    schema.write_text(schema.read_text().replace("  id: ID!", "  key: ID!"))
    store.save(index_repo(tmp_path / "api", workers=1, use_cache=False)[0])
    after = consumed_apis(store.load(), "ui")
    assert after["publication_id"] != before["publication_id"]
    assert not any(t["coordinate"] == "Query.order" for t in after["targets"])
    (unknown,) = [t for t in after["targets"] if t["reason"] == "invalid-document"]
    assert unknown["status"] == "unresolved"
    assert (unknown["repo_id"], unknown["service_id"]) == ("api", "orders")
    (site,) = unknown["calls"]
    assert site["attempted_coordinates"] == ["Query.order", "Query.status"]
    assert "shop/orderDocument.ts:6:" in site["diagnostic"]
    assert "Cannot query field 'id' on type 'Order'" in site["diagnostic"]


def test_http_scope_uses_source_symbol_and_keeps_external_dependencies_separate():
    snapshot = GraphSnapshot()
    local = GraphNode(id="f", kind=NodeKind.SYMBOL, repo_id="ui", name="refresh")
    client = GraphNode(id="g", kind=NodeKind.SYMBOL, repo_id="ui", service_id="client")
    other = GraphNode(id="h", kind=NodeKind.SYMBOL, repo_id="other", service_id="client")
    api = GraphNode(
        id="api",
        kind=NodeKind.API_ENDPOINT,
        repo_id="provider",
        service_id="client",
        props={"method": "GET", "path": "/orders"},
    )
    _call(snapshot, local, api, 12, via="fetch")
    snapshot.edges[-1].evidence.rule = "base-url:alice:private@example.test"
    _call(snapshot, client, api, 4, via="axios")
    _call(snapshot, other, api, 3)
    sdk = GraphNode(
        id="external::SDK:events:publish",
        kind=NodeKind.EXTERNAL_API,
        name="publish",
        props={"provider": "events", "kind": "sdk"},
    )
    _call(snapshot, local, sdk, 20)
    url = "https://alice:private@example.test/logs?token=secret#sensitive"
    missing = GraphNode(
        id=f"external::GET:{url}",
        kind=NodeKind.EXTERNAL_API,
        name=f"GET {url}",
        props={"method": "GET", "url": url},
    )
    _call(snapshot, client, missing, 40, target_repo="north", target_service="logs")
    _call(snapshot, client, missing, 50, target_repo="south", target_service="logs")
    body = consumed_apis(snapshot, repo_id="ui")
    assert body["summary"] == {
        "targets": 4,
        "calls": 5,
        "invocations": 5,
        "resolved": 1,
        "external": 1,
        "unresolved": 2,
    }
    targets = body["targets"]
    resolved = next(t for t in targets if t["resolved"])
    assert resolved["name"] == "GET /orders"
    assert resolved["repo_id"] == "provider"
    assert {s["service_id"] for s in resolved["calls"]} == {"", "client"}
    unknown = [t for t in targets if t["status"] == "unresolved"]
    assert {t["repo_id"] for t in unknown} == {"north", "south"}
    assert len({t["id"] for t in unknown}) == 2
    assert all(t["reason"] == "target-repo-missing" for t in unknown)
    assert all("example.test/logs" in t["name"] for t in unknown)
    assert all(part not in json.dumps(body) for part in ("alice", "private", "secret", "sensitive"))
    assert consumed_apis(snapshot, "ui", "client")["summary"]["calls"] == 3
    snapshot.edges.reverse()
    assert consumed_apis(snapshot, "ui") == body


def test_schema_mismatch_is_an_attempt_not_a_resolved_field():
    snapshot = GraphSnapshot()
    caller = GraphNode(id="f", kind=NodeKind.SYMBOL, repo_id="shop")
    missing = GraphNode(
        id="external::graphql::private",
        kind=NodeKind.EXTERNAL_API,
        repo_id="shop",
        props={"protocol": "graphql", "reason": "invalid-document"},
    )
    _call(
        snapshot,
        caller,
        missing,
        5,
        protocol="graphql",
        via="useQuery",
        operation_name="Load",
        attempted_coordinates='["Query.cart"]',
        target_repo="catalog",
        target_service="store",
        conditional_invocation="true",
        routing_rule="client-base",
        provider_evidence='["server.ts:6"]',
        client_evidence='["client.ts:15"]',
        uri="https://example.test/?key=private",
        operation_location="null",
        selections="malformed",
    )
    edge = snapshot.edges[0]
    edge.evidence.rule = "unresolved:graphql-invalid-document"
    edge.evidence.detail = "doc.ts:12:9: Cannot query field 'cart' on type 'Query'."
    (target,) = consumed_apis(snapshot)["targets"]
    assert target["name"] == "Query.cart"
    assert not target["resolved"] and not target["coordinate"]
    assert target["repo_id"] == "catalog"
    (site,) = target["calls"]
    assert site["via"] == "useQuery" and site["conditional_invocation"]
    assert site["routing_rule"] == "client-base"
    assert site["attempted_coordinates"] == ["Query.cart"]
    assert site["client_evidence"] == ["client.ts:15"]
    assert site["provider_evidence"] == ["server.ts:6"]
    assert "Cannot query field 'cart'" in site["diagnostic"]
    assert not site["selections"] and not site["operation_file"]
    edge.evidence.detail = 'doc.ts:3:8: Int cannot represent non-integer value: "private"'
    assert "private" not in json.dumps(consumed_apis(snapshot))


def test_same_line_http_invocations_keep_columns_through_replay(tmp_path):
    from axon.v1.batch_index import publish_batch
    from axon.v1.store import MemoryStore

    (tmp_path / "axon.yaml").write_text("repo: shop\nservices:\n- id: ui\n  roots: ['.']\n")
    (tmp_path / "client.js").write_text('function send(){fetch("/orders"); fetch("/orders")}\n')
    store = MemoryStore()
    first, _, _ = publish_batch(store, [str(tmp_path)], local=True)
    for snapshot in (first, store.publish_repositories(first)):
        result = consumed_apis(snapshot)
        assert result["summary"]["invocations"] == 2
        assert [site["column"] for site in result["targets"][0]["calls"]] == [17, 35]
