"""Workspace graph and destination filters against real multi-repository publications."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from axon.api.app import create_app
from axon.v1.models import endpoint_node_id, repo_node_id, service_node_id

ROUTE = "/api/v1/workspace-graph"


def _api(repo: str, path: str = "/run") -> str:
    return endpoint_node_id(repo, "api", "GET", path)


def _checkout(parent: Path, name: str, code: str) -> str:
    root = parent / name
    root.mkdir()
    (root / "axon.yaml").write_text(
        f"repo: {name}\nservices:\n- id: api\n  roots: ['.']\n"
        f"  base_urls: ['https://{name}.example']\n"
    )
    (root / "app.py").write_text(
        "from fastapi import FastAPI\nimport requests\napp = FastAPI()\n" + code
    )
    return str(root)


def test_workspace_covers_ten_repos_shared_helpers_and_standalone_callers(tmp_path, monkeypatch):
    monkeypatch.setenv("AXON_INDEX_WORKERS", "1")
    roots = [
        _checkout(
            tmp_path,
            "shop",
            """@app.get('/run')
def list_orders():
    return fetch()

@app.get('/other')
def other():
    return fetch()

def fetch():
    requests.get('https://orders.example/run')
    return requests.get('https://orders.example/run')
""",
        ),
        _checkout(
            tmp_path,
            "orders",
            """@app.get('/run')
def run():
    return requests.get('https://books.example/run')
""",
        ),
        _checkout(
            tmp_path,
            "books",
            """@app.get('/run')
def run():
    return requests.get('https://orders.example/run')
""",
        ),
        _checkout(
            tmp_path, "worker", "def sync():\n    requests.get('https://books.example/run')\n"
        ),
        _checkout(tmp_path, "empty", ""),
        _checkout(tmp_path, "partial", "def syntax_error(:\n"),
        *[
            _checkout(tmp_path, f"copy{i}", "@app.get('/run')\ndef run():\n    return 1\n")
            for i in range(4)
        ],
    ]
    with TestClient(create_app()) as client:
        batch = client.post("/api/v1/index/batch", json={"repo_paths": roots})
        assert batch.status_code == 200, batch.text
        publication_id = batch.json()["publication_id"]
        result = client.get(ROUTE)
        assert result.status_code == 200, result.text
        graph = result.json()
        assert graph["format_version"] == 1
        assert result.headers["X-Axon-Publication-Id"] == graph["publication_id"] == publication_id
        assert str(tmp_path) not in result.text
        assert client.get(ROUTE).json() == graph
        nodes = {n["id"]: n for n in graph["nodes"]}
        assert sum(n["kind"] == "repo" for n in nodes.values()) == 10
        assert sum(n["kind"] == "service" for n in nodes.values()) == 10
        assert nodes[service_node_id("empty", "api")]["kind"] == "service"
        assert nodes[repo_node_id("partial")]["graph_status"] == "partial"
        assert nodes[repo_node_id("partial")]["file_degraded"] == 1
        assert any("partial" in note for note in graph["limitations"])
        assert nodes[_api("books")]["handled"]
        assert nodes[_api("books")]["handlers"][0]["file"] == "app.py"
        assert len(graph["calls"]) == 5
        sites = [c for c in graph["calls"] if c["repo_id"] == "shop"]
        assert [s["line"] for s in sites] == [13, 14]
        for site in sites:
            assert set(site["source_ids"]) == {_api("shop"), _api("shop", "/other")}
            assert site["target_id"] == _api("orders")
            assert site["caller"].endswith("fetch")
            assert site["file"] == "app.py"
            assert site["rule"] == "base-url:orders.example"
            assert site["confidence"] == "INFERRED"
        params = {"target_repo": "books", "target_service": "api"}
        direct = client.get(ROUTE, params=params).json()
        assert direct["query"] == {**params, "endpoint_id": None, "transitive": False}
        assert any("partial" in note for note in direct["limitations"])
        assert direct["calls"] == [s for s in graph["calls"] if s["target_id"] == _api("books")]
        assert next(s for s in direct["calls"] if s["repo_id"] == "worker")["source_ids"] == []
        assert {n["repo_id"] for n in direct["nodes"]} == {"books", "orders", "worker"}
        assert client.get(ROUTE, params={"target_repo": "books"}).json()["calls"] == direct["calls"]
        trace = client.get(ROUTE, params={"endpoint_id": _api("books"), "transitive": True}).json()
        assert trace["calls"] == graph["calls"]
        assert {n["repo_id"] for n in trace["nodes"]} == {"books", "orders", "worker", "shop"}
        empty = client.get(ROUTE, params={"target_repo": "empty"}).json()
        assert empty["calls"] == []
        assert {n["kind"] for n in empty["nodes"]} == {"repo", "service"}
        assert client.delete("/api/v1/repos/books").status_code == 200
        assert client.get(ROUTE, params=params).status_code == 404
        latest = client.get(ROUTE).json()
        assert latest["publication_id"] != publication_id
        assert any(n["kind"] == "unresolved" for n in latest["nodes"])
        assert not any(s["target_id"] == _api("books") for s in latest["calls"])


def test_external_calls_keep_safe_identity_and_cannot_match_an_indexed_route(tmp_path, monkeypatch):
    monkeypatch.setenv("AXON_INDEX_WORKERS", "1")
    root = _checkout(
        tmp_path,
        "orders",
        """import redis
