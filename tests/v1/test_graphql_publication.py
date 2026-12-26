"""GraphQL caller and provider generations can be published independently."""

import json
import shutil

import pytest
import yaml

from axon.v1.graph import GraphSnapshot
from axon.v1.graph_delta import GraphDelta
from axon.v1.indexer import index_repo
from axon.v1.link_inputs import PinnedCallInput
from axon.v1.link_publication import decode_link_inputs, encode_link_inputs
from axon.v1.models import EdgeKind, NodeKind, graphql_endpoint_node_id
from axon.v1.store import MemoryStore, Neo4jStore
from tests.v1.test_graphql_indexing import FIXTURE, call_edges
from tests.v1.test_store import _FakeSession

ORDER = graphql_endpoint_node_id("api", "orders", "Query.order")
STATUS = graphql_endpoint_node_id("api", "orders", "Query.status")


def checkout(root, repo, service):
    shutil.copytree(FIXTURE / service, root / service)
    original = yaml.safe_load((FIXTURE / "axon.yaml").read_text())
    services = [s for s in original["services"] if s["id"] == service]
    (root / "axon.yaml").write_text(yaml.safe_dump({"repo": repo, "services": services}))
    return index_repo(root, workers=1, use_cache=False)[0]


@pytest.fixture
def repos(tmp_path):
    return {
        "ui": checkout(tmp_path / "ui", "ui", "shop"),
        "api": checkout(tmp_path / "api", "api", "orders"),
    }


@pytest.mark.parametrize("order", [("ui", "api"), ("api", "ui")])
def test_independent_index_orders_cold_import_and_removal(repos, tmp_path, order):
    store = MemoryStore()
    (unknown,) = call_edges(repos["ui"], "orderPage")
    assert unknown.evidence.rule == "unresolved:graphql-unknown-target"
    for repo in order:
        # Neither publication nor subsequent imports may require either checkout.
        (tmp_path / repo).rename(tmp_path / f"offline-{repo}")
        source = repos[repo]
        rows = encode_link_inputs(source.link_inputs, owner=repo, generation="first")
        source.link_inputs = decode_link_inputs(reversed(rows))
        assert not source.link_inputs[repo].graphql_calls
        store.publish_repository(source, repo_id=repo)
    published = store.load()
    assert unknown.to_id not in published.nodes
    assert {e.to_id for e in call_edges(published, "orderPage")} == {ORDER, STATUS}
    (mutation,) = call_edges(published, "cancelOrder")
    assert mutation.to_id == graphql_endpoint_node_id("api", "orders", "Mutation.cancel")
    assert [e.to_id for e in call_edges(published, "pollTwice")] == [STATUS, STATUS]
    assert not call_edges(published, "fromCache")
    (wrong,) = call_edges(published, "wrongPath")
    assert wrong.evidence.rule == "unresolved:graphql-unknown-target"
    caller = published.link_inputs["ui"]
    restored = MemoryStore()
    restored.save(GraphSnapshot.model_validate_json(published.model_dump_json()))
    assert call_edges(restored.load(), "orderPage") == call_edges(published, "orderPage")
    assert restored.load().link_reports == published.link_reports

    removed = store.remove_repository("api")
    assert call_edges(removed, "orderPage") == [unknown]
    assert removed.link_inputs["ui"] == caller
    assert removed.link_reports["ui"] == repos["ui"].link_reports["ui"]
    assert not any(e.to_id == ORDER for e in removed.edges)
    store.save(repos["api"])
    assert call_edges(store.load(), "orderPage") == call_edges(published, "orderPage")
    remaining = store.remove_repository("ui")
    assert not any(e.kind == EdgeKind.CALLS_API and e.to_id == ORDER for e in remaining.edges)


def test_target_only_nested_schema_change_and_caller_only_update(repos, tmp_path):
    store = MemoryStore()
    store.save(repos["api"])
    store.save(repos["ui"])
    caller = store.load().link_inputs["ui"]
    schema = tmp_path / "api/orders/orders.graphql"
    schema.write_text(schema.read_text().replace("  id: ID!", "  key: ID!"))
    store.save(index_repo(tmp_path / "api", workers=1, use_cache=False)[0])
    changed = store.load()
    assert changed.link_inputs["ui"] == caller
    assert ORDER in changed.nodes  # The endpoint survives, but its return type changed.
    (error,) = call_edges(changed, "orderPage")
    assert error.evidence.rule == "unresolved:graphql-invalid-document"
    assert changed.nodes[error.to_id].kind == NodeKind.EXTERNAL_API
    assert "shop/orderDocument.ts" in error.evidence.detail
    assert len([line for line in changed.diagnostics if error.evidence.detail in line]) == 1
    provider = changed.link_inputs["api"]
    document = tmp_path / "ui/shop/orderDocument.ts"
    document.write_text(document.read_text().replace("{ id }", "{ key }"))
    store.save(index_repo(tmp_path / "ui", workers=1, use_cache=False)[0])
    updated = store.load()
    assert updated.link_inputs["api"] == provider
    assert {e.to_id for e in call_edges(updated, "orderPage")} == {ORDER, STATUS}
    assert all(error.evidence.detail not in line for line in updated.diagnostics)


