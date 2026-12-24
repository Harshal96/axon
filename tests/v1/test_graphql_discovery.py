from pathlib import Path

import pytest

from axon.v1.doctor import doctor
from axon.v1.graphql_discovery import discover_graphql, discover_graphql_specs, is_graphql_config
from axon.v1.graphql_inputs import DocumentSource, InvocationInput
from axon.v1.graphql_schema import ProviderSchema
from axon.v1.indexer import PARSERS
from axon.v1.servicemap import ServiceDecl, ServiceMap


def _write(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text)


def _map():
    return ServiceMap(
        repo="sandbox",
        services=[
            ServiceDecl(id="store", roots=["services/market_api"]),
            ServiceDecl(id="staff", roots=["services/staff"]),
            ServiceDecl(id="shop", roots=["shop"]),
        ],
    )


def _request(path="shop/load.ts", var="env:SHOP_URL", uri="/reading", via="useQuery"):
    return InvocationInput(
        "view",
        path,
        12,
        3,
        "query",
        uri,
        [DocumentSource("shop/doc/cart.ts", "query Cart { cart }")],
        uri_ref=var,
        via=via,
    )


def test_doctor_builds_each_schema_from_sdl_files_and_rejects_invalid_types(tmp_path):
    sm = ServiceMap(
        repo="sandbox",
        services=[
            ServiceDecl(id="store", specs=["root.graphql", "part.gql"]),
            ServiceDecl(id="staff", specs=["root.graphql"]),
        ],
    )
    _write(
        tmp_path,
        {"root.graphql": "type Query { cart: ID }", "part.gql": "extend type Query { stock: Int }"},
    )
    assert doctor(tmp_path, service_map=sm)["ok"]
    (tmp_path / "part.gql").write_text("extend type Query { stock: MissingType }")
    failures = doctor(tmp_path, service_map=sm)["issues"]
    assert any(i["code"] == "invalid-spec" and "MissingType" in i["message"] for i in failures)


@pytest.mark.parametrize("sdl", ["query Get { cart }", "type Query {", "type Thing { id: ID }"])
def test_doctor_rejects_a_non_schema(tmp_path, sdl):
    _write(tmp_path, {"cart.gql": sdl})
    sm = ServiceMap(services=[ServiceDecl(id="market", specs=["cart.gql"])])
    assert any(i["code"] == "invalid-spec" for i in doctor(tmp_path, service_map=sm)["issues"])


def test_strawberry_generic_subclass_mount_and_single_owned_schema(tmp_path):
    sm = _map()
    texts = {
        "services/market_api/routers.py": (
            "from strawberry.fastapi import GraphQLRouter as Base\n"
            "class Custom(Base[Context, object]): pass\n"
        ),
        "services/market_api/main.py": (
            "from fastapi import FastAPI as App\n"
            "from .routers import Custom\n"
            "def factory(schema):\n"
            "    app = App()\n"
            "    router = Custom(schema)\n"
            "    app.include_router(router, prefix='/reading')\n"
            "    return app\n"
        ),
        "services/market_api/schema.gql": "type Query { cart: ID }",
        "services/market_api/operations.gql": "query Items { cart }",
        "services/market_api/clients/schema.gql": "type Query { doNotPublish: ID }",
        "shop/schema.graphql": "type Query { cart: ID }",
        "services/staff/main.py": (
            "from unrelated import Custom\n"
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            "app.include_router(Custom(schema), prefix='/reading')\n"
        ),
        "services/staff/schema.gql": "type Query { staff: ID }",
    }
    _write(tmp_path, texts)
    files = [PARSERS[Path(path).suffix](path, text) for path, text in texts.items()]
    proposed = discover_graphql_specs(tmp_path, sm, files)
    assert not sm.services[0].specs
    assert [s.specs for s in proposed.services] == [["services/market_api/schema.gql"], [], []]
    provider = ProviderSchema("store")
    discover_graphql(tmp_path, proposed, files, {"store": provider}, [])
    assert provider.mounts == {"/reading"}
    assert "services/market_api/main.py:6" in provider.evidence
    assert "services/market_api/routers.py:2" in provider.evidence
    assert provider.dependencies == {
        "services/market_api/main.py",
        "services/market_api/routers.py",
    }


