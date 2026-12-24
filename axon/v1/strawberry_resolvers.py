"""Bind SDL coordinates only through a mounted, source-visible Strawberry schema."""

from __future__ import annotations

import ast
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from .facts import FileFacts
from .graphql_discovery import _ROUTER, _qualified, _strawberry_mounts
from .models import (
    Confidence,
    EdgeKind,
    Evidence,
    GraphEdge,
    NodeKind,
    repo_node_id,
    symbol_node_id,
)
from .parse_python import _dotted
from .python_sources import PythonSources, assigned
from .servicemap import ServiceMap, owner_of

if TYPE_CHECKING:
    from .graph import GraphSnapshot
    from .graphql_schema import ProviderSchema

_Function = (ast.FunctionDef, ast.AsyncFunctionDef)
_Class = tuple[FileFacts, ast.ClassDef]


def _argument(call: ast.Call, name: str, pos: int = -1) -> ast.expr | None:
    if any(k.arg is None for k in call.keywords) or any(
        isinstance(a, ast.Starred) for a in call.args
    ):
        return None
    values = [k.value for k in call.keywords if k.arg == name]
    if 0 <= pos < len(call.args):
        values.append(call.args[pos])
    return values[0] if len(values) == 1 else None


def _schema_call(module: ast.Module, router: ast.Call) -> ast.Call | None:
    """Trace a local binding or a single module-level app factory invocation."""
    value = _argument(router, "schema", 0)
    owners = [
        stmt for stmt in module.body if isinstance(stmt, _Function) and router in ast.walk(stmt)
    ]
    if isinstance(value, ast.Name) and owners:
        owner = owners[0]
        params = owner.args.posonlyargs + owner.args.args
        names = [p.arg for p in params]
        if value.id in names or any(p.arg == value.id for p in owner.args.kwonlyargs):
            if any(
                isinstance(n, ast.Name) and n.id == value.id and isinstance(n.ctx, ast.Store)
                for n in ast.walk(owner)
            ):
                return None
            calls = [
                stmt.value
                for stmt in module.body
                if isinstance(stmt, (ast.Assign, ast.AnnAssign))
                and isinstance(stmt.value, ast.Call)
                and _dotted(stmt.value.func) == owner.name
            ]
            if len(calls) != 1:
                return None
            value = _argument(
                calls[0], value.id, names.index(value.id) if value.id in names else -1
            )
        elif any(
            isinstance(n, ast.Name) and n.id == value.id and isinstance(n.ctx, ast.Store)
            for n in ast.walk(owner)
        ):
            value = assigned(owner.body, value.id)
    if isinstance(value, ast.Name):
        value = assigned(module.body, value.id)
    if not isinstance(value, ast.Call):
        return None
    factories = [
        stmt
        for stmt in module.body
        if isinstance(stmt, ast.FunctionDef) and stmt.name == _dotted(value.func)
    ]
    if factories:
        factory = factories[0]
        if len(factories) != 1 or factory.decorator_list:
            return None
        returns = [stmt for stmt in ast.walk(factory) if isinstance(stmt, ast.Return)]
        if len(returns) != 1 or returns[0] not in factory.body:
            return None
        result = returns[0].value
        if not isinstance(result, ast.Call):
            return None
        # Roots shadowed by a factory parameter cannot be read as imports.
        local = {arg.arg for arg in ast.walk(factory) if isinstance(arg, ast.arg)}
        local.update(
            n.id
            for n in ast.walk(factory)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        )
        if any(
            isinstance(n, ast.Name) and n.id in local
            for expr in [
                result.func,
                *result.args[:2],
                *(k.value for k in result.keywords if k.arg in {"query", "mutation"}),
            ]
            for n in ast.walk(expr)
        ):
            return None
        return result
    return value


def _strawberry(facts: FileFacts, expr: ast.expr, member: str) -> bool:
    name = _dotted(expr)
    return (
        name.partition(".")[0] in facts.import_map
        and _qualified(facts, name) == "strawberry." + member
    )


def _decorated(
    facts: FileFacts,
    item: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
    decorator: str,
) -> str | None:
    """Return a literal GraphQL name or an empty string for implicit naming."""
    matches = [
        d
        for d in item.decorator_list
        if _strawberry(facts, d.func if isinstance(d, ast.Call) else d, decorator)
    ]
    if len(matches) != 1:
        return None
    dec = matches[0]
    if isinstance(dec, ast.Call):
        if dec.args or any(k.arg in (None, "resolver") for k in dec.keywords):
            return None
        if any(k.arg == "name" for k in dec.keywords):
            explicit = _argument(dec, "name")
            if (
                isinstance(explicit, ast.Constant)
                and isinstance(explicit.value, str)
                and explicit.value
            ):
                return explicit.value
            return None
    return ""


class _Sources(PythonSources):
    def root_class(self, origin: FileFacts, ref: ast.expr | None) -> _Class | None:
        if not isinstance(ref, (ast.Name, ast.Attribute)):
            return None
        dotted = _dotted(ref)
        head = dotted.partition(".")[0]
        if assigned(self.parse(origin).body, head):
            return None
        if "." in dotted and head not in origin.import_map:
            return None
        module, _, name = _qualified(origin, dotted).rpartition(".")
        facts = self.lookup(module) if module else origin
        if not facts:
            return None
        matches = [
            cls
            for cls in self.parse(facts).body
            if isinstance(cls, ast.ClassDef) and cls.name == name
        ]
        return (facts, matches[0]) if len(matches) == 1 else None

    def lineage(self, entry: _Class) -> list[_Class]:
        todo = [entry]
        visited: set[tuple[str, str]] = set()
        for facts, cls in todo:
            key = (facts.path, cls.name)
            if key in visited or _decorated(facts, cls, "type") is None:
                return []
            visited.add(key)
            for base in cls.bases:
                parent = self.root_class(facts, base)
                if not parent:
                    return []
                todo.append(parent)
        return todo


