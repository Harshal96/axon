"""Discover static GraphQL transports without executing application configuration."""

from __future__ import annotations

import ast
import posixpath
import re
import warnings
from collections import defaultdict
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from tree_sitter import Node

from axon.v1.facts import CallFact, FileFacts, join_paths
from axon.v1.graphql_inputs import InvocationInput
from axon.v1.graphql_schema import ProviderSchema
from axon.v1.js_bindings import JSBindings, field, literal, source
from axon.v1.js_modules import runtime_exports
from axon.v1.parse_javascript import _parse_source
from axon.v1.parse_python import _dotted
from axon.v1.servicemap import ServiceMap, is_ignored, owner_of
from axon.v1.source_languages import GRAPHQL_SUFFIXES, LANGUAGE_BY_SUFFIX

_COMPOSE = re.compile(r"(?:docker-)?compose(?:\.[\w.-]+)?\.ya?ml")
_CODEGEN = re.compile(r"(?:graphql-)?codegen(?:\.config)?\.(?:[mc]?[jt]s|json|ya?ml)")
_EXAMPLES = (".env.example", ".env.sample")
_ROUTER = "strawberry.fastapi.GraphQLRouter"


def is_graphql_config(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return bool(name in _EXAMPLES or _COMPOSE.fullmatch(name) or _CODEGEN.fullmatch(name))


def _source(root: Path, path: str) -> str:
    """Never follow symlinks from config examples into real configuration."""
    try:
        file = root / path
        if file.resolve() != file or not file.is_relative_to(root) or not file.is_file():
            return ""
        if file.stat().st_size > 2_000_000:
            return ""
        return file.read_text(encoding="utf-8")
    except (OSError, ValueError, RuntimeError):
        return ""


def _qualified(facts: FileFacts, name: str) -> str:
    head, dot, tail = name.partition(".")
    return facts.import_map.get(head, head) + dot + tail


def _subclasses(root: Path, files: list[FileFacts]) -> dict[str, list[str]]:
    """Resolve generic bases, which may be absent from the bare class hierarchy."""
    classes: dict[str, list[str]] = defaultdict(list)
    for facts in files:
        if not facts.superclasses or not any(
            value in {"strawberry", "strawberry.fastapi", _ROUTER}
            for value in facts.import_map.values()
        ):
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                module = ast.parse(_source(root, facts.path))
        except (SyntaxError, ValueError, RecursionError):
            continue
        for node in module.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for base in node.bases:
                name = _dotted(base.value if isinstance(base, ast.Subscript) else base)
                if _qualified(facts, name) == _ROUTER:
                    parts = [*Path(facts.path).with_suffix("").parts, node.name]
                    for i in range(len(parts) - 1):
                        classes[".".join(parts[i:])].append(f"{facts.path}:{node.lineno}")
    return classes


def _constructor(facts: FileFacts, site: CallFact, var: str) -> CallFact | None:
    bindings = [
        b
        for b in facts.bindings
        if b.var == var and b.caller == site.caller and b.line <= site.line
    ]
    if len(bindings) != 1:
        return None
    binding = bindings[0]
    return next(
        (c for c in facts.calls if c.line == binding.line and c.called == binding.source),
        None,
    )


def _strawberry_mounts(
    root: Path, sm: ServiceMap, files: list[FileFacts]
) -> dict[str, list[tuple[str, list[str]]]]:
    mounts: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    classes = _subclasses(root, files)
    for facts in files:
        if facts.language != "python" or not facts.includes:
            continue
        kind, service = owner_of(sm, facts.path)
        if kind != "service":
            continue
        sites = {(c.line, c.called): c for c in facts.calls}
        for inc in facts.includes:
            if inc.kind != "fastapi" or inc.prefix is None:
                continue
            site = sites.get((inc.line, inc.router + ".include_router"))
            if not site or not (app := _constructor(facts, site, inc.router)):
                continue
            if _qualified(facts, app.called) != "fastapi.FastAPI":
                continue
            target = dict(site.arg_refs)
            if target.get(0, target.get("router", "")) == f"call:{inc.module}":
                router = sites.get((inc.line, inc.module))
            else:
                router = _constructor(facts, site, inc.module)
            if router is None:
                continue
            name = _qualified(facts, router.called)
            evidence = [f"{facts.path}:{router.line}", f"{facts.path}:{inc.line}"]
            if name != _ROUTER:
                if "." not in name:
                    name = facts.path[:-3].replace("/", ".") + "." + name
                if len(classes.get(name, [])) != 1:
                    continue
                evidence.extend(classes[name])
            path = router.arguments.get("path", "")
            if "path" in router.arguments and not path.startswith("/"):
                continue
            if "{" in path or "{" in inc.prefix:
                continue
            mounts[service].append((join_paths(inc.prefix, path), evidence))
    return mounts


def discover_graphql_specs(root: Path, sm: ServiceMap, files: list[FileFacts]) -> ServiceMap:
    """A single provider-owned SDL and Strawberry mount can supply a missing spec."""
    missing = {s.id for s in sm.services if not any(p.endswith(GRAPHQL_SUFFIXES) for p in s.specs)}
    candidates: dict[str, list[str]] = defaultdict(list)
    for facts in files:
        doc = facts.graphql_document
        if not doc or not doc.definitions:
            continue
        kind, service = owner_of(sm, facts.path)
        if kind != "service" or service not in missing:
            continue
        if {"clients", "client", "generated", "tests", "fixtures"} & {
            part.lower() for part in Path(facts.path).parts
        }:
            continue
        kinds = {d.get("kind") for d in doc.definitions}
        if {"operation_definition", "fragment_definition"} & kinds:
            continue
        if "schema_definition" in kinds or any(
            d.get("kind") == "object_type_definition" and d.get("name", {}).get("value") == "Query"
            for d in doc.definitions
        ):
            candidates[service].append(facts.path)
    if not candidates:
        return sm
    mounts = _strawberry_mounts(root.resolve(), sm, files)
    enriched = sm.model_copy(deep=True)
    for svc in enriched.services:
        if len(candidates[svc.id]) == len(mounts[svc.id]) == 1:
            svc.specs.extend(candidates[svc.id])
    return enriched


def _config(text: str) -> dict[str, Any]:
    try:
        data = YAML(typ="rt").load(text)
    except (YAMLError, ValueError, TypeError, RecursionError, OverflowError):
        return {}
    return data if isinstance(data, dict) else {}


def _compose_owner(sm: ServiceMap, directory: str, name: str, build: Any) -> str:
    # A Compose service describes how to reach a declared service. Do not
    # create ownership from a Dockerfile or guess between conflicting clues.
    def slug(value: str) -> str:
        return value.lower().replace("_", "-")

    owners = {
        s.id
        for s in sm.services
        if slug(name) in {slug(s.id), *(slug(Path(r).name) for r in s.roots)}
    }
    context = build.get("context", ".") if isinstance(build, dict) else build
    dockerfile = build.get("dockerfile", "Dockerfile") if isinstance(build, dict) else "Dockerfile"
    if isinstance(context, str) and isinstance(dockerfile, str):
        path = posixpath.normpath(posixpath.join(directory, context, dockerfile))
        if not path.startswith(("../", "/")) and "$" not in path and "://" not in path:
            kind, service = owner_of(sm, path)
            if kind == "service":
                owners.add(service)
    return next(iter(owners)) if len(owners) == 1 else ""


def _published_port(entry: Any) -> int | None:
    if isinstance(entry, dict):
        if entry.get("protocol", "tcp") != "tcp":
            return None
        if entry.get("host_ip", "") not in ("", "127.0.0.1", "0.0.0.0"):
            return None
        published, target = entry.get("published"), entry.get("target")
        if not isinstance(published, (int, str)) or not isinstance(target, (int, str)):
            return None
        raw = f"{published}:{target}"
    elif isinstance(entry, str):
        raw = entry
    else:
        return None
    match = re.fullmatch(r"(?:(?:127\.0\.0\.1|0\.0\.0\.0):)?(\d{1,5}):(\d{1,5})(?:/tcp)?", raw)
    if not match or not all(0 < int(p) <= 65535 for p in match.groups()):
        return None
    return int(match[1])


def _compose(sm: ServiceMap, providers: dict[str, ProviderSchema], path: str, text: str) -> None:
    services = _config(text).get("services")
    if not isinstance(services, dict):
        return
    for name, config in services.items():
        if not isinstance(name, str) or not isinstance(config, dict):
            continue
        owner = _compose_owner(sm, posixpath.dirname(path), name, config.get("build"))
        ports = config.get("ports")
        if owner not in providers or not isinstance(ports, list):
            continue
        provider = providers[owner]
        for i, entry in enumerate(ports):
            if port := _published_port(entry):
                try:
                    line = config["ports"].lc.item(i)[0] + 1
                except (AttributeError, KeyError, TypeError, IndexError):
                    continue
                provider.origins.update({f"http://localhost:{port}", f"http://127.0.0.1:{port}"})
                provider.dependencies.add(path)
                provider.evidence.append(f"{path}:{line}")


@dataclass(frozen=True)
class _Codegen:
    file: str
    line: int
    schema: str
    documents: list[str]


def _js_codegen(path: str, text: str) -> _Codegen | None:
    """Read exported schema and document literals, including environment defaults."""
    root = _parse_source(LANGUAGE_BY_SUFFIX[Path(path).suffix], text.encode())
    if root.has_error:
        return None
    bindings = JSBindings(root)
    exports: list[Node] = []
    for stmt in root.named_children:
        if stmt.type == "export_statement":
            exports.extend(expr for key, expr in runtime_exports(stmt) if key == "default")
        if stmt.type == "expression_statement" and stmt.named_children:
            expr = stmt.named_children[0]
            right = field(expr, "right")
            if right and source(field(expr, "left")) == "module.exports":
                exports.append(right)
    obj = bindings.stable_expr(exports[0]) if len(exports) == 1 else None
    if not obj or obj.type != "object" or bindings.mutated_object(obj):
        return None
    entries: dict[str, list[tuple[str, int]]] = {}
    for item in obj.named_children:
        if item.type == "spread_element":
            return None
        key = field(item, "key") or item
        name = literal(key) or source(key)
        if name not in {"schema", "documents"}:
            continue
        value = bindings.stable_expr(field(item, "value") or item)
        if name in entries or not value:
            return None
        entries[name] = []
        for elem in value.named_children if value.type == "array" else [value]:
            if elem.type == "comment":
                continue
            node = bindings.stable_expr(elem)
            if node and node.type == "binary_expression":
                if source(field(node, "operator")) not in {"??", "||"} or not re.fullmatch(
                    r"(?:process|import\.meta)\.env\.\w+", source(field(node, "left"))
                ):
                    return None
                node = bindings.stable_expr(field(node, "right"))
            if not node or not (string := literal(node)):
                return None
            entries[name].append((string, node.start_point.row + 1))
    schemas = entries.get("schema", [])
    if len(schemas) != 1:
        return None
    url, line = schemas[0]
    return _Codegen(path, line, url, [glob for glob, _ in entries.get("documents", [])])


def _codegen(path: str, text: str) -> _Codegen | None:
    if Path(path).suffix in LANGUAGE_BY_SUFFIX:
        return _js_codegen(path, text)
    data = _config(text)
    schema, docs = data.get("schema"), data.get("documents", [])
    if isinstance(schema, list) and len(schema) == 1:
        schema = schema[0]
    if isinstance(docs, str):
        docs = [docs]
    if not isinstance(schema, str) or not isinstance(docs, list):
        return None
    if not all(isinstance(d, str) for d in docs):
        return None
    try:
        line = getattr(data, "lc").value("schema")[0] + 1
    except (AttributeError, KeyError, TypeError):
        return None
    return _Codegen(path, line, schema, docs)


def _endpoint(value: str) -> tuple[str, str] | None:
    """Allow HTTP(S) origins and simple paths only. Never retain credentials."""
    if not re.fullmatch(r"https?://[\w.-]+(?::\d{1,5})?(?:/[\w./-]*)?", value):
        return None
    url = urlsplit(value)
    try:
        if url.port == 0:
            return None
    except ValueError:
        return None
    return f"{url.scheme}://{url.netloc.lower()}", url.path


def _matches_documents(
    config: _Codegen, call: InvocationInput, service: str, sm: ServiceMap
) -> bool:
    kind, owner = owner_of(sm, config.file)
    if kind == "service" and owner != service:
        return False
    if not config.documents:
        return kind == "service" and owner == service
    directory = posixpath.dirname(config.file)
    patterns = [posixpath.normpath(posixpath.join(directory, p)) for p in config.documents]
    if any(p.startswith("!") for p in config.documents):
        return False
    return any(
        (
            ("/**/" in f"/{pattern}" or path.count("/") == pattern.count("/"))
            and (fnmatchcase(path, pattern) or fnmatchcase(path, pattern.replace("**/", "")))
        )
        for path in [d.path for d in call.documents]
        for pattern in patterns
    )


def _example_settings(
    root: Path, sm: ServiceMap, path: str
) -> dict[str, list[tuple[str, str, int]]]:
    entries: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
    if is_ignored(sm, path):
        return entries
    for line, raw in enumerate(_source(root, path).splitlines(), 1):
        key, _, value = raw.partition("=")
        if pair := _endpoint(value.strip().strip("\"'")):
            entries[key.strip()].append((*pair, line))
    return entries


def _client_origins(
    root: Path, sm: ServiceMap, calls: list[InvocationInput], configs: list[_Codegen]
) -> None:
    # A generator targets a schema, not a runtime client. Do not share it
    # across clients or unrelated apps that happen to use the same path.
    scopes: dict[str, set[tuple[str, str]]] = defaultdict(set)
    examples: dict[str, dict[str, list[tuple[str, str, int]]]] = {}
    for call in calls:
        kind, owner = owner_of(sm, call.file)
        if kind == "service" and call.via not in {"fetch", "axios.post"}:
            scopes[owner].add((call.uri, call.uri_ref))
    for call in calls:
        kind, owner = owner_of(sm, call.file)
        if kind != "service" or call.uri.startswith("//"):
            continue
        if not call.uri.startswith("/") and (call.uri or not call.uri_ref):
            continue
        if call.uri_ref and not call.uri_ref.startswith("env:"):
            continue
        hints: list[tuple[str, str, int]] = []
        if call.uri_ref:
            key = call.uri_ref.removeprefix("env:")
            endpoints: set[str] = set()
            for parent in Path(call.file).parents:
                for name in _EXAMPLES:
                    path = (parent / name).as_posix()
                    if path not in examples:
                        examples[path] = _example_settings(root, sm, path)
                    for url, prefix, line in examples[path].get(key, []):
                        endpoints.add(prefix.rstrip("/") + call.uri)
                        hints.append((url, path, line))
            # A symbolic reference with no suffix requires a complete
            # endpoint in the example. Never fill in an unbound client.
            if endpoints:
                if len(endpoints) != 1 or "" in endpoints:
                    call.uri = ""
                    continue
                call.uri = endpoints.pop()
        if call.via not in {"fetch", "axios.post"} and len(scopes[owner]) == 1:
            for cfg in configs:
                parsed = _endpoint(cfg.schema)
                if parsed and parsed[1] == call.uri and _matches_documents(cfg, call, owner, sm):
                    hints.append((parsed[0], cfg.file, cfg.line))
        origins = {url for url, _, _ in hints}
        if origins:
            call.origins = sorted(origins)
            call.evidence.extend(f"{path}:{line}" for _, path, line in hints)
            call.dependencies = sorted(set(call.dependencies) | {path for _, path, _ in hints})


def discover_graphql(
    root: Path,
    sm: ServiceMap,
    files: list[FileFacts],
    providers: dict[str, ProviderSchema],
    calls: list[InvocationInput],
    *,
    paths: list[str] | None = None,
) -> None:
    if not (providers or calls):
        return
    root = root.resolve()
    from axon.v1.indexer import _is_test_path, collect_files

    if paths is None:
        paths = collect_files(root, sm)
    if providers:
        for service, registrations in _strawberry_mounts(root, sm, files).items():
            if service not in providers or len(registrations) != 1:
                continue
            mount, evidence = registrations[0]
            provider = providers[service]
            provider.mounts.add(mount)
            provider.evidence.extend(evidence)
            provider.dependencies.update(site.rsplit(":", 1)[0] for site in evidence)
    configs: list[_Codegen] = []
    for path in paths:
        if not is_graphql_config(path) or is_ignored(sm, path):
            continue
        if sm.index.exclude_tests and _is_test_path(path):
            continue
        if providers and _COMPOSE.fullmatch(Path(path).name):
            _compose(sm, providers, path, _source(root, path))
        if calls and _CODEGEN.fullmatch(Path(path).name):
            if config := _codegen(path, _source(root, path)):
                configs.append(config)
    if calls:
        _client_origins(root, sm, calls, configs)
