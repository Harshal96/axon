"""Registration loops must produce the same mounted paths on cold and cached indexes."""

from textwrap import dedent

import pytest

from axon.v1.indexer import IndexTimings, index_repo
from axon.v1.models import NodeKind

_CHILD = """\
from fastapi import APIRouter
router = APIRouter(prefix="/items")
@router.get("/{sku}")
def show(sku): pass
"""


def _write(root, files):
    (root / "axon.yaml").write_text(
        "version: 1\nrepo: sandbox\nservices:\n"
        "  - id: shop\n    roots: [shop]\n"
        "  - id: archive\n    roots: [archive]\n"
    )
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(dedent(text))


def _routes(snapshot):
    return {
        (node.props["method"], node.props["path"]): [h.file for h in snapshot.handlers_of(node.id)]
        for node in snapshot.by_kind(NodeKind.API_ENDPOINT)
        if node.service_id == "shop"
    }


def test_factory_mounts_modules_and_preserves_child_handler_paths(tmp_path):
    _write(
        tmp_path,
        {
            "shop/items.py": _CHILD,
            "shop/orders.py": _CHILD.replace("items", "orders"),
            "shop/main.py": """
                from fastapi import FastAPI as App
                from . import items as stock, orders
                def create():
                    app = App()
                    for feature in (stock, orders):
                        app.include_router(feature.router, prefix="/store")
                    return app
            """,
        },
    )
    snapshot, _ = index_repo(tmp_path, workers=1, use_cache=False)
    assert _routes(snapshot) == {
        ("GET", "/store/items/{sku}"): ["shop/items.py"],
        ("GET", "/store/orders/{sku}"): ["shop/orders.py"],
    }


def test_imported_router_list_and_literal_paths_reassemble_after_cache_hit(tmp_path, monkeypatch):
    monkeypatch.setenv("AXON_FACTS_CACHE_DIR", str(tmp_path / "cache"))
    _write(
        tmp_path,
        {
            "shop/items.py": _CHILD,
            "shop/orders.py": """
                from fastapi import APIRouter
                from .paths import PART as order_path
                router = APIRouter(prefix='/sales')
                @router.post('/orders' + order_path + '/ship')
                async def ship(): pass
            """,
            "shop/paths.py": "PART = '/{number}'\n",
            "shop/registry.py": """
                from . import items
                from .orders import router as sales
                ROUTERS: list = [items.router, sales]
                API_PREFIX = "/v3"
            """,
            "shop/main.py": """
                from fastapi import FastAPI
                from .registry import ROUTERS, API_PREFIX
                app = FastAPI()
                for child in ROUTERS:
                    app.include_router(router=child, prefix=API_PREFIX)
            """,
        },
    )
    cold, _ = index_repo(tmp_path, workers=1, use_cache=True)
    assert _routes(cold) == {
        ("GET", "/v3/items/{sku}"): ["shop/items.py"],
        ("POST", "/v3/sales/orders/{number}/ship"): ["shop/orders.py"],
    }
    timing = IndexTimings()
    warm, _ = index_repo(tmp_path, workers=1, use_cache=True, timings=timing)
    assert timing.files_cached and not timing.files_parsed
    assert _routes(warm) == _routes(cold)
    (tmp_path / "shop/paths.py").write_text("PART = '/{key}'\n")
    changed, _ = index_repo(tmp_path, workers=1, use_cache=True)
    assert _routes(changed) == {
        ("GET", "/v3/items/{sku}"): ["shop/items.py"],
        ("POST", "/v3/sales/orders/{key}/ship"): ["shop/orders.py"],
    }


def test_unknown_loop_prefix_cannot_expose_child_at_root(tmp_path):
    _write(
        tmp_path,
        {
            "shop/items.py": _CHILD,
            "shop/main.py": """
                from fastapi import FastAPI
                from .items import router
                app = FastAPI()
                for child in [router]:
                    app.include_router(child, prefix=runtime_prefix())
            """,
        },
    )
    snapshot, _ = index_repo(tmp_path, workers=1, use_cache=False)
    assert _routes(snapshot) == {}


@pytest.mark.parametrize(
    ("source", "sequence"),
    [
        ("from archive.items import router", "[router]"),
        ("from .items import router", "[router, unknown]"),
        ("from .items import router", "make_routers(router)"),
        ("from extras import router", "[router]"),
    ],
)
def test_no_partial_mounts_or_guessed_imports(tmp_path, source, sequence):
    _write(
        tmp_path,
        {
            "shop/items.py": _CHILD,
            "archive/items.py": _CHILD,
            "shop/a/extras.py": _CHILD.replace("items", "left"),
            "shop/b/extras.py": _CHILD.replace("items", "right"),
            "shop/main.py": f"""
                from fastapi import FastAPI
                {source}
                app = FastAPI()
                for child in {sequence}:
                    app.include_router(child, prefix='/guessed')
            """,
        },
    )
    snapshot, _ = index_repo(tmp_path, workers=1, use_cache=False)
    assert all(
        "/guessed" not in node.props["path"] for node in snapshot.by_kind(NodeKind.API_ENDPOINT)
    )


def test_imported_module_alias_with_keyword_route_path(tmp_path):
    _write(
        tmp_path,
        {
            "shop/paths.py": "ITEM = '/{sku}'\n",
            "shop/items.py": """
                from fastapi import APIRouter
                from . import paths as urls
                router = APIRouter(prefix="/items")
                @router.get(path=urls.ITEM)
                @router.post(path='/create')
                def item(): pass
            """,
        },
    )
    snapshot, _ = index_repo(tmp_path, workers=1, use_cache=False)
    assert _routes(snapshot) == {
        ("GET", "/items/{sku}"): ["shop/items.py"],
        ("POST", "/items/create"): ["shop/items.py"],
    }


def test_factory_argument_shadows_imported_routers(tmp_path):
    _write(
        tmp_path,
        {
            "shop/items.py": _CHILD,
            "shop/registry.py": "from .items import router\nROUTERS = (router,)\n",
            "shop/main.py": """
                from fastapi import FastAPI
                from .registry import ROUTERS
                def create(ROUTERS):
                    app = FastAPI()
                    for child in ROUTERS:
                        app.include_router(child, prefix="/shadow")
                    return app
            """,
        },
    )
    snapshot, _ = index_repo(tmp_path, workers=1, use_cache=False)
    assert ("GET", "/shadow/items/{sku}") not in _routes(snapshot)


def test_stale_registration_bytes_cannot_supply_new_paths(tmp_path):
    from axon.v1.fastapi_mounts import resolve_fastapi_mounts

    _write(
        tmp_path,
        {
            "shop/paths.py": "ITEM = '/{sku}'\n",
            "shop/items.py": """
                from fastapi import APIRouter
                from .paths import ITEM
                router = APIRouter()
                @router.get('/items' + ITEM)
                def item(): pass
            """,
        },
    )
    captured = {}
    snapshot, sm = index_repo(tmp_path, workers=1, use_cache=False, capture=captured)
    raw = captured["raw"]
    original = raw["shop/items.py"].routes[0].path
    (tmp_path / "shop/paths.py").write_text("ITEM = '/not-indexed'\n")
    resolve_fastapi_mounts(
        tmp_path, snapshot, sm.repo, list(raw.values()), {p: ("service", "shop") for p in raw}
    )
    assert raw["shop/items.py"].routes[0].path == original
    assert _routes(snapshot) == {("GET", "/items/{sku}"): ["shop/items.py"]}