def test_strawberry_dynamic_prefix_or_ambiguous_sdl_is_not_discovered(tmp_path):
    api = (
        "from fastapi import FastAPI\nfrom strawberry.fastapi import GraphQLRouter\n"
        "app = FastAPI()\napp.include_router(GraphQLRouter(schema), prefix=PREFIX)\n"
    )
    sdl = PARSERS[".gql"]("services/staff/first.gql", "type Query { ok: ID }")
    files = [PARSERS[".py"]("services/staff/entry.py", api), sdl]
    assert not discover_graphql_specs(tmp_path, _map(), files).services[1].specs
    files[0] = PARSERS[".py"]("services/staff/entry.py", api.replace("PREFIX", "'/doc'"))
    assert discover_graphql_specs(tmp_path, _map(), files).services[1].specs == [sdl.path]
    files.append(PARSERS[".gql"]("services/staff/other.gql", "type Query { more: ID }"))
    assert not discover_graphql_specs(tmp_path, _map(), files).services[1].specs


def test_compose_requires_declared_service_and_unambiguous_static_host_port(tmp_path):
    _write(
        tmp_path,
        {
            "docker-compose.yml": """services:
  market-api:
    ports: ["127.0.0.1:9032:8080"]
  unknown:
    build: {context: ., dockerfile: services/staff/Dockerfile}
    ports:
      - {published: "9042", target: 9000}
      - "5000:5000/udp"
      - "8000"
      - "$PORT:8000"
  store:
    build: ./services/staff
    ports: ["8080:8080"]
  unrelated:
    ports: ["7000:7000"]
"""
        },
    )
    providers = {name: ProviderSchema(name) for name in ("staff", "store")}
    discover_graphql(tmp_path, _map(), [], providers, [])
    assert providers["store"].origins == {"http://localhost:9032", "http://127.0.0.1:9032"}
    assert providers["staff"].origins == {"http://localhost:9042", "http://127.0.0.1:9042"}
    assert providers["store"].evidence == ["docker-compose.yml:3"]
    assert providers["staff"].evidence == ["docker-compose.yml:7"]


def test_malformed_compose_metadata_cannot_abort_discovery_or_supply_origins(tmp_path):
    _write(
        tmp_path,
        {
            "compose.yml": """services:
  store:
    ports:
      - {host_ip: [127.0.0.1], published: 8000, target: 8000}
      - {host_ip: {}, published: 8001, target: 8000}
      - {published: [8002], target: 8000}
      - {published: 8003, target: {port: 8000}}
      - ["8004:8000"]
      - "8005:8000"
""",
            "compose.broken.yaml": "services: { store: [",
            "docker-compose.yml": "services: [store]",
            "codegen.yml": "schema: {url: []}",
        },
    )
    provider = ProviderSchema("store")
    call = _request()
    discover_graphql(tmp_path, _map(), [], {"store": provider}, [call])
    assert provider.origins == {"http://localhost:8005", "http://127.0.0.1:8005"}
    assert not call.origins


def test_codegen_and_example_config_corroborate_scoped_origin_only(tmp_path, monkeypatch):
    monkeypatch.setenv("SHOP_URL", "http://live.test")
    _write(
        tmp_path,
        {
            ".env": "SHOP_URL=http://live.test",
            ".env.example": "# SHOP_URL=http://comment.test\nSHOP_URL=http://localhost:9032",
            "codegen.ts": (
                'const endpoint = process.env.SCHEMA ?? "http://localhost:9032/reading"\n'
                'module.exports = { schema: [endpoint], documents: ["./shop/doc/*.ts"] }\n'
            ),
        },
    )
    call = _request()
    secrets = _request(var="secrets:SHOP_URL", via="axios.post")
    unowned = _request(path="outside/page.ts")
    discover_graphql(tmp_path, _map(), [], {}, [call, secrets, unowned])
    assert call.origins == ["http://localhost:9032"]
    assert call.dependencies == [".env.example", "codegen.ts"]
    assert call.evidence == [".env.example:2", "codegen.ts:1"]
    assert not secrets.origins and not unowned.origins
    assert not is_graphql_config(".env") and not is_graphql_config(".env.development")