cache = redis.Redis()

@app.get('/run')
def run():
    cache.get('hidden_argument')
    requests.get('https://person:hidden_value@elsewhere.example/run?hidden_query#hidden_fragment')
    return requests.get('https://other.example/run')
""",
    )
    with TestClient(create_app()) as client:
        assert client.post("/api/v1/index/batch", json={"repo_paths": [root]}).status_code == 200
        result = client.get(ROUTE)
        assert "hidden_" not in result.text
        rows = result.json()["nodes"]
        assert {n["provider"] for n in rows if n["kind"] == "external"} == {"redis"}
        unknowns = [n for n in rows if n["kind"] == "unresolved"]
        assert len({n["id"] for n in unknowns}) == 2
        assert all(n["repo_id"] == "" for n in unknowns)
        assert client.get(ROUTE, params={"endpoint_id": _api("orders")}).json()["calls"] == []


def test_missing_declared_target_retains_its_intent_without_claiming_ownership(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("AXON_INDEX_WORKERS", "1")
    root = _checkout(tmp_path, "shop", "@app.get('/run')\ndef run():\n    return 1\n")
    with (Path(root) / "axon.yaml").open("a") as config:
        config.write(
            "  calls:\n"
            "    - id: notify\n"
            "      from_api: GET /run\n"
            "      to: {repo: mail, service: sender, method: POST, path: /notify}\n"
            "      evidence: {file: app.py, line: 6, text: hidden_source_line}\n"
        )
    with TestClient(create_app()) as client:
        batch = client.post("/api/v1/index/batch", json={"repo_paths": [root]})
        assert batch.status_code == 200, batch.text
        response = client.get(ROUTE)
        assert "hidden_source_line" not in response.text
        graph = response.json()
        target = next(n for n in graph["nodes"] if n["kind"] == "unresolved")
        assert target["label"] == "POST /notify (intended for mail::sender)"
        assert target["repo_id"] == target["service_id"] == ""
        assert graph["calls"][0]["target_id"] == target["id"]
        assert client.get(ROUTE, params={"target_repo": "mail"}).status_code == 404


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"target_repo": "unknown"}, 404),
        ({"target_service": "api"}, 400),
        ({"target_repo": "shop", "endpoint_id": _api("shop")}, 400),
        ({"endpoint_id": "repo::shop"}, 404),
        ({"transitive": "true"}, 400),
        ({"target_repo": ""}, 422),
        ({"targt_repo": "shop"}, 422),
    ],
)
def test_invalid_destination_never_broadens_scope(params, status):
    response = TestClient(create_app()).get(ROUTE, params=params)
    assert response.status_code == status
