import json

import pytest
from axon_mcp import server
from axon_mcp.config import Config


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "filters",
    [
        {},
        {"target_repo": "finance"},
        {"target_repo": "finance", "target_service": "ledger", "transitive": True},
        {"endpoint_id": "endpoint::finance::ledger::GET:/v1/entries", "transitive": False},
    ],
)
async def test_workspace_graph_preserves_scope_and_evidence(monkeypatch, filters):
    from axon_mcp.tools import workspace_graph

    result = {
        "publication_id": "current",
        "nodes": [{"id": "repo::finance", "kind": "repo"}],
        "calls": [{"file": "billing.py", "line": 12, "rule": "client:ledger"}],
        "limitations": ["Partial index"],
    }
    calls = []

    async def proxy(method, path, params):
        calls.append((method, path, params))
        return result

    monkeypatch.setattr(server, "load_config", Config)
    monkeypatch.setattr(workspace_graph, "proxy_call", proxy)
    content = await server.call_tool("axon_workspace_graph", filters)
    assert calls == [("GET", "/api/v1/workspace-graph", filters)]
    assert json.loads(content[0].text) == result