def test_codegen_never_overwrites_conflicts_unknowns_or_other_clients(tmp_path):
    _write(
        tmp_path,
        {
            "codegen.yaml": "schema: http://books.test/reading\ndocuments: shop/doc/**/*.ts",
            "shop/.env.sample": "SHOP_URL=https://other.test",
        },
    )
    call = _request()
    discover_graphql(tmp_path, _map(), [], {}, [call])
    assert call.origins == ["http://books.test", "https://other.test"]
    other = _request(var="env:OTHER_URL")
    dynamic = _request(uri="", var="")
    absolute = _request(uri="https://absolute.test/reading", var="")
    skipped = [other, dynamic, absolute]
    discover_graphql(tmp_path, _map(), [], {}, skipped)
    assert not any(c.origins for c in skipped)


def test_example_config_never_follows_symlinks_or_retains_credentials(tmp_path):
    _write(
        tmp_path,
        {
            ".env": "SHOP_URL=http://must-not-read.test",
            "shop/.env.sample": "SHOP_URL=https://name:password@shop.test",
            "shop/codegen.ts": 'export default {schema:"http://unsafe.test/reading?token=abc"}',
        },
    )
    (tmp_path / ".env.example").symlink_to(tmp_path / ".env")
    call = _request()
    discover_graphql(tmp_path, _map(), [], {}, [call])
    assert not call.origins and not call.evidence


def test_env_endpoint_needs_a_bound_client_and_a_single_path(tmp_path):
    _write(
        tmp_path,
        {
            ".env.example": "SHOP_ENDPOINT=https://shop.test/api/reading",
            "shop/codegen.ts": 'export default {schema: "https://shop.test/api/reading"}',
        },
    )
    full = _request(uri="", var="env:SHOP_ENDPOINT")
    unknown = _request(uri="", var="")
    discover_graphql(tmp_path, _map(), [], {}, [full, unknown])
    assert full.uri == "/api/reading" and full.origins == ["https://shop.test"]
    assert unknown.uri == "" and not unknown.origins
    _write(tmp_path, {"shop/.env.sample": "SHOP_ENDPOINT=https://shop.test/other"})
    conflict = _request(uri="", var="env:SHOP_ENDPOINT")
    discover_graphql(tmp_path, _map(), [], {}, [conflict])
    assert not conflict.uri and not conflict.origins
    conflict = _request(uri="/reading", var="env:SHOP_ENDPOINT")
    discover_graphql(tmp_path, _map(), [], {}, [conflict])
    assert not conflict.uri and not conflict.origins


def test_test_config_does_not_influence_production_routes(tmp_path):
    _write(
        tmp_path,
        {
            "tests/compose.yml": "services: {store: {ports: ['7777:8000']}}",
            "shop/tests/codegen.yml": "schema: http://localhost:7777/reading",
        },
    )
    sm = _map()
    provider = ProviderSchema("store")
    call = _request(var="")
    discover_graphql(tmp_path, sm, [], {"store": provider}, [call])
    assert not provider.origins and not call.origins
    sm.index.exclude_tests = False
    discover_graphql(tmp_path, sm, [], {"store": provider}, [call])
    assert "http://localhost:7777" in provider.origins and call.origins == ["http://localhost:7777"]


def test_codegen_sources_respect_documents_and_ignore_rules(tmp_path):
    _write(
        tmp_path,
        {
            "codegen.ts": (
                'const c = { schema: "https://shop.test/reading", documents: ["shop/*.ts"] }\n'
                "export default c"
            ),
            "shop/codegen.json": '{"schema":"http://wrong.test/reading"}',
        },
    )
    sm = _map()
    sm.ignore.append("shop/codegen.json")
    nested = _request(var="")
    matched = _request(var="")
    matched.documents[0].path = "shop/cart.ts"
    discover_graphql(tmp_path, sm, [], {}, [matched, nested])
    assert not nested.origins
    assert matched.origins == ["https://shop.test"]
