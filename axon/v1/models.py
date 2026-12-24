"""Graph v1 data model: API-first, build-system agnostic.

Node identity always includes the repo id so the same graph can hold one
monorepo or many small repos side by side.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal
from urllib.parse import quote

from pydantic import BaseModel, Field

GRAPH_SCHEMA_VERSION = 2


class GraphSchemaError(ValueError):
    """A persisted graph artifact is newer than this binary or unreadable."""


def check_graph_schema(version: object, source: str) -> int:
    """Return the schema version, raising an actionable error when too new."""
    value: int
    if isinstance(version, bool):
        raise GraphSchemaError(
            f"{source} has an unreadable graph schema version {version!r}; "
            "re-index with this Axon version to rebuild it."
        )
    if isinstance(version, int):
        value = version
    elif isinstance(version, str):
        try:
            value = int(version)
        except ValueError as exc:
            raise GraphSchemaError(
                f"{source} has an unreadable graph schema version {version!r}; "
                "re-index with this Axon version to rebuild it."
            ) from exc
    else:
        raise GraphSchemaError(
            f"{source} has an unreadable graph schema version {version!r}; "
            "re-index with this Axon version to rebuild it."
        )
    if value > GRAPH_SCHEMA_VERSION:
        raise GraphSchemaError(
            f"{source} uses graph schema {value}, but this Axon supports up to "
            f"{GRAPH_SCHEMA_VERSION}. Upgrade Axon, or re-index with this version "
            "to rebuild the graph at the supported schema."
        )
    if value < 1:
        raise GraphSchemaError(
            f"{source} uses graph schema {value}, which is not supported; "
            "re-index with this Axon version to rebuild it."
        )
    return value


class NodeKind(StrEnum):
    REPO = "Repo"
    SERVICE = "Service"
    SOURCE_FILE = "SourceFile"
    SYMBOL = "Symbol"
    API_ENDPOINT = "ApiEndpoint"
    API_SPEC = "ApiSpec"
    API_CLIENT = "ApiClient"
    EXTERNAL_API = "ExternalApi"


class EdgeKind(StrEnum):
    CONTAINS = "CONTAINS"  # Repo->Service, Service->SourceFile
    DEFINES = "DEFINES"  # SourceFile->Symbol, ApiSpec->ApiEndpoint
    EXPOSES = "EXPOSES"  # Service->ApiEndpoint
    HANDLES = "HANDLES"  # Symbol->ApiEndpoint
    CALLS = "CALLS"  # Symbol->Symbol
    CALLS_API = "CALLS_API"  # Symbol->ApiEndpoint|ExternalApi
    GENERATED_FROM = "GENERATED_FROM"  # ApiClient->ApiSpec
    IMPORTS = "IMPORTS"  # SourceFile->SourceFile (best effort)


class Confidence(StrEnum):
    EXTRACTED = "EXTRACTED"  # directly parsed
    INFERRED = "INFERRED"  # resolved by a linking rule
    AMBIGUOUS = "AMBIGUOUS"  # multiple candidates / dynamic code
    MANUAL = "MANUAL"  # declared in axon.yaml


class Evidence(BaseModel):
    file: str = ""
    line: int = 0
    rule: str = ""  # detector / linker rule id
    detail: str = ""


class AsyncFlow(BaseModel):
    """An evidenced producer and consumer. Never a synchronous call edge."""

    source_id: str
    target_id: str
    kind: Literal["queue", "outbox", "event", "job"]
    channel: str = Field(min_length=1)
    file: str
    line: int = Field(gt=0)
    target_file: str
    target_line: int = Field(gt=0)
    rule: str = Field(min_length=1)
    plugin: str = ""


class GraphNode(BaseModel):
    id: str
    kind: NodeKind
    name: str = ""
    repo_id: str = ""
    service_id: str = ""
    file: str = ""
    line_start: int = 0
    line_end: int = 0
    props: dict[str, str] = Field(default_factory=dict)


class GraphEdge(BaseModel):
    from_id: str
    to_id: str
    kind: EdgeKind
    confidence: Confidence = Confidence.EXTRACTED
    evidence: Evidence = Field(default_factory=Evidence)
    props: dict[str, str] = Field(default_factory=dict)


def call_target_scope(
    edge: GraphEdge, target: GraphNode | None, default_repo: str = ""
) -> tuple[str, str]:
    """Actual endpoint ownership or caller-specific expected placeholder scope."""
    if target is not None and target.kind == NodeKind.API_ENDPOINT:
        return target.repo_id, target.service_id
    props = target.props if target is not None else {}
    return (
        edge.props.get("target_repo", props.get("target_repo", default_repo)),
        edge.props.get("target_service", props.get("target_service", "")),
    )


def repo_node_id(repo_id: str) -> str:
    return f"repo::{repo_id}"


def service_node_id(repo_id: str, service_id: str) -> str:
    return f"service::{repo_id}::{service_id}"


def file_node_id(repo_id: str, path: str) -> str:
    return f"file::{repo_id}::{path}"


def symbol_node_id(repo_id: str, path: str, qualified: str) -> str:
    return f"symbol::{repo_id}::{path}::{qualified}"


def endpoint_node_id(repo_id: str, service_id: str, method: str, path: str) -> str:
    return f"endpoint::{repo_id}::{service_id}::{method.upper()}:{path}"


def graphql_endpoint_node_id(
    repo_id: str, service_id: str, coordinate: str, schema_id: str = "default"
) -> str:
    return f"endpoint::{repo_id}::{service_id}::graphql::{schema_id}::{coordinate}"


def is_graphql(node: GraphNode) -> bool:
    return node.props.get("protocol") == "graphql"


def endpoint_label(node: GraphNode) -> str:
    if is_graphql(node):
        return node.props.get("coordinate") or node.name
    method, path = node.props.get("method", ""), node.props.get("path", "")
    return f"{method} {path}" if method and path else node.name


def spec_node_id(repo_id: str, path: str) -> str:
    return f"spec::{repo_id}::{path}"


def client_node_id(repo_id: str, client_id: str) -> str:
    return f"client::{repo_id}::{client_id}"


def external_node_id(method: str, template: str) -> str:
    return f"external::{method.upper()}:{template}"


def graphql_external_node_id(
    repo_id: str, caller_id: str, line: int, column: int, scope: str
) -> str:
    """An unknown document belongs to its execution site and observed target scope."""
    return (
        f"external::graphql::{quote(repo_id, safe='')}::{quote(scope, safe='')}::"
        f"{quote(caller_id, safe='')}::{line}:{column}"
    )