def test_duplicate_service_and_origin_is_ambiguous_until_removed(repos, tmp_path):
    store = MemoryStore()
    store.save(repos["ui"])
    store.save(repos["api"])
    store.save(checkout(tmp_path / "replica", "replica", "orders"))
    (edge,) = call_edges(store.load(), "orderPage")
    assert edge.evidence.rule == "unresolved:graphql-ambiguous-target"
    assert set(json.loads(edge.props["candidates"])) >= {
        ORDER,
        graphql_endpoint_node_id("replica", "orders", "Query.order"),
    }
    store.remove_repository("replica")
    assert {e.to_id for e in call_edges(store.load(), "orderPage")} == {ORDER, STATUS}


def test_structural_delta_cannot_link_to_missing_field_from_retained_schema(repos):
    store = MemoryStore()
    store.save(repos["ui"])
    store.save(repos["api"])
    store.apply_delta(GraphDelta(remove_node_ids={ORDER}))
    result = store.load()
    assert ORDER not in result.nodes
    assert all(e.to_id in result.nodes for e in result.edges)
    (edge,) = call_edges(result, "orderPage")
    assert edge.evidence.rule == "unresolved:graphql-unknown-field"


def test_replacement_cannot_claim_another_callers_graphql_placeholder(repos):
    store = MemoryStore()
    store.save(repos["ui"])
    original = store.load()
    (edge,) = call_edges(original, "orderPage")
    collision = original.nodes[edge.to_id].model_copy(update={"repo_id": "api"})
    repos["api"].add_node(collision)
    with pytest.raises(ValueError, match="owned by another repository"):
        store.save(repos["api"])
    assert store.load() is original


@pytest.mark.parametrize("retained_pins", [False, True])
def test_legacy_pins_do_not_guess_against_new_providers(repos, retained_pins):
    source = repos["ui"]
    if retained_pins:
        # Old format-1 metadata saved resolved GraphQL edges alongside HTTP inputs.
        inputs = source.link_inputs["ui"]
        inputs.graphql_inputs = None
        inputs.graphql_calls = [
            PinnedCallInput(edge, edge.to_id, external_target=source.nodes[edge.to_id])
            for edge in source.edges
            if edge.kind == EdgeKind.CALLS_API and edge.props.get("protocol") == "graphql"
        ]
    else:
        source.link_inputs.clear()
    store = MemoryStore()
    store.save(source)
    store.save(repos["api"])
    assert not store.load().complete_link_inputs("ui")
    assert any("link-inputs-missing" in line for line in store.load().diagnostics)
    assert call_edges(store.load(), "orderPage") == call_edges(source, "orderPage")


@pytest.mark.parametrize("via", ["axios.post", "fetch"])
def test_graphql_claims_only_its_own_transport_column(tmp_path, via):
    (tmp_path / "axon.yaml").write_text("repo: ui\nservices: [{id: shop, roots: [shop]}]")
    (tmp_path / "shop").mkdir()
    url = "https://orders.example.test/graphql"
    request = (
        f'axios.post("{url}", {{query: `query S {{ status }}`}})'
        if via == "axios.post"
        else f'fetch("{url}", {{method: "POST", body: JSON.stringify('
        "{query: `query S { status }`})})"
    )
    (tmp_path / "shop/page.ts").write_text(
        'import axios from "axios";\n'
        f'function orderPage() {{ /* 雪 */ {request}; {via}("/rest", {{}}); }}'
    )
    source, _ = index_repo(tmp_path, workers=1, use_cache=False)
    assert [site.fact.url for site in source.link_inputs["ui"].prepared] == ["/rest"]
    store = MemoryStore()
    store.save(source)
    calls = call_edges(store.load(), "orderPage")
    assert len(calls) == 2
    (graphql,) = [e for e in calls if e.props.get("protocol") == "graphql"]
    assert graphql.props["via"] == via
    assert graphql.evidence.rule == "unresolved:graphql-unknown-target"


def test_persistent_publication_counts_source_sites_and_stages_foreign_links(
    repos, monkeypatch, tmp_path
):
    session = _FakeSession()
    store = Neo4jStore()
    monkeypatch.setattr(store, "_session", lambda: session)
    monkeypatch.setenv("AXON_STATE_DIR", str(tmp_path))
    store.save(repos["ui"])
    store.save(repos["api"])
    result = store.load()
    assert {e.to_id for e in call_edges(result, "orderPage")} == {ORDER, STATUS}
    assert result.publication_stats.replayed_sites == sum(
        len(i.prepared) + len(i.graphql_inputs.calls) for i in result.link_inputs.values()
    )
    assert any(
        row["b"].endswith(ORDER)
        for query, params in session.calls
        if "CREATE (a)-[r:CALLS_API]" in query
        for row in params["rows"]
    )
