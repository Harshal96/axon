"""GraphQL transport discovery independent of language or operation names."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

from axon.v1.endpoint_catalog import ServiceRef, _literal_url, matching_prefix
from axon.v1.graphql_inputs import InvocationInput
from axon.v1.graphql_schema import ProviderSchema
from axon.v1.servicemap import ServiceMap, owner_of

ProviderIndex = dict[ServiceRef, ProviderSchema]


@dataclass(frozen=True)
class Route:
    scopes: tuple[ServiceRef, ...] = ()
    rule: str = "unknown"
    evidence: tuple[str, ...] = ()


def _matches(base: str, uri: str) -> bool:
    declared = _literal_url(base)
    target = _literal_url(uri)
    return bool(declared and target and matching_prefix(declared, target) is not None)


def _route(repo: str, sm: ServiceMap, catalog: ProviderIndex, call: InvocationInput) -> Route:
    try:
        uri = urlsplit(call.uri)
    except ValueError:
        return Route()
    if not call.uri or uri.username is not None:
        return Route()
    path = uri.path or "/"
    if uri.scheme in ("http", "https") and uri.hostname:
        urls = [call.uri]
        rule = "literal-origin"
    elif not uri.netloc and not uri.scheme and call.uri.startswith("/"):
        urls = [origin.rstrip("/") + path for origin in call.origins]
        rule = "configured-origin"
    else:
        return Route()
    _, caller = owner_of(sm, call.file)
    clients = [
        client
        for service in sm.services
        if service.id == caller
        for client in service.clients
        if client.target_service
    ]
    explicit = {
        (client.target_repo or repo, client.target_service)
        for client in clients
        if not uri.scheme and call.uri_ref and call.uri_ref in client.base_urls
    }
    if not explicit:
        if len(set(urls)) > 1:
            return Route((), "conflicting-origins")
        explicit = {
            (client.target_repo or repo, client.target_service)
            for client in clients
            if any(_matches(base, url) for base in client.base_urls for url in urls)
        }
    if explicit:
        # An absent explicit target must not fall through to another service.
        if len(explicit) != 1:
            available = tuple(sorted(explicit & catalog.keys()))
            return Route(available if len(available) > 1 else (), "conflicting-clients")
        scope = next(iter(explicit))
        if scope not in catalog or path not in catalog[scope].mounts:
            return Route((), "unavailable-client-target")
        return Route((scope,), "declared-client")

    if not urls:
        return Route((), "symbolic" if call.uri_ref else "unknown")
    bases = {s.id: s.base_urls for s in sm.services}
    found = []
    for key, provider in catalog.items():
        if path not in provider.mounts:
            continue
        origins = set(provider.origins)
        if key[0] == repo:
            origins.update(bases.get(key[1], []))
        if any(_matches(base, urls[0]) for base in origins):
            found.append(key)
    return Route(tuple(sorted(found)), rule)


def _corroborated_route(
    call: InvocationInput,
    catalog: ProviderIndex,
    known: dict[tuple[ServiceRef, str], tuple[str, ...]],
) -> Route:
    """Corroborate a named endpoint reference with an independently routed client.

    A shared path or a field-name match alone never establishes ownership.
    Only exact service-specific keys, a single mounted service with that id,
    and independent configuration evidence for that same destination qualify.
    """
    path = urlsplit(call.uri).path
    ref = call.uri_ref.partition(":")[2]
    match = re.fullmatch(r"([A-Za-z]\w*)_(?:ENDPOINT|BASE_URL|URL)", ref, re.IGNORECASE)
    if not match:
        return Route((), "symbolic")
    name = match[1].lower().replace("_", "-")
    candidates = [
        key
        for key, provider in catalog.items()
        if key[1].lower().replace("_", "-") == name and path in provider.mounts
    ]
    if len(candidates) != 1:
        return Route((), "symbolic")
    key = candidates[0]
    support = known.get((key, path))
    if not support or catalog[key].schema is None:
        return Route((), "symbolic")
    return Route((key,), "corroborated-endpoint", support)


def resolve_routes(
    repo: str,
    sm: ServiceMap,
    catalog: ProviderIndex,
    calls: list[InvocationInput],
) -> Iterator[tuple[InvocationInput, Route]]:
    """Resolve each caller in the same source generation regardless of input order."""
    routes = [_route(repo, sm, catalog, call) for call in calls]
    known: dict[tuple[ServiceRef, str], tuple[str, ...]] = {}
    for call, route in zip(calls, routes, strict=True):
        if (
            not call.cache_only
            and len(route.scopes) == 1
            and call.evidence
            and route.rule in ("configured-origin", "literal-origin")
        ):
            key = (route.scopes[0], urlsplit(call.uri).path)
            known.setdefault(key, tuple(sorted(call.evidence)))
    for call, route in zip(calls, routes, strict=True):
        if route.rule == "symbolic":
            route = _corroborated_route(call, catalog, known)
        yield call, route