def _schema_type(sources: _Sources, facts: FileFacts, call: ast.Call) -> str | None:
    """Reject a local subclass that replaces the registered root arguments."""
    if _strawberry(facts, call.func, "Schema"):
        return facts.path
    parent = sources.root_class(facts, call.func)
    if not parent:
        return None
    module, cls = parent
    if len(cls.bases) != 1 or not _strawberry(module, cls.bases[0], "Schema"):
        return None
    for member in cls.body:
        if isinstance(member, ast.FunctionDef) and member.name == "__init__":
            forwarded = [
                n
                for n in ast.walk(member)
                if isinstance(n, ast.Call) and _dotted(n.func) == "super.__init__"
            ]
            if (
                len(forwarded) != 1
                or call.args
                or not member.args.kwarg
                or any(
                    a.arg in {"query", "mutation"}
                    for a in member.args.args + member.args.kwonlyargs
                )
                or any(
                    isinstance(n, ast.Name)
                    and n.id == member.args.kwarg.arg
                    and n not in ast.walk(forwarded[0])
                    for n in ast.walk(member)
                )
            ):
                return None
            keywords = forwarded[0].keywords
            if any(k.arg in {"query", "mutation"} for k in keywords) or not any(
                k.arg is None
                and isinstance(k.value, ast.Name)
                and k.value.id == member.args.kwarg.arg
                for k in keywords
            ):
                return None
    return module.path


def bind_strawberry(
    snap: GraphSnapshot,
    sm: ServiceMap,
    files: list[FileFacts],
    providers: dict[str, ProviderSchema],
) -> None:
    repo = snap.nodes.get(repo_node_id(sm.repo))
    if not repo or not repo.props.get("source_path") or not providers:
        return
    root = Path(repo.props["source_path"])
    for service, mounts in _strawberry_mounts(root, sm, files).items():
        provider = providers.get(service)
        if not provider or provider.schema is None or len(mounts) != 1:
            continue
        _, evidence = mounts[0]
        path, line = evidence[0].rsplit(":", 1)
        owned = [
            f
            for f in files
            if f.language == "python" and owner_of(sm, f.path) == ("service", service)
        ]
        by_path = {f.path: f for f in owned}
        main = by_path.get(path)
        sources = _Sources(root, snap, sm.repo, owned)
        mount_files = {site.rsplit(":", 1)[0] for site in evidence}
        if not main or not all(
            p in by_path and sources.parse(by_path[p]).body for p in mount_files
        ):
            continue
        module = sources.parse(main)
        routers = [
            n
            for n in ast.walk(module)
            if isinstance(n, ast.Call)
            and n.lineno == int(line)
            and (_qualified(main, _dotted(n.func)) == _ROUTER or len(evidence) > 2)
        ]
        if len(routers) != 1 or not (schema := _schema_call(module, routers[0])):
            continue
        schema_file = _schema_type(sources, main, schema)
        if not schema_file:
            continue
        # Configuration can replace camel-casing or install a custom converter.
        modules = [sources.parse(f) for f in owned if f.path in {path, schema_file}]
        customized = any(
            isinstance(n, ast.keyword) and n.arg in {"name_converter", "auto_camel_case"}
            for m in modules
            for n in ast.walk(m)
        )
        for pos, (operation, decorator) in enumerate(
            (("query", "field"), ("mutation", "mutation"))
        ):
            root_name = provider.roots.get(operation)
            root_cls = sources.root_class(main, _argument(schema, operation, pos))
            if not root_name or not root_cls:
                continue
            if (_decorated(*root_cls, "type") or root_cls[1].name) != root_name:
                continue
            lineage = sources.lineage(root_cls)
            members = Counter(
                n.name for _, cls in lineage for n in cls.body if isinstance(n, _Function)
            )
            candidates: dict[str, list[tuple[FileFacts, str, int]]] = defaultdict(list)
            for facts, cls in lineage:
                for fn in cls.body:
                    if not isinstance(fn, _Function) or members[fn.name] != 1:
                        continue
                    name = _decorated(facts, fn, decorator)
                    if name is None or (not name and customized):
                        continue
                    head, *tail = fn.name.split("_")
                    name = name or head + "".join(part[:1].upper() + part[1:] for part in tail)
                    candidates[f"{root_name}.{name}"].append(
                        (facts, f"{cls.name}.{fn.name}", fn.lineno)
                    )
            for coord, methods in candidates.items():
                if len(methods) != 1 or coord not in provider.endpoints:
                    continue
                facts, qualified, lineno = methods[0]
                symbol = snap.nodes.get(symbol_node_id(sm.repo, facts.path, qualified))
                if not symbol or symbol.kind != NodeKind.SYMBOL or symbol.line_start != lineno:
                    continue
                endpoint = provider.endpoints[coord]
                dependencies = {
                    *mount_files,
                    schema_file,
                    *(f.path for f, _ in lineage),
                    *provider.dependencies,
                }
                snap.nodes[endpoint].props["source"] = "both"
                snap.add_edge(
                    GraphEdge(
                        from_id=symbol.id,
                        to_id=endpoint,
                        kind=EdgeKind.HANDLES,
                        confidence=Confidence.INFERRED,
                        evidence=Evidence(
                            file=facts.path,
                            line=lineno,
                            rule="graphql:strawberry-resolver",
                            detail=coord,
                        ),
                        props={
                            "registration_file": path,
                            "registration_line": str(schema.lineno),
                            "graphql_dependencies": json.dumps(sorted(dependencies)),
                        },
                    )
                )
