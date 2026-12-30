"""Only evidenced Python module-level HTTP calls need a module symbol."""

from textwrap import dedent

import pytest

from axon.v1.indexer import index_repo
from axon.v1.models import EdgeKind, NodeKind, symbol_node_id
from axon.v1.parse_python import parse_python


def test_imported_verbs_share_a_module_caller_without_duplicating_methods():
    facts = parse_python(
        "setup.py",
        """import requests as rest
from httpx import request as send
url = "https://shop.example.test/items"
response = rest.post(url, json={})
if __name__ == "__main__":
    send(method="PATCH", url="/items/1")

class Worker:
    def read(self):
        return rest.get(url)
""",
    )
    assert [(c.caller, c.line, c.method, c.via, c.url) for c in facts.http_calls] == [
        ("<module>", 4, "POST", "requests", "https://shop.example.test/items"),
        ("<module>", 6, "PATCH", "httpx", "/items/1"),
        ("Worker.read", 10, "GET", "requests", "https://shop.example.test/items"),
    ]
    assert [c.column for c in facts.http_calls[:2]] == [12, 5]
    (module,) = [s for s in facts.symbols if s.qualified == "<module>"]
    assert (module.line_start, module.line_end) == (1, 10)


@pytest.mark.parametrize(
    "code",
    [
        "run()\nconfig.get('/items')\nrequests.get('/path')",
        "import requests as client\nclient = dict()\nclient.get('/items')",
        "import httpx as client\nclient = other()\nclient.get('/items')",
        "from requests import get\nget = print\nget('/items')",
        "from .requests import post\npost('/items')",
        "import httpx\nclient = lambda: httpx.get('/deferred')",
        "import requests\nrequests.Session()\nrequests.utils.get('/items')",
        "import requests\nrequests.get('not a URL')",
        "import httpx\nprices = {'/items': 1}\nprices.get('/items')",
    ],
)
def test_ordinary_expressions_do_not_create_module_evidence(code):
    facts = parse_python("app.py", code)
    assert facts.http_calls == []
    assert not any(s.qualified == "<module>" for s in facts.symbols)


def test_lambda_parameters_shadow_routes_without_leaking_http_scope():
    facts = parse_python(
        "app.py",
        """import httpx
from fastapi import FastAPI
app = FastAPI()
def handler(): pass
register = lambda app, value=httpx.get("/default"): (
    app.router.add_api_route("/shadowed", handler), httpx.get("/deferred")
)
app.router.add_api_route("/ready", handler)
httpx.get("/after")
""",
    )
    assert [route.path for route in facts.routes] == ["/ready"]
    assert [call.url for call in facts.http_calls] == ["/default", "/after"]


def test_module_calls_have_graph_evidence_and_test_files_stay_excluded(tmp_path):
    (tmp_path / "axon.yaml").write_text("repo: sample\nservices: [{id: shop, roots: ['.']}]\n")
    (tmp_path / "bootstrap.py").write_text(
        dedent("""\
            import requests
            import httpx
            url = "https://external.example.test/items"
            response = requests.post(url)
            httpx.get(current_url())
        """)
    )
    (tmp_path / "test_bootstrap.py").write_text("import requests\nrequests.post('/test')\n")
    snapshot, _ = index_repo(tmp_path, workers=1, use_cache=False)
    caller = symbol_node_id("sample", "bootstrap.py", "<module>")
    assert snapshot.nodes[caller].service_id == "shop"
    calls = [e for e in snapshot.edges if e.kind == EdgeKind.CALLS_API]
    assert {(e.from_id, e.evidence.file, e.evidence.line, e.props["method"]) for e in calls} == {
        (caller, "bootstrap.py", 4, "POST"),
        (caller, "bootstrap.py", 5, "GET"),
    }
    assert all(snapshot.nodes[e.to_id].kind == NodeKind.EXTERNAL_API for e in calls)
    assert all(n.file != "test_bootstrap.py" for n in snapshot.nodes.values())


def test_repeated_method_requests_on_one_line_keep_both_call_sites(tmp_path):
    (tmp_path / "axon.yaml").write_text("repo: sample\nservices: [{id: shop, roots: ['.']}]\n")
    (tmp_path / "client.py").write_text(
        "import requests\n"
        "class Reader:\n"
        "    def run(self):\n"
        "        return requests.get('/items'), requests.get('/items')\n"
    )
    snapshot, _ = index_repo(tmp_path, workers=1, use_cache=False)
    caller = symbol_node_id("sample", "client.py", "Reader.run")
    calls = [e for e in snapshot.edges if e.kind == EdgeKind.CALLS_API]
    assert len(calls) == 2
    assert calls[0].to_id == calls[1].to_id
    assert {(e.from_id, e.evidence.line, e.props["column"]) for e in calls} == {
        (caller, 4, "16"),
        (caller, 4, "40"),
    }
    assert symbol_node_id("sample", "client.py", "<module>") not in snapshot.nodes
