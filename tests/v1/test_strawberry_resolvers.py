"""A matching field name alone is insufficient evidence of a Strawberry handler."""

from textwrap import dedent

import pytest

from axon.v1.graphql_inputs import graphql_dependency_paths
from axon.v1.indexer import index_repo
from axon.v1.models import Confidence, EdgeKind, graphql_endpoint_node_id

_ROOTS = """\
import strawberry as graph
from fastapi import FastAPI
from strawberry.fastapi import GraphQLRouter
from .mixins import Listing as Base

@graph.type
class Query(Base):
    @graph.field
    async def get_stock(self): pass

@graph.type
class Mutation:
    @graph.mutation(name="save")
    def store_item(self): pass
"""
_MIXIN = """\
from strawberry import type as root, field as expose
@root
class Listing:
    @expose(name="product")
    def get_product(self): pass
"""
_MOUNT = """\
schema = graph.Schema(query=Query, mutation=Mutation)
app = FastAPI()
router = GraphQLRouter(schema)
app.include_router(router, prefix="/graph")
"""


def _index(root, source, mixin=_MIXIN, extra=None):
    (root / "axon.yaml").write_text(
        "version: 1\nrepo: sandbox\nservices:\n"
        "  - id: shop\n    roots: [shop]\n    specs: [shop/schema.gql]\n"
        "  - id: other\n    roots: [other]\n"
    )
    files = {
        "shop/schema.gql": (
            "type Query { product: ID getStock: Int unknown: Boolean }\n"
            "type Mutation { save: Boolean }\n"
        ),
        "shop/mixins.py": mixin,
        "shop/main.py": source,
        **(extra or {}),
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text)
    return index_repo(root, workers=1, use_cache=False)[0]


def _endpoint(coord):
    return graphql_endpoint_node_id("sandbox", "shop", coord)


def _bindings(snapshot):
    return {
        e.to_id: snapshot.nodes[e.from_id].name
        for e in snapshot.edges
        if e.kind == EdgeKind.HANDLES
    }


def test_inherited_and_renamed_resolvers_keep_source_evidence(tmp_path):
    snapshot = _index(tmp_path, _ROOTS + _MOUNT)
    assert _bindings(snapshot) == {
        _endpoint("Query.product"): "get_product",
        _endpoint("Query.getStock"): "get_stock",
        _endpoint("Mutation.save"): "store_item",
    }
    endpoint = _endpoint("Query.product")
    (edge,) = [e for e in snapshot.edges if e.kind == EdgeKind.HANDLES and e.to_id == endpoint]
    assert edge.confidence == Confidence.INFERRED
    assert edge.evidence.rule == "graphql:strawberry-resolver"
    assert (edge.evidence.file, edge.evidence.line) == ("shop/mixins.py", 5)
    assert edge.props["registration_file"] == "shop/main.py"
    assert {"shop/main.py", "shop/mixins.py", "shop/schema.gql"} <= graphql_dependency_paths(edge)
    assert snapshot.nodes[endpoint].props["source"] == "both"
    assert not snapshot.handlers_of(_endpoint("Query.unknown"))


def test_single_factory_schema_and_generic_router_subclass(tmp_path):
    source = _ROOTS + dedent("""
        from .server import Custom, RoutedSchema
        def build():
            return RoutedSchema(query=Query, mutation=Mutation)
        def create(*, schema):
            app = FastAPI()
            router = Custom(schema)
            app.include_router(router, prefix="/graph")
            return app
        app = create(schema=build())
    """)
    server = dedent("""
        from strawberry.fastapi import GraphQLRouter
        from strawberry import Schema
        class Custom(GraphQLRouter[Context, object]): pass
        class RoutedSchema(Schema):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
    """)
    snapshot = _index(tmp_path, source, extra={"shop/server.py": server})
    assert len(_bindings(snapshot)) == 3
    assert all(
        "shop/server.py" in graphql_dependency_paths(e)
        for e in snapshot.edges
        if e.kind == EdgeKind.HANDLES
    )


@pytest.mark.parametrize(
    "mount",
    [
        _MOUNT.split("app.include_router")[0],
        _MOUNT + "app.include_router(router, prefix='/other')\n",
        _MOUNT.replace("graph.Schema", "OtherSchema"),
        _MOUNT.replace("schema = ", "schema = make_schema()\nschema = "),
        _MOUNT.replace("GraphQLRouter(schema)", "GraphQLRouter(another)"),
        _MOUNT.replace("mutation=Mutation", "**options"),
        _MOUNT.replace(
            "schema = graph.Schema(query=Query, mutation=Mutation)",
            """
def build(Query):
    return graph.Schema(query=Query)
schema = build(Other)
""",
        ),
        dedent("""
            class Custom(graph.Schema):
                def __init__(self, **options):
                    options['query'] = Other
                    super().__init__(**options)
        """)
        + _MOUNT.replace("graph.Schema", "Custom"),
    ],
)
def test_no_binding_without_a_single_proven_schema(tmp_path, mount):
    snapshot = _index(tmp_path, _ROOTS + mount)
    assert _endpoint("Query.product") in snapshot.nodes
    assert not _bindings(snapshot)


def test_ambiguous_or_dynamic_graphql_names_are_skipped(tmp_path):
    source = _ROOTS.replace("@graph.field", "@graph.field(name='product')").replace(
        '@graph.mutation(name="save")', "@graph.mutation(name=choose_name())"
    )
    assert not _bindings(_index(tmp_path, source + _MOUNT))


def test_custom_naming_keeps_only_explicit_fields(tmp_path):
    mount = _MOUNT.replace("query=Query", "query=Query, config=Config(auto_camel_case=False)")
    assert _bindings(_index(tmp_path, _ROOTS + mount)) == {
        _endpoint("Query.product"): "get_product",
        _endpoint("Mutation.save"): "store_item",
    }


def test_cross_service_base_is_not_assumed_to_be_a_resolver(tmp_path):
    source = _ROOTS.replace("from .mixins", "from other.mixins")
    snapshot = _index(tmp_path, source + _MOUNT, extra={"other/mixins.py": _MIXIN})
    assert _bindings(snapshot) == {_endpoint("Mutation.save"): "store_item"}


def test_positional_roots_and_implicit_names_require_real_framework_imports(tmp_path):
    source = _ROOTS + _MOUNT.replace("query=Query, mutation=Mutation", "Query, Mutation")
    assert len(_bindings(_index(tmp_path, source))) == 3
    source = source.replace("import strawberry as graph", "strawberry = custom()").replace(
        "graph.", "strawberry."
    )
    assert not _bindings(_index(tmp_path, source))


def test_multiple_app_factory_calls_cannot_select_one_schema(tmp_path):
    source = _ROOTS + dedent("""
        def create(schema):
            app = FastAPI()
            router = GraphQLRouter(schema)
            app.include_router(router, prefix="/graph")
            return app
        app = create(graph.Schema(query=Query))
        another = create(other_schema)
    """)
    assert not _bindings(_index(tmp_path, source))
