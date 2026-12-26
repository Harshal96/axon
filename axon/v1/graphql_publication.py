"""Source generation inputs for replaying GraphQL against a shared catalog."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from graphql import build_schema, print_schema

from axon.v1.graphql_inputs import InvocationInput
from axon.v1.models import NodeKind, is_graphql

if TYPE_CHECKING:
    from axon.v1.graph import GraphSnapshot
    from axon.v1.graphql_routing import ProviderIndex
    from axon.v1.graphql_schema import ProviderSchema
    from axon.v1.link_inputs import RepoLinkInputs


@dataclass
class _ProviderInput:
    # Only a complete, validated schema is used for operation validation. A
    # partial provider can still expose unambiguous fields via roots/endpoints.
    sdl: str
    roots: dict[str, str]
    endpoints: dict[str, str]
    mounts: list[str]
    dependencies: list[str]
    origins: list[str]
    evidence: list[str]


@dataclass
class GraphQLLinkInputs:
    providers: dict[str, _ProviderInput]
    calls: list[InvocationInput]

    @classmethod
    def capture(
        cls, providers: dict[str, ProviderSchema], calls: list[InvocationInput]
    ) -> GraphQLLinkInputs:
        """Retain located document text, without the parser's redundant AST cache."""
        return cls(
            providers={
                service: _ProviderInput(
                    sdl=print_schema(p.schema) if p.schema is not None else "",
                    roots=dict(p.roots),
                    endpoints=dict(p.endpoints),
                    mounts=sorted(p.mounts),
                    dependencies=sorted(p.dependencies),
                    origins=sorted(p.origins),
                    evidence=list(p.evidence),
                )
                for service, p in providers.items()
            },
            calls=[
                deepcopy(
                    replace(call, documents=[replace(d, definitions=None) for d in call.documents])
                )
                for call in calls
            ],
        )


def provider_catalog(structure: GraphSnapshot, inputs: dict[str, RepoLinkInputs]) -> ProviderIndex:
    """Rebuild validation schemas once per publication, without reading source files."""
    from axon.v1.graphql_schema import ProviderSchema

    providers: ProviderIndex = {}
    if not any(i.graphql_inputs and i.graphql_inputs.calls for i in inputs.values()):
        return providers
    for repo, retained in inputs.items():
        if not retained.graphql_inputs:
            continue
        for service, facts in retained.graphql_inputs.providers.items():
            # A partial import or delta may omit a field. Never publish a call
            # to a missing node or one outside the provider's ownership scope.
            endpoints = {
                coordinate: endpoint
                for coordinate, endpoint in facts.endpoints.items()
                if (node := structure.nodes.get(endpoint)) is not None
                and node.kind == NodeKind.API_ENDPOINT
                and is_graphql(node)
                and (node.repo_id, node.service_id) == (repo, service)
                and node.props.get("coordinate") == coordinate
            }
            providers[repo, service] = ProviderSchema(
                service_id=service,
                schema=build_schema(facts.sdl) if facts.sdl else None,
                roots=dict(facts.roots),
                endpoints=endpoints,
                mounts=set(facts.mounts),
                dependencies=set(facts.dependencies),
                origins=set(facts.origins),
                evidence=list(facts.evidence),
            )
    return providers
