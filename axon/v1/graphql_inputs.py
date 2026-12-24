"""Source-backed inputs shared by GraphQL frontends and graph assembly."""

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from axon.v1.models import GraphEdge


def graphql_dependency_paths(
    edge: GraphEdge, *, client_only: bool = False, provider_only: bool = False
) -> set[str]:
    """Repository-relative source inputs recorded when this edge was assembled."""
    if provider_only:
        encoded = edge.props.get("graphql_provider_dependencies")
    else:
        encoded = (
            edge.props.get("graphql_client_dependencies") if client_only else None
        ) or edge.props.get("graphql_dependencies")
    if not encoded:
        return set()
    try:
        paths = json.loads(encoded)
    except ValueError:
        return set()
    return {p for p in paths if isinstance(p, str) and p} if isinstance(paths, list) else set()


@dataclass
class DocumentSource:
    path: str
    text: str
    line: int = 1
    column: int = 1
    definitions: list[dict[str, Any]] | None = None


@dataclass
class ResolverBinding:
    coordinate: str
    symbol_id: str
    file: str
    line: int


@dataclass
class ServerInput:
    service_id: str
    file: str
    line: int
    documents: list[DocumentSource]
    resolvers: list[ResolverBinding]
    mounts: list[str]
    dependencies: list[str]
    schema_complete: bool = True


@dataclass
class InvocationInput:
    caller_id: str
    file: str
    line: int
    column: int
    kind: str
    uri: str
    documents: list[DocumentSource]
    dependencies: list[str] = field(default_factory=list)
    operation_name: str = ""
    cache_only: bool = False
    via: str = "apollo-client"
    conditional: bool = False
    # Keep symbolic configuration references separate from concrete URLs.
    # Indexing never reads runtime environment variables or credentials.
    uri_ref: str = ""
    origins: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Only origin and path participate in GraphQL routing. Query strings
        # and credentials must not enter link inputs, external IDs or diagnostics.
        try:
            url = urlsplit(self.uri)
            if url.username is not None or (url.netloc and not url.hostname) or url.port == 0:
                self.uri = ""
            else:
                self.uri = self.uri.partition("?")[0].partition("#")[0]
        except ValueError:
            self.uri = ""
