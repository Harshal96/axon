import pytest

from axon.v1.indexer import index_repo
from axon.v1.models import EdgeKind, NodeKind

pytestmark = pytest.mark.tier1


def _eps(snap):
    return {
        (e.service_id, e.props["method"], e.props["path"])
        for e in snap.by_kind(NodeKind.API_ENDPOINT)
    }


def test_monorepo_fastapi_and_spec_reconciled(monorepo_snap):
    eps = _eps(monorepo_snap)
    assert ("payment", "POST", "/v1/charges") in eps
    assert ("payment", "GET", "/v1/charges/{charge_id}") in eps
    assert ("payment", "GET", "/v1/legacy") in eps  # spec-only
    assert ("checkout", "POST", "/checkout") in eps
    charge = next(
        e
        for e in monorepo_snap.by_kind(NodeKind.API_ENDPOINT)
        if e.props["path"] == "/v1/charges" and e.props["method"] == "POST"
    )
    assert charge.props["source"] == "both"
    handler = monorepo_snap.handler_of(charge.id)
    assert handler is not None and handler.name == "create_charge"


def test_disconnected_generated_client_is_linked(monorepo_snap):
    checkout = next(
        e for e in monorepo_snap.by_kind(NodeKind.API_ENDPOINT) if e.props["path"] == "/checkout"
    )
    targets = {t.id for t in monorepo_snap.outbound_endpoints(checkout.id)}
    assert any("POST:/v1/charges" in t for t in targets)
    orders = next(
        e
        for e in monorepo_snap.by_kind(NodeKind.API_ENDPOINT)
        if e.props["path"] == "/checkout/{order_id}/status"
    )
    targets = {t.props.get("path") for t in monorepo_snap.outbound_endpoints(orders.id)}
    assert "/v1/charges/{charge_id}" in targets


