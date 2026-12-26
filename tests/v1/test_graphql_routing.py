"""Cross-repository ownership requires transport evidence before validation."""

import json
from dataclasses import replace

import pytest
from graphql import build_schema

from axon.v1.graph import GraphSnapshot
from axon.v1.graphql_calls import link_graphql_calls
from axon.v1.graphql_inputs import DocumentSource, InvocationInput, graphql_dependency_paths
from axon.v1.graphql_schema import ProviderSchema
from axon.v1.models import graphql_endpoint_node_id
from axon.v1.servicemap import ClientDecl, ServiceDecl, ServiceMap

ORIGIN = "https://books.example.test"
REF = ("platform", "book-service")
TARGET = graphql_endpoint_node_id(*REF, "Query.title")


def backend():
    return ProviderSchema(
        service_id=REF[1],
        schema=build_schema("type Query { title: String }"),
        roots={"query": "Query"},
        endpoints={"Query.title": TARGET},
        mounts={"/api"},
        dependencies={"library/schema.graphql", "library/server.py"},
        origins={ORIGIN},
        evidence=["library/server.py:24"],
    )


def request(**updates):
    return replace(
        InvocationInput(
            caller_id="symbol::reader::ui/home.ts::render",
            file="ui/home.ts",
            line=2,
            column=11,
            kind="query",
            uri="/api",
            uri_ref="env:LIBRARY_URL",
            origins=[ORIGIN],
            evidence=["codegen.yml:1"],
            via="useQuery",
            documents=[DocumentSource("ui/books.ts", "query Detail { title }")],
        ),
        **updates,
    )


def route(*calls, clients=(), more=None):
    graph = GraphSnapshot()
    sm = ServiceMap(
        repo="reader", services=[ServiceDecl(id="ui", roots=["ui"], clients=list(clients))]
    )
    link_graphql_calls(
        graph, sm.repo, sm, {}, list(calls), foreign_providers={REF: backend(), **(more or {})}
    )
    return graph.edges


def test_cross_repo_evidence_is_scoped_and_uses_the_mount():
    (edge,) = route(request())
    assert edge.to_id == TARGET
    assert edge.props["routing_rule"] == "configured-origin"
    assert json.loads(edge.props["client_evidence"]) == ["codegen.yml:1"]
    assert json.loads(edge.props["provider_evidence"]) == ["library/server.py:24"]
    assert graphql_dependency_paths(edge) == {"ui/books.ts"}
    assert graphql_dependency_paths(edge, provider_only=True) == backend().dependencies
    (edge,) = route(request(uri=ORIGIN + ":443/api?x=1", origins=[]))
    assert edge.to_id == TARGET


@pytest.mark.parametrize(
    "updates",
    [
        {"uri": ""},
        {"uri": "/wrong"},
        {"uri": "https://unrelated.example.test/api"},
        {"origins": []},
        {"origins": [ORIGIN, "https://different.example.test"]},
        {"uri": "//books.example.test/api"},
        {"uri": "http://books.example.test/api"},
        {"uri": "https://books.example.test:77/api"},
    ],
)
def test_no_field_or_path_only_fallback(updates):
    (edge,) = route(request(**updates))
    assert edge.evidence.rule == "unresolved:graphql-unknown-target"


def test_explicit_caller_scope_and_missing_and_conflicting_owners():
    link = ClientDecl(
        id="books", base_urls=["env:LIBRARY_URL"], target_repo=REF[0], target_service=REF[1]
    )
    wrong = link.model_copy(update={"id": "old", "target_repo": "absent"})
    (edge,) = route(request(origins=[]), clients=[link])
    assert edge.to_id == TARGET and edge.props["routing_rule"] == "declared-client"
    for clients in ([wrong], [link, wrong]):
        (edge,) = route(request(), clients=clients)
        assert edge.evidence.rule == "unresolved:graphql-unknown-target"
    (edge,) = route(request(uri="/else"), clients=[link])
    assert edge.evidence.rule == "unresolved:graphql-unknown-target"


def test_only_an_explicit_symbolic_binding_can_resolve_conflicting_configuration():
    call = request(origins=[ORIGIN, "https://other.example.test"])
    binding = ClientDecl(id="books", base_urls=[ORIGIN], target_repo=REF[0], target_service=REF[1])
    (unknown,) = route(call, clients=[binding])
    assert unknown.props["routing_rule"] == "conflicting-origins"
    binding.base_urls = [call.uri_ref]
    (resolved,) = route(call, clients=[binding])
    assert resolved.to_id == TARGET
    (other,) = route(replace(call, uri="https://third.example.test/api"), clients=[binding])
    assert other.evidence.rule == "unresolved:graphql-unknown-target"


def test_named_secret_needs_independent_configuration_and_unique_destination():
    secondary = request(
        uri_ref="secrets:BOOK_SERVICE_ENDPOINT",
        origins=[],
        evidence=[],
        via="axios.post",
        file="task.js",
        line=8,
    )
    for calls in ((secondary,), (secondary, request(cache_only=True))):
        assert route(*calls)[0].evidence.rule == "unresolved:graphql-unknown-target"
    first, second = route(secondary, request())
    assert first.to_id == second.to_id == TARGET
    assert first.props["routing_rule"] == "corroborated-endpoint"
    assert first.evidence.rule == "graphql:axios-field"
    assert json.loads(first.props["client_evidence"]) == ["codegen.yml:1"]
    replica = replace(backend(), origins={"https://replica.example.test"})
    assert route(secondary, request(), more={("replica", REF[1]): replica})[0].evidence.rule == (
        "unresolved:graphql-unknown-target"
    )


def test_conditional_alternatives_preserve_both_operation_locations():
    a = request(conditional=True)
    b = request(
        conditional=True, documents=[DocumentSource("ui/other.ts", "query Other { title }")]
    )
    snap = GraphSnapshot(edges=route(a, b))
    # Dedupe also runs with a scoped structural graph during publication.
    from axon.v1.models import GraphNode, NodeKind

    snap.add_node(
        GraphNode(
            id=TARGET, kind=NodeKind.API_ENDPOINT, name="title", props={"protocol": "graphql"}
        )
    )
    snap.dedupe_edges()
    assert [e.props["operation_name"] for e in snap.edges] == ["Detail", "Other"]


def test_transport_and_validation_diagnostics_do_not_copy_credentials():
    (edge,) = route(request(uri="https://books.example.test/api?key=hidden#secret"))
    assert edge.to_id == TARGET
    assert "hidden" not in edge.model_dump_json()
    (edge,) = route(request(uri="https://user:hidden@books.example.test/api"))
    assert edge.evidence.rule == "unresolved:graphql-unknown-target"
    assert "hidden" not in edge.model_dump_json()
    invalid = DocumentSource("ui/secret.ts", '{ title @skip(if: "hidden") }')
    (edge,) = route(request(documents=[invalid]))
    assert "ui/secret.ts:1:" in edge.evidence.detail
    assert "hidden" not in edge.model_dump_json()
