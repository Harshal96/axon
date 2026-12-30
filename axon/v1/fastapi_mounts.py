"""Resolve literal FastAPI route constants and loops over imported routers."""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

from .facts import FileFacts, IncludeFact, join_paths
from .graph import GraphSnapshot
from .parse_python import _dotted
from .python_sources import PythonSources, assigned, module_name


def _binding(
    sources: PythonSources, facts: FileFacts, expr: ast.expr
) -> tuple[FileFacts, ast.expr] | None:
    if not isinstance(expr, (ast.Name, ast.Attribute)):
        return facts, expr
    name, dot, tail = _dotted(expr).partition(".")
    if name in facts.import_map:
        if assigned(sources.parse(facts).body, name):
            return None
        module, _, name = (facts.import_map[name] + dot + tail).rpartition(".")
        target = sources.lookup(module)
        if not target:
            return None
        facts = target
    elif dot:
        return None
    value = assigned(sources.parse(facts).body, name)
    return (facts, value) if value else None


def _literal(sources: PythonSources, facts: FileFacts, expr: ast.expr) -> str | None:
    # Fold only literal concatenation, with no evaluation of runtime expressions.
    parts = [expr]
    strings = []
    while parts:
        item = parts.pop()
        if isinstance(item, ast.BinOp) and isinstance(item.op, ast.Add):
            parts.extend([item.right, item.left])
        else:
            resolved = _binding(sources, facts, item)
            value = resolved[1] if resolved else None
            if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                return None
            strings.append(value.value)
    return "".join(strings)


def _router_prefix(
    sources: PythonSources, facts: FileFacts, body: list[ast.stmt], owner: str
) -> str | None:
    constructor = assigned(body, owner)
    if not isinstance(constructor, ast.Call):
        return None
    head, dot, tail = _dotted(constructor.func).partition(".")
    origin = facts.import_map.get(head, "") + dot + tail
    if origin in {"fastapi.FastAPI", "fastapi.applications.FastAPI"}:
        return ""
    if origin not in {"fastapi.APIRouter", "fastapi.routing.APIRouter"}:
        return None
    if any(kw.arg is None for kw in constructor.keywords):
        return None
    return next(
        (_literal(sources, facts, kw.value) for kw in constructor.keywords if kw.arg == "prefix"),
        "",
    )


def _expand_loop(
    sources: PythonSources,
    facts: FileFacts,
    scope: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef,
    loop: ast.For,
    includes: dict[int, IncludeFact],
) -> None:
    if not (
        isinstance(loop.target, ast.Name)
        and len(loop.body) == 1
        and isinstance(loop.body[0], ast.Expr)
        and isinstance(call := loop.body[0].value, ast.Call)
        and (inc := includes.get(call.lineno))
        and _dotted(call.func) == inc.router + ".include_router"
        and (inc.module == loop.target.id or inc.module.startswith(loop.target.id + "."))
    ):
        return
    if not isinstance(scope, ast.Module):
        # An application factory parameter or local can hide an imported registry.
        local = {a.arg for a in ast.walk(scope.args) if isinstance(a, ast.arg)}
        local.update(
            n.id
            for n in ast.walk(scope)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        )
        if any(
            isinstance(n, ast.Name) and n.id in local
            for expr in [loop.iter, *(k.value for k in call.keywords if k.arg == "prefix")]
            for n in ast.walk(expr)
        ):
            return
    resolved = _binding(sources, facts, loop.iter)
    if not resolved:
        return
    owner, sequence = resolved
    if not isinstance(sequence, (ast.Tuple, ast.List)):
        return
    prefix = _router_prefix(sources, facts, scope.body, inc.router)
    if prefix is None:
        return
    mount = inc.prefix
    if mount is None and all(k.arg is not None for k in call.keywords):
        value = next((k.value for k in call.keywords if k.arg == "prefix"), None)
        path = _literal(sources, facts, value) if value else None
        mount = join_paths(prefix, path) if path is not None else None

    expanded = []
    # Resolve the whole sequence before changing the graph. An unknown prefix
    # still mounts its child, preventing it from appearing at an invented root.
    for element in sequence.elts:
        if not isinstance(element, (ast.Name, ast.Attribute)):
            return
        head, dot, tail = _dotted(element).partition(".")
        imported = owner.import_map.get(head)
        if not imported or assigned(sources.parse(owner).body, head):
            return
        ref = imported + dot + tail + inc.module.removeprefix(loop.target.id)
        module, _, symbol = ref.rpartition(".")
        child = sources.lookup(module)
        if (
            not child
            or not any(r.router == symbol for r in child.routes)
            or not sources.parse(child).body
        ):
            return
        expanded.append(replace(inc, module=module_name(child) + "." + symbol, prefix=mount))
    if expanded:
        facts.includes.remove(inc)
        facts.includes.extend(expanded)


def _paths(sources: PythonSources, facts: FileFacts, body: list[ast.stmt]) -> None:
    # Match the exact definition and decorator. Multiple registrations on
    # one handler must not inherit each other's path.
    for stmt in body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in stmt.decorator_list:
            if not (
                isinstance(dec, ast.Call)
                and isinstance(dec.func, ast.Attribute)
                and isinstance(dec.func.value, ast.Name)
            ):
                continue
            expr = (
                dec.args[0]
                if dec.args
                else next((k.value for k in dec.keywords if k.arg == "path"), None)
            )
            if not isinstance(expr, (ast.BinOp, ast.Name, ast.Attribute)):
                continue
            router = dec.func.value.id
            candidates = [
                route
                for route in facts.routes
                if route.framework == "fastapi"
                and route.line == stmt.lineno
                and route.router == router
                and route.method == dec.func.attr.upper()
            ]
            if len(candidates) != 1:
                continue
            prefix = _router_prefix(sources, facts, body, router)
            path = _literal(sources, facts, expr)
            if prefix is not None and path and path.startswith("/"):
                candidates[0].path = join_paths(prefix, path)


def resolve_fastapi_mounts(
    root: Path,
    snap: GraphSnapshot,
    repo: str,
    files: list[FileFacts],
    owners: dict[str, tuple[str, str]],
) -> None:
    by_service: dict[str, list[FileFacts]] = defaultdict(list)
    for facts in files:
        kind, owner = owners.get(facts.path, ("", ""))
        if facts.language == "python" and kind == "service":
            by_service[owner].append(facts)
    for group in by_service.values():
        sources = PythonSources(root, snap, repo, group)
        for facts in group:
            includes = {i.line: i for i in facts.includes if i.kind == "fastapi"}
            routes = any(r.framework == "fastapi" for r in facts.routes)
            if not (routes or includes):
                continue
            module = sources.parse(facts)
            if routes:
                _paths(sources, facts, module.body)
            if includes:
                for scope in [module, *module.body]:
                    if isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
                        for stmt in scope.body:
                            if isinstance(stmt, ast.For):
                                _expand_loop(sources, facts, scope, stmt, includes)