def test_explicit_registrations_match_fastapi_runtime(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    (tmp_path / "axon.yaml").write_text(
        "version: 1\nrepo: demo\nservices:\n  - id: catalog\n"
        "    roots: [svc]\n    language: python\n"
    )
    svc = tmp_path / "svc"
    svc.mkdir()
    source = """from fastapi import APIRouter, FastAPI
api = FastAPI()
router = APIRouter(prefix="/v1")

async def status(): return {"ok": True}

def ready(): return {"ready": True}

api.router.add_api_route("/ready", ready, methods=["GET", "POST"], operation_id="readyProbe")
router.add_api_route("/status", status, methods=["GET", "POST"], operation_id="statusProbe")

@router.get("/control")
def control(): return {}

api.include_router(router=router)
"""
    (svc / "routes.py").write_text(source)
    namespace = {}
    exec(compile(source, "svc/routes.py", "exec"), namespace)
    api = namespace["api"]
    assert isinstance(api, FastAPI)
    # Inspect the actual registered handlers and exercise the mounted routes.
    from fastapi.routing import APIRoute

    runtime = {
        (method.lower(), route.path): (
            route.endpoint.__name__,
            route.operation_id or route.endpoint.__name__,
        )
        for route in [*api.router.routes, *namespace["router"].routes]
        if isinstance(route, APIRoute)
        for method in route.methods
    }
    with TestClient(api) as client:
        for method, path in runtime:
            assert client.request(method, path).status_code == 200
    assert set(runtime) == {
        ("get", "/ready"),
        ("post", "/ready"),
        ("get", "/v1/status"),
        ("post", "/v1/status"),
        ("get", "/v1/control"),
    }
    snapshot, _ = index_repo(str(tmp_path))
    indexed = {}
    for ep in snapshot.by_kind(NodeKind.API_ENDPOINT):
        handler = snapshot.handler_of(ep.id)
        assert handler is not None and handler.file == "svc/routes.py"
        assert "def " + handler.name + "(" in source.splitlines()[handler.line_start - 1]
        if ep.props["path"] == "/ready":
            assert ep.file == "svc/routes.py"
            assert "api.router.add_api_route(" in source.splitlines()[ep.line_start - 1]
        indexed[ep.props["method"].lower(), ep.props["path"]] = (
            handler.name,
            ep.props["operation_id"],
        )
    assert indexed == runtime


def test_unknown_mount_prefix_never_produces_an_unmounted_route(tmp_path):
    (tmp_path / "axon.yaml").write_text(
        "version: 1\nrepo: demo\nservices:\n  - id: svc\n    roots: [api]\n    language: python\n"
    )
    api = tmp_path / "api"
    api.mkdir()
    (api / "routes.py").write_text(
        "from fastapi import APIRouter, FastAPI\napp = FastAPI()\n"
        "router = APIRouter()\ndef status(): pass\n"
        "router.add_api_route('/status', status)\n"
        "app.include_router(router=router, prefix=get_prefix())\n"
        'app.include_router(router=router, prefix=f"/{get_prefix()}")\n'
        "app.include_router(router=router, prefix='/known')\n"
    )
    snapshot, _ = index_repo(str(tmp_path))
    assert _eps(snapshot) == {("svc", "GET", "/known/status")}


def test_explicit_fastapi_route_keeps_registration_and_handler_locations(fixtures):
    root = fixtures.parent / "evals" / "python-fastapi-router"
    snapshot, _ = index_repo(str(root))
    ep = next(
        e
        for e in snapshot.by_kind(NodeKind.API_ENDPOINT)
        if e.props["method"] == "GET" and e.props["path"] == "/internal/v1/ops/checks/status"
    )
    assert ep.file == "services/orders/app.py"
    assert "checks.add_api_route(" in (root / ep.file).read_text().splitlines()[ep.line_start - 1]
    handler = snapshot.handler_of(ep.id)
    assert handler is not None and handler.file == "services/orders/checks.py"
    assert (root / handler.file).read_text().splitlines()[
        handler.line_start - 1
    ] == "def check_catalog():"


def test_django_routes(fixtures):
    snap, _ = index_repo(str(fixtures / "django_app"))
    eps = _eps(snap)
    assert ("shop", "ANY", "/orders") in eps
    assert ("shop", "ANY", "/orders/{order_id}") in eps
    ep = next(
        e for e in snap.by_kind(NodeKind.API_ENDPOINT) if e.props["path"] == "/orders/{order_id}"
    )
    handler = snap.handler_of(ep.id)
    assert handler is not None and handler.name == "get_order"
    assert "load_order" in {snap.nodes[s].name for s in snap.call_closure(handler.id)}


def test_spring_routes_and_external_call(fixtures):
    snap, _ = index_repo(str(fixtures / "spring_app"))
    eps = _eps(snap)
    assert ("billing", "POST", "/v1/charges") in eps
    assert ("billing", "GET", "/v1/charges/{id}") in eps
    ep = next(e for e in snap.by_kind(NodeKind.API_ENDPOINT) if e.props["method"] == "POST")
    out = snap.outbound_endpoints(ep.id)
    assert out and out[0].kind == NodeKind.EXTERNAL_API
    assert snap.unresolved  # ledger service is not indexed


def test_go_cross_service_call(fixtures):
    snap, _ = index_repo(str(fixtures / "go_app"))
    eps = _eps(snap)
    assert ("orders", "POST", "/orders") in eps
    assert ("payments", "POST", "/v1/charges") in eps
    orders = next(
        e
        for e in snap.by_kind(NodeKind.API_ENDPOINT)
        if e.service_id == "orders" and e.props["method"] == "POST"
    )
    targets = {t.service_id for t in snap.outbound_endpoints(orders.id)}
    assert targets == {"payments"}


def test_vertx_router_and_webclient(fixtures):
    snap, _ = index_repo(str(fixtures / "vertx_app"))
    eps = _eps(snap)
    assert ("gateway", "POST", "/v1/charges") in eps
    assert ("gateway", "GET", "/health") in eps
    ep = next(e for e in snap.by_kind(NodeKind.API_ENDPOINT) if e.props["method"] == "POST")
    handler = snap.handler_of(ep.id)
    assert handler is not None and handler.name == "createCharge"
    out = snap.outbound_endpoints(ep.id)
    assert out and out[0].kind == NodeKind.EXTERNAL_API


def test_top_level_venv_and_worktrees_are_not_indexed(tmp_path):
    from axon.v1.servicemap import ServiceMap, is_ignored

    sm = ServiceMap(repo="r")
    assert is_ignored(sm, ".venv/lib/site.py")
    assert is_ignored(sm, "node_modules/pkg/index.py")
    assert is_ignored(sm, ".worktrees/wip/svc/app.py")

    (tmp_path / "axon.yaml").write_text(
        "version: 1\nrepo: r\nservices:\n  - id: svc\n    roots: [svc]\n    language: python\n",
        encoding="utf-8",
    )
    for rel in ("svc/app.py", ".venv/lib/fake.py", ".worktrees/w/svc/app.py"):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("def f():\n    return 1\n", encoding="utf-8")

    snap, _ = index_repo(str(tmp_path))
    files = {n.file for n in snap.by_kind(NodeKind.SOURCE_FILE)}
    assert files == {"svc/app.py"}


def test_parallel_index_matches_serial(fixtures):
    serial, _ = index_repo(str(fixtures / "monorepo"), workers=1)
    parallel, _ = index_repo(str(fixtures / "monorepo"), workers=2)

    def fingerprint(snap):
        nodes = sorted((n.id, n.kind.value) for n in snap.nodes.values())
        edges = sorted((e.from_id, e.to_id, e.kind.value, e.evidence.line) for e in snap.edges)
        return nodes, edges, sorted(snap.unresolved)

    assert fingerprint(parallel) == fingerprint(serial)


def test_many_cross_calls_resolve_via_suffix_index(tmp_path):
    import time

    svc = tmp_path / "svc"
    svc.mkdir()
    (tmp_path / "axon.yaml").write_text(
        "version: 1\nrepo: r\nservices:\n  - id: svc\n    roots: [svc]\n    language: python\n",
        encoding="utf-8",
    )
    for f in range(30):
        body = "".join(
            f"def fn_{f}_{k}(x):\n    return fn_{(f + 1) % 30}_{k}(x)\n" for k in range(40)
        )
        (svc / f"mod{f}.py").write_text(body, encoding="utf-8")

    started = time.perf_counter()
    snap, _ = index_repo(str(tmp_path))
    assert time.perf_counter() - started < 20  # old per-call full scan took far longer
    calls = [e for e in snap.edges if e.kind.value == "CALLS"]
    assert len(calls) >= 1200


def _mini_repo(tmp_path, files: dict[str, str], extra_yaml: str = ""):
    (tmp_path / "axon.yaml").write_text(
        "version: 1\nrepo: r\nservices:\n  - id: svc\n    roots: [svc]\n"
        "    language: python\n" + extra_yaml,
        encoding="utf-8",
    )
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp_path


def test_index_timings_are_filled(fixtures):
    from axon.v1.indexer import IndexTimings

    timings = IndexTimings()
    index_repo(str(fixtures / "monorepo"), timings=timings, use_cache=False)
    assert timings.total_s > 0
    assert timings.files_total > 0
    assert timings.files_parsed == timings.files_total
    assert timings.files_cached == 0


def test_second_index_uses_facts_cache(tmp_path, monkeypatch):
    import axon.v1.indexer as indexer

    repo = _mini_repo(
        tmp_path,
        {"svc/a.py": "def f():\n    return g()\n", "svc/b.py": "def g():\n    return 1\n"},
    )
    monkeypatch.setenv("AXON_FACTS_CACHE_DIR", str(tmp_path / "cache"))
    from axon.v1.indexer import IndexTimings

    first = IndexTimings()
    snap1, _ = index_repo(str(repo), workers=1, timings=first)
    assert first.files_parsed == 2 and first.files_cached == 0

    def boom(rel, text):
        raise AssertionError("parser must not run on a warm cache")

    monkeypatch.setitem(indexer.PARSERS, ".py", boom)
    second = IndexTimings()
    snap2, _ = index_repo(str(repo), workers=1, timings=second)
    assert second.files_cached == 2 and second.files_parsed == 0
    assert {n.id for n in snap2.nodes.values()} == {n.id for n in snap1.nodes.values()}


def test_cache_shared_across_paths_and_disabled_by_env(tmp_path, monkeypatch):
    repo = _mini_repo(
        tmp_path,
        {"svc/a.py": "def same():\n    return 1\n", "svc/b.py": "def same():\n    return 1\n"},
    )
    monkeypatch.setenv("AXON_FACTS_CACHE_DIR", str(tmp_path / "cache"))
    snap, _ = index_repo(str(repo), workers=1)
    files = {n.file for n in snap.by_kind(NodeKind.SOURCE_FILE)}
    assert files == {"svc/a.py", "svc/b.py"}

    monkeypatch.setenv("AXON_FACTS_CACHE", "0")
    index_repo(str(repo), workers=1)
    cache_files = (
        list((tmp_path / "cache").rglob("*.json")) if (tmp_path / "cache").exists() else []
    )
    before = len(cache_files)
    (tmp_path / "svc/c.py").write_text("def other():\n    return 2\n", encoding="utf-8")
    index_repo(str(repo), workers=1)
    after = list((tmp_path / "cache").rglob("*.json"))
    assert len(after) == before


def test_scope_policy_knobs(tmp_path):
    repo = _mini_repo(
        tmp_path,
        {
            "svc/app.py": "def prod():\n    return 1\n",
            "svc/test_app.py": "def test_prod():\n    return 1\n",
            "outside/util.py": "def loose():\n    return 1\n",
        },
    )
    names = {n.name for n in index_repo(str(repo), use_cache=False)[0].by_kind(NodeKind.SYMBOL)}
    # Defaults: test files are excluded, unowned files are included.
    assert {"prod", "loose"} <= names
    assert "test_prod" not in names

    _mini_repo(
        tmp_path,
        {
            "svc/app.py": "def prod():\n    return 1\n",
            "svc/test_app.py": "def test_prod():\n    return 1\n",
            "outside/util.py": "def loose():\n    return 1\n",
        },
        extra_yaml="index:\n  exclude_tests: false\n",
    )
    names = {n.name for n in index_repo(str(repo), use_cache=False)[0].by_kind(NodeKind.SYMBOL)}
    assert {"prod", "test_prod", "loose"} <= names

    _mini_repo(
        tmp_path,
        {
            "svc/app.py": "def prod():\n    return 1\n",
            "svc/test_app.py": "def test_prod():\n    return 1\n",
            "outside/util.py": "def loose():\n    return 1\n",
        },
        extra_yaml="index:\n  include_unowned: false\n  exclude_tests: true\n",
    )
    names = {n.name for n in index_repo(str(repo), use_cache=False)[0].by_kind(NodeKind.SYMBOL)}
    assert names == {"prod"}


def test_is_test_path_predicate():
    from axon.v1.indexer import _is_test_path

    for rel in (
        "a/tests/x.py",
        "svc/test_app.py",
        "a/b_test.go",
        "src/test/java/F.java",
        "FTest.java",
        "svc/conftest.py",
        "svc/util_tests.py",
        "e2e/flow.py",
        "pkg/test_utils/helper.py",
        "FTestCase.java",
        "svc/orders.test.ts",
        "src/data.spec.mjs",
    ):
        assert _is_test_path(rel), rel
    for rel in ("svc/testing.py", "svc/contest.py", "svc/latest.py", "src/main/java/F.java"):
        assert not _is_test_path(rel), rel


def test_express_mounts_expand_nested_router_paths():
    from axon.v1.facts import FileFacts, IncludeFact, RouteFact
    from axon.v1.indexer import _effective_routes

    facts = FileFacts(
        "svc/api.ts",
        "typescript",
        routes=[RouteFact("GET", "/orders", "list", 8, "express", router="orders")],
        includes=[
            IncludeFact("/v1", "", 9, symbol="orders", kind="express", router="parent"),
            IncludeFact("/api", "", 10, symbol="parent", kind="express", router="app"),
        ],
    )
    assert [route.path for route in _effective_routes([facts])[facts.path]] == ["/api/v1/orders"]


def test_declarations_and_compiled_javascript_are_excluded(tmp_path):
    from axon.v1.indexer import collect_files
    from axon.v1.servicemap import load_service_map

    repo = _mini_repo(
        tmp_path,
        {
            "svc/index.ts": "export class Real {}",
            "svc/types.d.ts": "export declare class Real {}",
            "svc/types.d.mts": "export declare class Real {}",
            "svc/types.d.cts": "export declare class Real {}",
            "svc/.next/server/chunks/app.js": "class Built {}",
            "svc/.pnp.cjs": "class Dependency {}",
            "svc/node_modules/package/index.cjs": "class Dependency {}",
            "svc/dist/api.js": "class Built {}",
        },
    )
    assert collect_files(repo, load_service_map(repo)) == ["svc/index.ts"]


def test_javascript_local_function_is_not_redirected_to_a_module_with_the_same_name():
    from axon.v1.facts import FileFacts, SymFact
    from axon.v1.indexer import _CallResolver

    local = FileFacts(
        "svc/app.js", "javascript", symbols=[SymFact("outer.read", "read", "FUNCTION", 2, 4)]
    )
    other = FileFacts(
        "svc/outer.js", "javascript", symbols=[SymFact("read", "read", "FUNCTION", 1, 2)]
    )
    resolver = _CallResolver([local, other], {})
    assert resolver.resolve("outer.read", local.path) == [(local.path, "outer.read")]


def test_test_code_never_becomes_nodes_by_default(tmp_path):
    repo = _mini_repo(
        tmp_path,
        {
            "svc/app.py": "class Widget:\n    def render(self):\n        return 1\n\n"
            "def test_connection():\n    return True\n",
            "svc/test_widget.py": "class TestWidget:\n    def test_render(self):\n        pass\n",
            "svc/tests/helper.py": "def helper():\n    return 1\n",
            "svc/conftest.py": "def fixture_one():\n    return 1\n",
            "svc/WidgetTest.java": "class WidgetTest { void testIt() {} }\n",
            "svc/main_test.go": "package svc\nfunc TestMain() {}\n",
        },
    )
    snap, _ = index_repo(str(repo), use_cache=False)
    names = {n.name for n in snap.by_kind(NodeKind.SYMBOL)}
    files = {n.file for n in snap.by_kind(NodeKind.SOURCE_FILE)}
    test_names = {"TestWidget", "test_render", "helper", "fixture_one", "WidgetTest", "TestMain"}
    assert test_names.isdisjoint(names)
    assert files == {"svc/app.py"}
    # A test-named production symbol in a production file stays.
    assert {"Widget", "test_connection"} <= names


def test_progress_and_cancellation(fixtures):
    import threading

    from axon.v1.indexer import IndexCancelled

    calls: list[tuple[str, int, int]] = []
    index_repo(
        str(fixtures / "monorepo"),
        use_cache=False,
        progress=lambda p, d, t: calls.append((p, d, t)),
    )
    phases = [c[0] for c in calls]
    assert phases.index("parse") < phases.index("calls")
    parse_dones = [d for p, d, _ in calls if p == "parse"]
    assert parse_dones == sorted(parse_dones)

    event = threading.Event()

    def set_on_symbols(phase, done, total):
        if phase == "symbols":
            event.set()

    with pytest.raises(IndexCancelled):
        index_repo(
            str(fixtures / "monorepo"),
            use_cache=False,
            progress=set_on_symbols,
            cancelled=event,
        )


def test_index_aggregates_parse_diagnostics(tmp_path):
    repo = _mini_repo(
        tmp_path,
        {
            "svc/a.py": "PAT = '\\d'\nPAT2 = '\\s'\n\ndef f():\n    return 1\n",
            "svc/b.py": "def g():\n    return 1\n",
        },
    )
    snap, _ = index_repo(str(repo), workers=1, use_cache=False)
    assert len(snap.diagnostics) == 2
    assert snap.diagnostics[0].startswith("svc/a.py:1: invalid escape sequence")
    assert snap.diagnostics[1].startswith("svc/a.py:2: invalid escape sequence")
    assert snap.by_kind(NodeKind.REPO)[0].props["graph_status"] == "complete"


def test_unsound_takes_precedence_over_partial_even_when_diagnostics_are_capped(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("axon.v1.indexer.MAX_SNAPSHOT_DIAGNOSTICS", 1)
    methods = "\n".join(f" def handle_{i}(self): pass" for i in range(26))
    repo = _mini_repo(
        tmp_path,
        {
            "svc/bad.py": "def broken(:\n",
            "svc/dispatch.py": "class D:\n def run(self, name): getattr(self, f'handle_{name}')()\n"
            + methods,
        },
    )
    snap, _ = index_repo(repo, workers=1, use_cache=False)
    marker = snap.by_kind(NodeKind.REPO)[0].props
    assert marker["graph_status"] == "unsound"
    assert marker["graph_unsound"] == "true"
    assert marker["file_degraded"] == "1"


def test_index_no_stderr_noise_under_pool(tmp_path, capfd):
    repo = _mini_repo(
        tmp_path,
        {
            "svc/a.py": "PAT = '\\d'\n\ndef f():\n    return 1\n",
            "svc/b.py": "PAT = '\\s'\n\ndef g():\n    return 1\n",
        },
    )
    serial, _ = index_repo(str(repo), workers=1, use_cache=False)
    parallel, _ = index_repo(str(repo), workers=2, use_cache=False)
    err = capfd.readouterr().err
    assert "SyntaxWarning" not in err and "DeprecationWarning" not in err
    assert parallel.diagnostics == serial.diagnostics


def _two_service_repo(tmp_path, client_yaml: str, view_body: str):
    (tmp_path / "axon.yaml").write_text(
        "version: 1\nrepo: r\n"
        "services:\n"
        "  - id: consumer\n    roots: [consumer]\n    language: python\n    framework: fastapi\n"
        + client_yaml
        + "  - id: payments\n    roots: [payments]\n    language: python\n    framework: fastapi\n"
        "shared: [libs]\n",
        encoding="utf-8",
    )

    def write_rel(rel: str, text: str) -> None:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    write_rel(
        "payments/app.py",
        "from fastapi import FastAPI\napp = FastAPI()\n\n"
        "@app.get('/api/v1/payments', operation_id='v1_payment_list')\n"
        "def list_payments():\n    return []\n",
    )
    write_rel(
        "libs/retry_utils.py",
        "def _loop(fn):\n    return fn()\n\n"
        "def call_with_retry(fn):\n    return _loop(lambda: fn())\n\n"
        "def call_payments_api(fn):\n    return call_with_retry(fn)\n",
    )
    write_rel("consumer/app.py", view_body)
    return tmp_path


_CLIENT_YAML = (
    "    clients:\n      - id: paymentscli\n        packages: [paymentscli]\n"
    "        factories: [settings.GET_PAYMENTS_API]\n        target_service: payments\n"
)
_VIEW = (
    "import settings\nfrom fastapi import FastAPI\nfrom retry_utils import call_payments_api\n"
    "app = FastAPI()\n\n@app.get('/orders')\ndef view():\n"
    "    api = settings.GET_PAYMENTS_API()\n    return call_payments_api(api.v1_payment_list)\n"
)


def _calls_api_targets(snap):
    return {
        (snap.nodes[e.from_id].name, snap.nodes[e.to_id].name)
        for e in snap.edges
        if e.kind.value == "CALLS_API"
    }


def test_factory_client_without_generated_source_resolves(tmp_path):
    # pip-installed client: no generated symbols on disk; the declared
    # factory + operationId still produce the edge.
    repo = _two_service_repo(tmp_path, _CLIENT_YAML, _VIEW)
    snap, _ = index_repo(str(repo), use_cache=False)
    assert ("view", "GET /api/v1/payments") in _calls_api_targets(snap)


def test_undeclared_factory_stays_unresolved(tmp_path):
    repo = _two_service_repo(tmp_path, "", _VIEW)
    snap, _ = index_repo(str(repo), use_cache=False)
    assert ("view", "GET /api/v1/payments") not in _calls_api_targets(snap)


def test_call_through_synthesis_at_scale():
    # Regression: resolve() used to scan every symbol per call, which
    # hung large repos in this stage. Build the symbol table directly
    # and check the wrapper chain still resolves through the noise.
    import threading

    from axon.v1.facts import CallFact, FileFacts, SymFact
    from axon.v1.indexer import IndexCancelled, _synthesize_call_throughs
    from axon.v1.servicemap import ServiceMap

    facts = FileFacts(path="svc/app.py", language="python")
    for i in range(30_000):
        facts.symbols.append(
            SymFact(
                qualified=f"pkg{i}.mod{i}.fn{i}",
                name=f"fn{i}",
                kind="FUNCTION",
                line_start=1,
                line_end=1,
                params=["x"],
            )
        )
        if i < 3_000:  # call traffic: every call used to trigger a full scan
            facts.calls.append(CallFact(f"pkg{i}.mod{i}.fn{i}", f"ext{i}.run{i}", 1))
    facts.symbols += [
        SymFact("wrap", "wrap", "FUNCTION", 1, 1, params=["fn"]),
        SymFact("target", "target", "FUNCTION", 1, 1),
        SymFact("view", "view", "FUNCTION", 1, 1),
    ]
    facts.calls += [
        CallFact("wrap", "fn", 1),
        CallFact("view", "wrap", 2, callable_args=[(0, "target")]),
    ]
    _synthesize_call_throughs([facts], ServiceMap(repo="r"))
    assert CallFact("view", "target", 2) in facts.calls

    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(IndexCancelled):
        _synthesize_call_throughs([facts], ServiceMap(repo="r"), cancelled)


def test_django_cbv_merges_onto_spec_endpoint(tmp_path):
    repo = _mini_repo(
        tmp_path,
        {
            "svc/swagger.json": (
                '{"openapi":"3.0.0","info":{"title":"t","version":"1"},'
                '"paths":{"/v1/items/{item_id}":{"put":{"operationId":"itemUpsert",'
                '"responses":{"200":{"description":"ok"}}}}}}'
            ),
            "svc/urls.py": (
                "from django.urls import path\nfrom views import ItemView\n"
                "urlpatterns = [path('v1/items/<uuid:item_id>', ItemView.as_view())]\n"
            ),
            "svc/views.py": (
                "import requests\n\nclass ItemView:\n"
                "    def put(self, request, item_id):\n"
                "        return requests.get('https://example.com/x')\n"
            ),
        },
        extra_yaml="    framework: django\n    specs: [svc/swagger.json]\n",
    )
    snap, _ = index_repo(str(repo), use_cache=False)
    eps = snap.by_kind(NodeKind.API_ENDPOINT)
    assert [(e.props["method"], e.props["path"], e.props["source"]) for e in eps] == [
        ("PUT", "/v1/items/{item_id}", "both")
    ]
    handler = snap.handler_of(eps[0].id)
    assert handler is not None and handler.name == "put"
    assert [t.name for _, t in snap.outbound_calls(eps[0].id)] == ["GET https://example.com/x"]
    assert snap.coverage_by_service("r") == {
        "svc": {
            "endpoints": 1,
            "with_handler": 1,
            "outbound_resolved": 0,
            "outbound_external": 1,
        }
    }


def test_django_include_prefixes(tmp_path):
    repo = _mini_repo(
        tmp_path,
        {
            "svc/root_urls.py": (
                "from django.urls import include, path\n"
                "urlpatterns = [path('api/', include('svc.app_urls'))]\n"
            ),
            "svc/app_urls.py": (
                "from django.urls import path\nfrom views import listing\n"
                "urlpatterns = [path('items/', listing)]\n"
            ),
            "svc/views.py": "def listing(request):\n    return None\n",
        },
        extra_yaml="    framework: django\n",
    )
    snap, _ = index_repo(str(repo), use_cache=False)
    eps = snap.by_kind(NodeKind.API_ENDPOINT)
    assert [(e.props["method"], e.props["path"]) for e in eps] == [("ANY", "/api/items")]
    handler = snap.handler_of(eps[0].id)
    assert handler is not None and handler.name == "listing"


def test_local_callable_pass_through_is_plain_calls(tmp_path):
    repo = _mini_repo(
        tmp_path,
        {
            "svc/app.py": "from retry_utils import call_with_retry\n\n"
            "def helper():\n    return 1\n\n"
            "def run():\n    return call_with_retry(helper)\n",
            "svc/retry_utils.py": "def call_with_retry(fn):\n    return fn()\n",
        },
    )
    snap, _ = index_repo(str(repo), use_cache=False)
    calls = {
        (snap.nodes[e.from_id].name, snap.nodes[e.to_id].name)
        for e in snap.edges
        if e.kind.value == "CALLS"
    }
    assert ("run", "helper") in calls
    assert _calls_api_targets(snap) == set()


def test_function_to_apis(monorepo_snap):
    price = monorepo_snap.find_symbols("price_cart")[0]
    apis = monorepo_snap.endpoint_of_symbol(price.id)
    assert [a.props["path"] for a in apis] == ["/checkout"]
    util = monorepo_snap.find_symbols("normalize_currency")[0]
    apis = monorepo_snap.endpoint_of_symbol(util.id)
    assert {a.props["path"] for a in apis} == {"/v1/charges"}


def test_java_overloads_share_a_span_covering_call_evidence(tmp_path):
    (tmp_path / "axon.yaml").write_text("version: 1\nrepo: r\nservices: []\n")
    (tmp_path / "Example.java").write_text("""class Example {
    void helper() {}





    void first(String value) {
        helper();
    }

    void first(String value, boolean flag) {
        helper();
    }
}
""")
    snap, _ = index_repo(tmp_path, use_cache=False, workers=1)
    first = next(n for n in snap.by_kind(NodeKind.SYMBOL) if n.name == "first")
    assert (first.line_start, first.line_end) == (8, 14)
    assert first.props["overloads"] == "2"
    calls = [
        e.evidence.line for e in snap.edges if e.from_id == first.id and e.kind == EdgeKind.CALLS
    ]
    assert calls == [9, 13]
    assert all(first.line_start <= line <= first.line_end for line in calls)


def test_owner_roots_are_recorded_without_changing_owner_of(tmp_path):
    from axon.v1.servicemap import load_service_map, owner_match, owner_of

    (tmp_path / "axon.yaml").write_text(
        "version: 1\nrepo: sample\nservices:\n"
        "  - id: alpha\n    roots: [apps/alpha]\n    language: python\n"
        "    clients:\n      - id: sdk\n        paths: [apps/alpha/sdk]\n"
        "shared: [libraries, libraries/nested]\n"
    )
    expected = {
        "apps/alpha/main.py": ("service", "alpha", "apps/alpha"),
        "apps/alpha/sdk/client.py": ("client", "alpha", "apps/alpha/sdk"),
        "libraries/nested/helper.py": ("shared", "", "libraries/nested"),
        "misc/helper.py": ("unowned", "", ""),
    }
    for file in expected:
        path = tmp_path / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def helper():\n    return 1\n")
    sm = load_service_map(tmp_path)
    for file, match in expected.items():
        assert owner_match(sm, file) == match
        assert owner_of(sm, file) == match[:2]
    snap, _ = index_repo(tmp_path, use_cache=False, workers=1)
    assert snap.nodes["repo::sample"].props["source_path"] == str(tmp_path.resolve())
    for symbol in snap.by_kind(NodeKind.SYMBOL):
        assert symbol.props["owner_root"] == expected[symbol.file][2]
        assert symbol.props["owner_kind"] == expected[symbol.file][0]
