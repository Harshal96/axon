"""Regression tests for local extension replay and atomic activation."""

from pathlib import Path

import pytest

from axon.v1.batch_index import publish_batch
from axon.v1.consumed import consumed_apis
from axon.v1.graph import GraphSnapshot
from axon.v1.graph_delta import GraphDelta, lost_cross_repo_links
from axon.v1.index_plugins import IndexPlugin
from axon.v1.models import (
    AsyncFlow,
    EdgeKind,
    Evidence,
    GraphEdge,
    NodeKind,
    endpoint_node_id,
    symbol_node_id,
)
from axon.v1.store import MemoryStore, load_snapshot_file, save_snapshot_file
from axon.v1.workspace import WorkspaceQuery, workspace_graph

pytestmark = pytest.mark.tier1
SOURCE = symbol_node_id("producer", "app.py", "send")
TARGET = symbol_node_id("consumer", "app.py", "receive")
ENDPOINT = endpoint_node_id("consumer", "api", "GET", "/read")


@pytest.fixture()
def checkouts(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AXON_INDEX_WORKERS", "1")
    paths = []
    for name, code in (
        ("producer", "def send():\n    send_message()\n    vendor.read()\n"),
        ("consumer", "@app.get('/read')\ndef receive():\n    pass\n"),
    ):
        root = tmp_path / name
        root.mkdir()
        (root / "axon.yaml").write_text(f"repo: {name}\nservices:\n- id: api\n  roots: ['.']\n")
        (root / "app.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n" + code)
        paths.append(str(root))
    return paths


def _adapter(snap: GraphSnapshot) -> None:
    if SOURCE not in snap.nodes or TARGET not in snap.nodes:
        return
    snap.add_edge(
        GraphEdge(
            from_id=SOURCE,
            to_id=ENDPOINT,
            kind=EdgeKind.CALLS_API,
            evidence=Evidence(file="app.py", line=5, rule="client.read"),
        )
    )
    snap.async_flows.append(
        AsyncFlow(
            source_id=SOURCE,
            target_id=TARGET,
            file="app.py",
            line=4,
            target_file="app.py",
            target_line=4,
            channel="notifications",
            kind="queue",
            rule="handler",
        )
    )


def test_replay_after_reload_replacement_and_removal(checkouts, tmp_path):
    adapter = IndexPlugin("example", _adapter)
    store = MemoryStore(index_plugins=[adapter])
    snap, _, _ = publish_batch(store, checkouts, local=True)
    from_disk = tmp_path / "catalog.json"
    save_snapshot_file(snap, from_disk)
    loaded = load_snapshot_file(from_disk)
    with pytest.raises(ValueError, match="same ordered"):
        MemoryStore(loaded).remove_repository("consumer")
    restored = MemoryStore(loaded, index_plugins=[adapter])
    for path in reversed(checkouts):
        again, _, lost = publish_batch(restored, [path], local=True)
        assert not lost and again.index_plugins == ["example"]
        assert len(again.async_flows) == 1
        graph = workspace_graph(again, WorkspaceQuery(target_repo="consumer"))
        assert len(graph.calls) == 1
        assert graph.calls[0].plugin == "example"
        assert graph.async_flows[0].source_repo == "producer"
        assert graph.async_flows[0].target_service == "api"
        assert graph.async_flows[0].plugin == "example"
        assert not workspace_graph(again, WorkspaceQuery(target_repo="producer")).async_flows
        assert not workspace_graph(again, WorkspaceQuery(endpoint_id=ENDPOINT)).async_flows
        assert consumed_apis(again)["targets"][0]["calls"][0]["plugin"] == "example"
    without = restored.remove_repository("consumer")
    assert not without.async_flows and not workspace_graph(without, WorkspaceQuery()).calls
    assert len(loaded.async_flows) == 1


def test_atomic_failures_and_validation_order(checkouts):
    fail = False

    def enrich(snap):
        _adapter(snap)
        if fail:
            snap.nodes[SOURCE].name = "changed"
            raise RuntimeError("failed callback")

    store = MemoryStore(index_plugins=[IndexPlugin("client", enrich)])
    before, _, _ = publish_batch(store, checkouts, local=True)

    def reject(candidate):
        assert candidate.async_flows[0].plugin == "client"
        raise ValueError("invalid publication")

    with pytest.raises(ValueError, match="invalid publication"):
        store.publish_repositories(before, validate=reject)
    fail = True
    with pytest.raises(RuntimeError, match="failed callback"):
        store.remove_repository("consumer")
    assert store.load() is before
    assert before.nodes[SOURCE].name == "send"
    assert before.async_flows


def test_delta_carries_plugin_metadata_and_rejects_unmarked_data(checkouts):
    native, _, _ = publish_batch(MemoryStore(), checkouts, local=True)
    snap = MemoryStore(index_plugins=[IndexPlugin("extension", _adapter)]).publish_repositories(
        native
    )
    for start, end in [(native, snap), (snap, native)]:
        after = GraphDelta.between(start, end).apply(start)
        assert after.index_plugins == end.index_plugins and after.async_flows == end.async_flows
    snap.index_plugins.clear()
    with pytest.raises(ValueError, match="Missing index plugin"):
        MemoryStore().save(snap)


@pytest.mark.parametrize("damage", ["line", "dangling", "inputs", "structure"])
def test_invalid_plugin_output_is_not_published(checkouts, damage):
    native, _, _ = publish_batch(MemoryStore(), checkouts, local=True)

    def broken(snap):
        _adapter(snap)
        if damage == "line":
            snap.async_flows[0].line = 600
        if damage == "dangling":
            snap.edges[-1].to_id = "missing"
        if damage == "inputs":
            snap.link_inputs.clear()
        if damage == "structure":
            snap.edges.pop(0)

    plugin = IndexPlugin("broken", broken)
    with pytest.raises(ValueError, match="Duplicate"):
        MemoryStore(index_plugins=[plugin, plugin])
    store = MemoryStore(index_plugins=[plugin])
    with pytest.raises(ValueError):
        store.save(native)
    assert not store.load().nodes


def test_http_providers_are_site_specific_and_do_not_create_services(checkouts):
    Path(checkouts[0], "app.py").write_text(
        "import requests\ndef send():\n" + "    requests.get('/status')\n" * 3
    )

    def classify(snap):
        for edge in snap.edges:
            if edge.kind == EdgeKind.CALLS_API and edge.evidence.line < 5:
                edge.props["external_provider"] = f"Service {edge.evidence.line}"

    store = MemoryStore(index_plugins=[IndexPlugin("classify", classify)])
    for _ in range(2):
        snap, _, _ = publish_batch(store, checkouts, local=True)
        assert len(snap.by_kind(NodeKind.SERVICE)) == 2
        consumed = consumed_apis(snap)
        assert consumed["summary"]["unresolved"] == 1
        assert consumed["summary"]["external"] == 2
        assert len(snap.unresolved) == 1
        graph = workspace_graph(snap, WorkspaceQuery())
        assert len({c.target_id for c in graph.calls}) == 3
        assert {n.provider for n in graph.nodes if n.kind == "external"} == {
            "Service 3",
            "Service 4",
        }
        assert {n.id for n in graph.nodes if n.kind in ("external", "unresolved")} == {
            t["id"] for t in consumed["targets"]
        }


@pytest.mark.parametrize("damage", ["flow", "resolved"])
def test_later_plugins_cannot_erase_evidence(checkouts, damage):
    def erase(snap):
        if damage == "flow":
            snap.async_flows[0].target_id = "missing"
        else:
            snap.edges = [edge for edge in snap.edges if edge.kind != EdgeKind.CALLS_API]

    store = MemoryStore(index_plugins=[IndexPlugin("one", _adapter), IndexPlugin("two", erase)])
    with pytest.raises(ValueError, match="preserve"):
        publish_batch(store, checkouts, local=True)
    assert not store.load().nodes


def test_distinct_http_invocations_on_the_same_line(checkouts):
    def twice(snap):
        _adapter(snap)
        first = snap.edges[-1]
        first.props["column"] = "3"
        second = first.model_copy(deep=True)
        second.props["column"] = "25"
        snap.add_edge(second)
        snap.add_edge(second.model_copy(deep=True))

    store = MemoryStore(index_plugins=[IndexPlugin("twice", twice)])
    snap, _, _ = publish_batch(store, checkouts, local=True)
    assert [c.column for c in workspace_graph(snap, WorkspaceQuery()).calls] == [3, 25]
    after = snap.model_copy(deep=True)
    after.edges = [edge for edge in after.edges if edge.props.get("column") != "25"]
    lost = lost_cross_repo_links(snap, after, {"consumer"})
    assert len(lost) == 1 and lost[0]["column"] == "25"
    for edge in after.edges:
        edge.props.pop("column", None)
    assert not lost_cross_repo_links(after, snap, {"consumer"})


def test_snapshot_api_serves_one_publication_without_allowing_changes(checkouts, tmp_path):
    from fastapi.testclient import TestClient

    from axon.api.app import create_app

    store = MemoryStore(index_plugins=[IndexPlugin("fixture", _adapter)])
    graph, _, _ = publish_batch(store, checkouts, local=True)
    path = tmp_path / "snapshot.json"
    save_snapshot_file(graph, path)
    with TestClient(create_app(snapshot=path)) as client:
        assert client.post("/api/v1/index", json={}).status_code == 405
        assert client.delete("/api/v1/repos/producer").status_code == 405
        response = client.get("/api/v1/workspace-graph")
        assert response.headers["X-Axon-Publication-Id"] == graph.publication_id
        assert response.json()["async_flows"][0]["plugin"] == "fixture"
        assert response.json()["calls"][0]["plugin"] == "fixture"
