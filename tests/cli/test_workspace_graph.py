"""An explicitly selected plugin consumes the same graph as JSON export."""

import json
import sys
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from cli import app as cli_app
from cli.api_client import ApiClient, ApiConfig

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/graph-plugins/cross-repo.py"
GRAPH = {
    "format_version": 1,
    "publication_id": "one",
    "nodes": [
        {"id": "a", "kind": "api", "repo_id": "shop"},
        {"id": "b", "kind": "api", "repo_id": "billing"},
        {"id": "c", "kind": "api", "repo_id": "shop"},
        {"id": "unknown", "kind": "unresolved", "repo_id": ""},
    ],
    "calls": [
        {"source_ids": ["a", "c"], "repo_id": "shop", "target_id": "b"},
        {"source_ids": [], "repo_id": "jobs", "target_id": "b"},
        {"source_ids": ["a"], "repo_id": "shop", "target_id": "c"},
        {"source_ids": ["a"], "repo_id": "shop", "target_id": "unknown"},
    ],
    "limitations": ["Static calls only."],
}


def invoke(monkeypatch, *args, body=GRAPH, status=200):
    requests = []

    def serve(request):
        requests.append(request)
        return httpx.Response(status, json=body)

    def client_for(url):
        client = ApiClient(ApiConfig(url or "http://axon.test"))
        client._client.close()
        client._client = httpx.Client(
            base_url=client.config.api_url, transport=httpx.MockTransport(serve)
        )
        return client

    monkeypatch.setattr(cli_app, "_client_or_exit", client_for)
    result = CliRunner().invoke(cli_app.app, ["workspace-graph", *args])
    return result, requests


def test_workspace_export_and_exact_targets(monkeypatch):
    result, requests = invoke(monkeypatch)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == GRAPH
    assert len(requests) == 1
    assert requests[0].method == "GET" and requests[0].url.path == "/api/v1/workspace-graph"
    assert not requests[0].url.params
    result, requests = invoke(
        monkeypatch,
        "--api-url",
        "http://local.test",
        "--target-repo",
        "org/team",
        "--target-service",
        "ledger",
        "--transitive",
    )
    assert result.exit_code == 0
    assert requests[0].url.host == "local.test"
    assert dict(requests[0].url.params) == {
        "target_repo": "org/team",
        "target_service": "ledger",
        "transitive": "true",
    }
    endpoint = "endpoint::org/team::ledger::GET:/v1/{id}/graph"
    result, requests = invoke(monkeypatch, "--endpoint-id", endpoint)
    assert result.exit_code == 0
    assert dict(requests[0].url.params) == {"endpoint_id": endpoint}


@pytest.mark.parametrize(
    "args",
    [
        ["--target-service", "ledger"],
        ["--target-repo", "org/team", "--endpoint-id", "api"],
        ["--transitive"],
        ["--plugin", "relative"],
        ["--target-repo", ""],
    ],
)
def test_invalid_arguments_do_not_fetch_a_broader_graph(monkeypatch, args):
    result, requests = invoke(monkeypatch, *args)
    assert result.exit_code == 2
    assert not requests


def test_plugin_gets_stdin_and_propagates_exit_status(tmp_path, monkeypatch):
    monkeypatch.setenv("AXON_API_TOKEN", "test-only")
    monkeypatch.setenv("AXON_API_URL", "http://secret.test")
    plugin = tmp_path / "local plugin"
    received = tmp_path / "received"
    plugin.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"with open({str(received)!r}, 'w') as f:\n"
        "    json.dump([json.load(sys.stdin), list(os.environ), sys.argv], f)\n"
        "sys.exit(17)\n"
    )
    plugin.chmod(0o700)
    for body, status in [({**GRAPH, "format_version": 2}, 200), (GRAPH, 404)]:
        result, _ = invoke(monkeypatch, "--plugin", str(plugin), body=body, status=status)
        assert result.exit_code == 1
        assert not received.exists()
    result, _ = invoke(monkeypatch, "--plugin", str(plugin))
    assert result.exit_code == 17, result.output
    graph, env, args = json.loads(received.read_text())
    assert graph == GRAPH
    assert not {"AXON_API_TOKEN", "AXON_API_URL"} & set(env)
    assert args == [str(plugin)]


def test_example_plugin_counts_each_cross_repo_call_once(monkeypatch, capfd):
    result, _ = invoke(monkeypatch, "--plugin", str(EXAMPLE))
    assert result.exit_code == 0, result.output
    assert json.loads(capfd.readouterr().out) == {
        "publication_id": "one",
        "links": [
            {"from_repo": "jobs", "to_repo": "billing", "calls": 1},
            {"from_repo": "shop", "to_repo": "billing", "calls": 1},
        ],
        "limitations": GRAPH["limitations"],
    }
