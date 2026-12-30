"""Python extraction via stdlib ast.

Covers symbols/calls plus FastAPI decorators, Django urls (path/re_path/
url/include + DRF routers best effort), and httpx/requests outbound calls.
"""

from __future__ import annotations

import ast
import json
import posixpath
import re
import threading
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from urllib.parse import urljoin

from axon.v1.facts import (
    MAX_DIAGNOSTICS_PER_FILE,
    BindingFact,
    CallFact,
    FactoryReturnFact,
    FileFacts,
    HttpFact,
    IncludeFact,
    ParseDiagnostic,
    RouteFact,
    RouterRegistrationFact,
    SignalFact,
    SymFact,
    join_paths,
)
from axon.v1.sdk_catalog import sdk_provider, url_shaped

# catch_warnings mutates process-global state and is not thread-safe.
# Serialize just the compile; visiting stays outside the lock. Pool
# workers are separate processes with their own lock.
_PARSE_LOCK = threading.Lock()

_INVALID_ESCAPE = "invalid escape sequence"
# Python 3.12 reworded the warning to '"\\d" is an invalid escape sequence...'.
_INVALID_ESCAPE_RE = re.compile(
    r"""^(?:invalid escape sequence '(?P<old>.*)'"""
    r"""|"(?P<new>\\[^"]*)" is an invalid escape sequence)"""
)


def _is_invalid_escape(message: str) -> bool:
    return bool(_INVALID_ESCAPE_RE.match(message))


def _normalize_escape_message(message: str) -> str:
    """Store one wording for invalid escapes on every Python version."""
    match = _INVALID_ESCAPE_RE.match(message)
    if match and match.group("new") is not None:
        return f"{_INVALID_ESCAPE} '{match.group('new')}'"
    return message


_MODULE = "<module>"
_HTTP_MODULES = {"requests", "httpx"}
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "request"}
CLIENT_ROOTS = {"httpx", "requests", "aiohttp", "urllib", "urllib3"}
HTTP_CLIENT_CONSTRUCTORS = {"Client", "AsyncClient", "Session", "ClientSession", "PoolManager"}


CLIENT_FACTORY_HELPERS = frozenset(
    {
        "get_api",
        "get_V1Api",
        "get_v1_api",
        "get_V2Api",
        "get_v2_api",
        "get_internal_api",
        "get_default_api",
        "get_Api",
        "setup_api_client",
    }
)


def _dotted(node: ast.expr) -> str:
    parts: list[str] = []
    cur: ast.expr | None = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    elif isinstance(cur, ast.Call):
        callee = _dotted(cur.func)
        leaf = callee.rsplit(".", 1)[-1]
        if not callee or not (
            leaf[:1].isupper() or leaf.startswith(("get_", "GET_")) or leaf == "super"
        ):
            return ""
        parts.append(callee)
    else:
        return ""
    return ".".join(reversed(parts))


def _str_const(node: ast.expr | None) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):  # f-string -> template with {} holes
        out = ""
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                out += v.value
            else:
                out += "{var}"
        return out
    return ""


def _first_str_arg(call: ast.Call) -> str:
    for a in call.args:
        s = _str_const(a)
        if s:
            return s
    for kw in call.keywords:
        if kw.arg in ("url", "path"):
            return _str_const(kw.value)
    return ""


@dataclass
class _FastAPIRouter:
    prefix: str | None
    has_builtin_router: bool = False


@dataclass(frozen=True)
class _RouteHandler:
    qualified: str


def _http_names(
    body: list[ast.stmt] | list[ast.expr], args: ast.arguments | None = None
) -> dict[str, str]:
    """Classify unambiguous HTTP imports and dictionary literals in one lexical scope."""
    names: dict[str, str] = {}

    def bind(name: str, source: str = "") -> None:
        names[name] = source if names.get(name, source) == source else ""

    if args:
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
            if arg is not None:
                bind(arg.arg)
    stack: list[ast.AST] = list(body)
    dict_targets: set[ast.expr] = set()
    while stack:
        item = stack.pop()
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bind(item.name)
            continue
        if isinstance(item, ast.Lambda):
            continue
        if isinstance(item, (ast.ImportFrom, ast.Import)):
            for alias in item.names:
                origin = ""
                if (
                    isinstance(item, ast.ImportFrom)
                    and not item.level
                    and item.module in _HTTP_MODULES
                    and alias.name in HTTP_METHODS
                ):
                    origin = f"{item.module}.{alias.name}"
                elif isinstance(item, ast.Import) and alias.name in _HTTP_MODULES:
                    origin = alias.name
                bind(alias.asname or alias.name.partition(".")[0], origin)
        elif isinstance(item, (ast.Assign, ast.AnnAssign)) and isinstance(
            item.value, (ast.Dict, ast.DictComp)
        ):
            dict_targets.update(item.targets if isinstance(item, ast.Assign) else [item.target])
        elif isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
            bind(item.id, "dict" if item in dict_targets else "")
        elif isinstance(item, (ast.Nonlocal, ast.Global)):
            for name in item.names:
                bind(name)
        elif isinstance(item, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and item.name:
            bind(item.name)
        elif isinstance(item, ast.MatchMapping) and item.rest:
            bind(item.rest)
        stack.extend(ast.iter_child_nodes(item))
    return names


class _Visitor(ast.NodeVisitor):
    def __init__(self, facts: FileFacts) -> None:
        self.facts = facts
        self.stack: list[str] = []  # qualified scope stack
        self.scope_kinds: list[str] = []
        self.router_prefixes: dict[str, str] = {}  # var name -> prefix
        self.module_handlers: dict[str, _RouteHandler] = {}
        # Imported names, defined handlers and router instances in their lexical scope.
        self.route_bindings: dict[tuple[str, str], str | _RouteHandler | _FastAPIRouter | None] = {}
        self.url_prefixes: list[str] = [""]
        self.frameworks: dict[str, str] = {}
        self.strings: dict[tuple[str, str], str] = {}
        self.drf_parent_prefixes: dict[str, str] = {}
        self.drf_routers: dict[str, list[RouteFact]] = {}
        self.actions: dict[str, tuple[list[str], bool, str]] = {}
        self.patterns: dict[str, list[ast.expr]] = {}
        self.dynamic_members: list[tuple[str, str, int]] = []
        self.globals: dict[str, set[str]] = {}
        self.function_params: dict[str, list[str]] = {}
        self.string_alternatives: dict[tuple[str, str], list[str]] = {}
        self.http_bases: dict[tuple[str, str], str] = {}
        self.mapping_receivers: set[tuple[str, str]] = set()
        self.http_name_scopes: list[tuple[dict[str, str], bool]] = []

    def visit_Module(self, node: ast.Module) -> None:
        # App factories may refer to globals declared after the factory itself.
        self.module_handlers = {
            stmt.name: _RouteHandler(stmt.name)
            for stmt in node.body
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.http_name_scopes.append((_http_names(node.body), False))
        self.generic_visit(node)
        self.http_name_scopes.pop()

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.visit(node.args)
        self.http_name_scopes.append((_http_names([node.body], node.args), False))
        self.visit(node.body)
        self.http_name_scopes.pop()

    def _http_name(self, name: str) -> str:
        for depth, (scope, is_class) in enumerate(reversed(self.http_name_scopes)):
            if is_class and depth:
                continue  # A method closes over enclosing functions, not class attributes.
            if "*" in scope:
                return ""
            if name in scope:
                return scope[name]
        return ""

    # -- scopes ------------------------------------------------------------
    def _qual(self, name: str) -> str:
        return ".".join([*self.stack, name]) if self.stack else name

    def _caller(self) -> str:
        return ".".join(self.stack)

    def _import_origin(self, dotted: str) -> str:
        root, dot, tail = dotted.partition(".")
        return self.facts.import_map.get(root, root) + dot + tail

    def _http_client_base(self, constructor: ast.expr) -> str | None:
        if not isinstance(constructor, ast.Call):
            return None
        origin = self._import_origin(_dotted(constructor.func))
        if (
            origin.partition(".")[0] not in CLIENT_ROOTS
            or origin.rsplit(".", 1)[-1] not in HTTP_CLIENT_CONSTRUCTORS
        ):
            return None
        return next(
            (self._string(kw.value) for kw in constructor.keywords if kw.arg == "base_url"), ""
        )

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        q = self._qual(node.name)
        self.route_bindings[self._caller(), node.name] = None
        self.facts.symbols.append(
            SymFact(q, node.name, "CLASS", node.lineno, node.end_lineno or node.lineno)
        )
        decorators = [
            _dotted(d.func if isinstance(d, ast.Call) else d).rsplit(".", 1)[-1]
            for d in node.decorator_list
        ]
        fields = [
            stmt.target.id
            for stmt in node.body
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
        ]
        if (
            fields
            and any(d in {"dataclass", "define", "s", "frozen"} for d in decorators)
            and not any(
                isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
                and stmt.name == "__init__"
                for stmt in node.body
            )
        ):
            init = q + ".__init__"
            self.facts.symbols.append(
                SymFact(
                    init, "__init__", "METHOD", node.lineno, node.lineno, params=["self", *fields]
                )
            )
            for name in fields:
                self.facts.bindings.append(
                    BindingFact("self." + name, f"param:{name}@{init}", q, node.lineno)
                )
        self.facts.superclasses[q] = [name for base in node.bases if (name := _dotted(base))]
        self.stack.append(node.name)
        self.scope_kinds.append("CLASS")
        self.http_name_scopes.append((_http_names(node.body), True))
        self.generic_visit(node)
        self.http_name_scopes.pop()
        for caller, prefix, line in self.dynamic_members:
            if caller.rpartition(".")[0] == q:
                targets = [
                    sym
                    for sym in self.facts.symbols
                    if sym.kind == "METHOD"
                    and sym.qualified.rpartition(".")[0] == q
                    and sym.name.startswith(prefix)
                ]
                if len(targets) > 25:
                    self.facts.diagnostics.append(
                        ParseDiagnostic(
                            line,
                            "Resolution",
                            "dispatch targets truncated at 25",
                            severity="graph-unsound",
                        )
                    )
                for sym in targets[:25]:
                    self.facts.calls.append(
                        CallFact(caller, "self." + sym.name, line, rule="dispatch:cha")
                    )
        self.scope_kinds.pop()
        self.stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node)

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        q = self._qual(node.name)
        kind = "METHOD" if self.scope_kinds and self.scope_kinds[-1] == "CLASS" else "FUNCTION"
        sig = ast.unparse(node.args) if hasattr(ast, "unparse") else ""
        params = [a.arg for a in node.args.posonlyargs + node.args.args]
        self.facts.symbols.append(
            SymFact(q, node.name, kind, node.lineno, node.end_lineno or node.lineno, sig, params)
        )
        self.route_bindings[self._caller(), node.name] = _RouteHandler(q)
        self.function_params[q] = params + [a.arg for a in node.args.kwonlyargs]
        if node.args.kwarg:
            self.function_params[q].append(node.args.kwarg.arg)
        for name in self.function_params[q]:
            self.route_bindings[q, name] = None
        if node.args.vararg:
            self.route_bindings[q, node.args.vararg.arg] = None
        for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
            if arg.annotation and (annotation := _dotted(arg.annotation)):
                self.facts.bindings.append(BindingFact(arg.arg, annotation, q, node.lineno))
        if node.returns:
            self.facts.returns[q] = _dotted(node.returns) or ast.unparse(node.returns)
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call) and _dotted(dec.func).rsplit(".", 1)[-1] == "receiver":
                signal = _dotted(dec.args[0]) if dec.args else ""
                sender = next((_dotted(kw.value) for kw in dec.keywords if kw.arg == "sender"), "")
                self.facts.signals.append(SignalFact(q, signal, sender, dec.lineno))
            if isinstance(dec, ast.Call) and _dotted(dec.func).rsplit(".", 1)[-1] == "action":
                methods, detail, path = ["GET"], False, node.name
                for kw in dec.keywords:
                    if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple)):
                        methods = [self._string(item).upper() for item in kw.value.elts]
                    elif kw.arg == "detail" and isinstance(kw.value, ast.Constant):
                        detail = kw.value.value is True
                    elif kw.arg == "url_path":
                        path = self._string(kw.value) or path
                self.actions[q] = (methods, detail, path)
            route_count = len(self.facts.routes)
            self._route_decorator(dec, q, node.name, node.lineno)
            if len(self.facts.routes) == route_count:
                self.visit(dec)
                decorator = _dotted(dec.func) if isinstance(dec, ast.Call) else _dotted(dec)
                if decorator:
                    self.facts.calls.append(CallFact(q, decorator, dec.lineno))
        self.stack.append(node.name)
        self.scope_kinds.append("FUNCTION")
        self.http_name_scopes.append((_http_names(node.body, node.args), False))
        # Runtime decorators execute in the enclosing scope. Route decorators
        # are registration metadata and must not become outbound HTTP calls.
        for stmt in node.body:
            self.visit(stmt)
        self.http_name_scopes.pop()
        self.scope_kinds.pop()
        self.stack.pop()
        # The function route is registered elsewhere; verb evidence travels with
        # the function so _effective_routes can specialize its ANY route.
        for dec in node.decorator_list:
            if (
                isinstance(dec, ast.Call)
                and _dotted(dec.func).rsplit(".", 1)[-1] == "api_view"
                and dec.args
                and isinstance(dec.args[0], (ast.List, ast.Tuple))
            ):
                self.facts.view_actions[q] = [
                    RouteFact(self._string(v).upper(), "", q, node.lineno, "django")
                    for v in dec.args[0].elts
                    if self._string(v)
                ]

    def visit_Return(self, node: ast.Return) -> None:
        ref = self._reference(node.value) if node.value is not None else ""
        if (
            isinstance(node.value, ast.Call)
            and _dotted(node.value.func).rsplit(".", 1)[-1] in CLIENT_FACTORY_HELPERS
        ):
            package = next(
                (kw.value for kw in node.value.keywords if kw.arg in {"swagger_cli", "client"}),
                None,
            )
            if package is None and node.value.args:
                package = node.value.args[0]
            package_ref = _dotted(package) if package is not None else ""
            root = package_ref.split(".")[0]
            if (
                package_ref
                and root in self.facts.import_map
                and root not in self.function_params.get(self._caller(), [])
            ):
                ref = package_ref
                self.facts.factory_returns.append(
                    FactoryReturnFact(self._caller(), ref, node.lineno)
                )
            else:
                ref = "unknown:factory-package"
                self.facts.diagnostics.append(
                    ParseDiagnostic(
                        node.lineno,
                        "factory:dynamic-package",
                        "Client factory package is not a static imported reference.",
                    )
                )
        if isinstance(node.value, ast.Call):
            constructor = _dotted(node.value.func)
            root = constructor.split(".")[0]
            if (
                constructor.endswith((".V1Api", ".V2Api", ".DefaultApi", ".ApiClient"))
                and root in self.facts.import_map
            ):
                self.facts.factory_returns.append(
                    FactoryReturnFact(self._caller(), constructor, node.lineno)
                )
        if ref:
            values = self.facts.returns_inferred.setdefault(self._caller(), [])
            if ref not in values:
                values.append(ref)
        if isinstance(node.value, ast.Name):
            nested = self._qual(node.value.id)
            if any(symbol.qualified == nested for symbol in self.facts.symbols):
                self.facts.calls.append(CallFact(self._caller(), nested, node.lineno))
        self.generic_visit(node)

    # -- FastAPI-style decorators ------------------------------------------
    def _route_decorator(self, dec: ast.expr, qualified: str, fname: str, line: int) -> None:
        if not isinstance(dec, ast.Call):
            return
        dotted = _dotted(dec.func)
        parts = dotted.split(".")
        if len(parts) < 2 or parts[-1] not in HTTP_METHODS | {"route", "api_route"}:
            return
        owner = parts[-2]
        path = (
            self._string(dec.args[0])
            if dec.args
            else next(
                (self._string(kw.value) for kw in dec.keywords if kw.arg in {"path", "rule"}), ""
            )
        )
        prefix = self.router_prefixes.get(owner, "")
        operation_id = fname
        for kw in dec.keywords:
            if kw.arg == "operation_id":
                operation_id = self._string(kw.value) or fname
        methods = [parts[-1].upper()]
        if parts[-1] in {"route", "api_route"}:
            methods = ["GET"]
            for kw in dec.keywords:
                if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple)):
                    methods = [
                        self._string(item).upper() for item in kw.value.elts if self._string(item)
                    ]
        for method in methods:
            self.facts.routes.append(
                RouteFact(
                    method=method,
                    path=join_paths(prefix, path),
                    handler=qualified,
                    line=line,
                    framework=self.frameworks.get(owner, "fastapi"),
                    router=owner,
                    operation_id=operation_id,
                )
            )

    # -- assignments: APIRouter(prefix=...) ----------------------------------
    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            assignment = ast.Assign(targets=[node.target], value=node.value, lineno=node.lineno)
            self.visit_Assign(assignment)

    def _router_urls(self, node: ast.expr) -> str:
        if isinstance(node, ast.Attribute) and node.attr == "urls":
            name = _dotted(node.value)
            if name in self.drf_routers:
                return name
        return ""

    def _visit_pattern(self, node: ast.expr) -> None:
        router = self._router_urls(node)
        if router:
            self.facts.includes.append(
                IncludeFact(self.url_prefixes[-1], router, node.lineno, kind="drf")
            )
            for route in self.drf_routers[router]:
                self.facts.routes.append(
                    RouteFact(
                        route.method,
                        join_paths(self.url_prefixes[-1], route.path),
                        route.handler,
                        node.lineno,
                        "django",
                        route.operation_id,
                    )
                )
        else:
            self.visit(node)

    def _patterns(self, node: ast.expr) -> list[ast.expr] | None:
        if self._router_urls(node):
            return [node]
        if isinstance(node, ast.Name):
            return self.patterns.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self._patterns(node.left), self._patterns(node.right)
            return left + right if left is not None and right is not None else None
        if isinstance(node, (ast.List, ast.Tuple)):
            out: list[ast.expr] = []
            for item in node.elts:
                if isinstance(item, ast.Starred):
                    expanded = self._patterns(item.value)
                    if expanded is None:
                        return None
                    out.extend(expanded)
                else:
                    out.append(item)
            return out
        return None

    def visit_If(self, node: ast.If) -> None:
        before = dict(self.strings)
        self.visit(node.test)
        for stmt in node.body:
            self.visit(stmt)
        left = dict(self.strings)
        self.strings = dict(before)
        for stmt in node.orelse:
            self.visit(stmt)
        right = dict(self.strings)
        for key in left.keys() | right.keys():
            values = list(dict.fromkeys(v for v in (left.get(key, ""), right.get(key, "")) if v))
            if values:
                self.strings[key] = values[-1]
                self.string_alternatives[key] = values
                if not self._caller() and key[0] == "":
                    self.facts.constants[key[1]] = values

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            if isinstance(item.context_expr, ast.Call) and item.optional_vars is not None:
                self.visit_Assign(
                    ast.Assign(
                        targets=[item.optional_vars], value=item.context_expr, lineno=node.lineno
                    )
                )
            else:
                self.visit(item.context_expr)
                if item.optional_vars is not None:
                    self.visit(item.optional_vars)
        for stmt in node.body:
            self.visit(stmt)

    visit_AsyncWith = visit_With

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.op, ast.Add) and (var := _dotted(node.target)):
            prior = self.strings.get((self._caller(), var), "")
            value = self._string(node.value)
            if prior and value:
                self.strings[(self._caller(), var)] = prior + value
                return
        if isinstance(node.target, ast.Name) and isinstance(node.op, ast.Add):
            extra = self._patterns(node.value)
            if extra is not None and node.target.id in self.patterns:
                self.patterns[node.target.id] = self.patterns[node.target.id] + extra
                if node.target.id == "urlpatterns":
                    for item in extra:
                        self._visit_pattern(item)
                return
        self.generic_visit(node)

    def visit_Global(self, node: ast.Global) -> None:
        self.globals.setdefault(self._caller(), set()).update(node.names)

    def _reference(self, node: ast.expr) -> str:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                return "literal:" + node.value
            if node.value is None:
                return "unknown:None"
        params = self.function_params.get(self._caller(), [])
        if isinstance(node, ast.Name) and node.id in params:
            return f"param:{node.id}@{self._caller()}"
        if isinstance(node, (ast.List, ast.Tuple)):
            return "union:" + json.dumps([self._reference(v) for v in node.elts])
        if isinstance(node, ast.Subscript):
            if isinstance(node.slice, ast.Constant):
                key = node.slice.value
                if isinstance(node.value, (ast.List, ast.Tuple)) and isinstance(key, int):
                    try:
                        return self._reference(node.value.elts[key])
                    except IndexError:
                        return "unknown:subscript"
                if isinstance(node.value, ast.Dict):
                    for k, value in zip(node.value.keys, node.value.values):
                        if isinstance(k, ast.Constant) and k.value == key:
                            return self._reference(value)
                    return "unknown:subscript"
                if isinstance(node.value, ast.IfExp):
                    refs = [
                        self._reference(ast.Subscript(value=value, slice=node.slice))
                        for value in (node.value.body, node.value.orelse)
                    ]
                    return "union:" + json.dumps(refs)
                source = self._reference(node.value)
                # Only parameter references have a bracket-based field encoding.
                # Never append brackets to an encoded JSON payload.
                if source.startswith("param:"):
                    return f"{source}[{str(key)}]"
                return source if not source.startswith(("union:", "dict:")) else "unknown:subscript"
            if isinstance(node.value, ast.Dict):
                return "union:" + json.dumps([self._reference(v) for v in node.value.values])
            if isinstance(node.value, ast.Name):
                source = next(
                    (
                        b.source
                        for b in reversed(self.facts.bindings)
                        if b.var == node.value.id and b.caller == self._caller()
                    ),
                    "",
                )
                if source.startswith("dict:"):
                    return "union:" + json.dumps(list(json.loads(source[5:]).values()))
        if isinstance(node, ast.Dict):
            return "dict:" + json.dumps(
                {
                    str(k.value): self._reference(v)
                    for k, v in zip(node.keys, node.values)
                    if isinstance(k, ast.Constant)
                }
            )
        if isinstance(node, ast.IfExp):
            return "union:" + json.dumps([self._reference(node.body), self._reference(node.orelse)])
        if isinstance(node, ast.Call):
            if _dotted(node.func) in {"os.getenv", "os.environ.get", "config", "get_env_var"}:
                return "literal:" + self._string(node)
            if isinstance(node.func, ast.Subscript):
                return self._reference(node.func)
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and self._reference(node.func.value).startswith("param:")
            ):
                ref = f"{self._reference(node.func.value)}[{str(node.args[0].value)}]"
                return (
                    "default:" + json.dumps([ref, self._reference(node.args[1])])
                    if len(node.args) > 1
                    else ref
                )
            return "call:" + _dotted(node.func) if _dotted(node.func) else ""
        return _dotted(node)

    def _route_binding(self, name: str) -> str | _RouteHandler | _FastAPIRouter | None:
        for depth in range(len(self.stack), -1, -1):
            key = (".".join(self.stack[:depth]), name)
            if key in self.route_bindings:
                return self.route_bindings[key]
        return self.module_handlers.get(name) if self.stack else None

    def _fastapi_router(self, value: ast.expr) -> _FastAPIRouter | None:
        if isinstance(value, ast.Name):
            binding = self._route_binding(value.id)
            if isinstance(binding, _FastAPIRouter) and binding.has_builtin_router:
                return binding
        if not isinstance(value, ast.Call):
            return None
        name, dot, tail = _dotted(value.func).partition(".")
        imported = self._route_binding(name)
        if not isinstance(imported, str):
            return None
        constructor = imported + dot + tail
        if constructor in {"fastapi.FastAPI", "fastapi.applications.FastAPI"}:
            return _FastAPIRouter("", has_builtin_router=True)
        if constructor not in {
            "fastapi.APIRouter",
            "fastapi.routing.APIRouter",
        }:
            return None
        if any(kw.arg is None for kw in value.keywords):
            return _FastAPIRouter(None)
        prefix = next((kw.value for kw in value.keywords if kw.arg == "prefix"), None)
        if prefix is None:
            return _FastAPIRouter("")
        if isinstance(prefix, ast.Constant) and isinstance(prefix.value, str):
            return _FastAPIRouter(prefix.value)
        return _FastAPIRouter(None)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if (
            node.attr == "router"
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and isinstance(node.value, ast.Name)
        ):
            name = node.value.id
            app = self._route_binding(name)
            if isinstance(app, _FastAPIRouter):
                # An attribute write also replaces the router seen through aliases.
                app.has_builtin_router = False
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.route_bindings[self._caller(), node.id] = None

    @contextmanager
    def _local_route_names(self, names: set[str]) -> Iterator[None]:
        scope = self._caller()
        targets = {(scope, name) for name in names}
        saved = {key: self.route_bindings[key] for key in targets if key in self.route_bindings}
        try:
            yield
        finally:
            for key in targets:
                self.route_bindings.pop(key, None)
            self.route_bindings.update(saved)

    def _comprehension(
        self, node: ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp
    ) -> None:
        names = {
            name.id
            for gen in node.generators
            for name in ast.walk(gen.target)
            if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)
        }
        with self._local_route_names(names):
            for gen in node.generators:
                self.visit(gen.iter)
                self.visit(gen.target)
                for condition in gen.ifs:
                    self.visit(condition)
            if isinstance(node, ast.DictComp):
                self.visit(node.key)
                self.visit(node.value)
            else:
                self.visit(node.elt)

    visit_ListComp = visit_SetComp = visit_GeneratorExp = visit_DictComp = _comprehension

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.visit(node.args)  # Defaults are evaluated in the enclosing scope.
        names = {arg.arg for arg in ast.iter_child_nodes(node.args) if isinstance(arg, ast.arg)}
        with self._local_route_names(names):
            for name in names:
                self.route_bindings[self._caller(), name] = None
            self.visit(node.body)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.route_bindings[self._caller(), node.name] = None
        self.generic_visit(node)
        if node.name:  # Python clears the exception target after the handler.
            self.route_bindings[self._caller(), node.name] = None

    def visit_Assign(self, node: ast.Assign) -> None:
        router = self._fastapi_router(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.route_bindings[self._caller(), target.id] = router
        if any(
            isinstance(t, ast.Subscript) and _str_const(t.slice) == "DJANGO_SETTINGS_MODULE"
            for t in node.targets
        ):
            if value := _str_const(node.value):
                self.facts.constants.setdefault("__django_settings_module__", []).append(value)
        patterns = self._patterns(node.value)
        if patterns is not None and all(isinstance(t, ast.Name) for t in node.targets):
            for target in node.targets:
                assert isinstance(target, ast.Name)
                self.patterns[target.id] = patterns
            if any(isinstance(t, ast.Name) and t.id == "urlpatterns" for t in node.targets):
                for item in patterns:
                    self._visit_pattern(item)
            if any(isinstance(t, ast.Name) and t.id == "urlpatterns" for t in node.targets) or any(
                isinstance(item, ast.Call)
                and _dotted(item.func).rsplit(".", 1)[-1] in {"path", "re_path", "url"}
                for item in patterns
            ):
                return
        base = self._http_client_base(node.value)
        is_mapping = isinstance(node.value, (ast.Dict, ast.DictComp)) or (
            isinstance(node.value, ast.Call)
            and self._import_origin(_dotted(node.value.func)) in {"dict", "builtins.dict"}
        )
        for target in node.targets:
            if isinstance(target, (ast.Name, ast.Attribute)):
                var = _dotted(target)
                scope = self._caller()
                if var.startswith(("self.", "cls.")):
                    scope = scope.rpartition(".")[0]
                elif var in self.globals.get(scope, ()):
                    scope = ""
                key = (scope, var)
                self.http_bases.pop(key, None)
                self.mapping_receivers.discard(key)
                if base is not None:
                    self.http_bases[key] = base
                if is_mapping:
                    self.mapping_receivers.add(key)
                literal = self._string(node.value)
                if literal:
                    self.strings[(self._caller(), _dotted(target))] = literal
                    if not self._caller():
                        self.facts.constants[_dotted(target)] = [literal]
                    self.string_alternatives.pop((self._caller(), _dotted(target)), None)
        if not isinstance(node.value, ast.Call):
            for target in node.targets:
                ref = self._reference(node.value)
                var = _dotted(target)
                if ref and var:
                    scope = "" if var in self.globals.get(self._caller(), set()) else self._caller()
                    if var.startswith(("self.", "cls.")):
                        scope = scope.rsplit(".", 1)[0]
                    self.facts.bindings.append(BindingFact(var, ref, scope, node.lineno))
        if isinstance(node.value, ast.Call):
            dotted = _dotted(node.value.func)
            if dotted.rsplit(".", 1)[-1] in CLIENT_FACTORY_HELPERS:
                package = next(
                    (kw.value for kw in node.value.keywords if kw.arg in {"swagger_cli", "client"}),
                    None,
                )
                if package is None and node.value.args:
                    package = node.value.args[0]
                if package is not None:
                    dotted = _dotted(package) or dotted
            root, dot, tail = dotted.partition(".")
            origin = self.facts.import_map.get(root, root) + dot + tail
            provider = sdk_provider(
                origin, self._string(node.value.args[0]) if node.value.args else ""
            )
            if provider:
                dotted = "sdk:" + provider
            elif (
                "." in dotted
                and dotted.rsplit(".", 1)[-1][:1].islower()
                and not re.match(r"get.*[Aa]pi", dotted.rsplit(".", 1)[-1])
            ):
                dotted = "call:" + dotted
            source = self._reference(node.value)
            if source.startswith(("param:", "default:", "literal:")):
                dotted = source
            for t in node.targets:
                if isinstance(t, ast.Name) and dotted:
                    self.facts.bindings.append(
                        BindingFact(
                            t.id,
                            dotted,
                            ""
                            if t.id in self.globals.get(self._caller(), set())
                            else self._caller(),
                            node.lineno,
                        )
                    )
                elif isinstance(t, ast.Attribute) and dotted:
                    target_ref = _dotted(t)
                    if target_ref.startswith(("self.", "cls.")):
                        cls = next(
                            (
                                name
                                for name, kind in zip(self.stack, self.scope_kinds)
                                if kind == "CLASS"
                            ),
                            "",
                        )
                        if cls:
                            self.facts.bindings.append(
                                BindingFact(target_ref, dotted, cls, node.lineno)
                            )
            leaf = dotted.rsplit(".", 1)[-1]
            if leaf in {
                "DefaultRouter",
                "SimpleRouter",
                "BulkRouter",
                "NestedSimpleRouter",
                "NestedDefaultRouter",
            }:
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        self.drf_routers[t.id] = []
                        if leaf.startswith("Nested") and len(node.value.args) > 1:
                            parent = self._string(node.value.args[1])
                            lookup = next(
                                (
                                    self._string(kw.value)
                                    for kw in node.value.keywords
                                    if kw.arg == "lookup"
                                ),
                                "parent",
                            )
                            parent_router = _dotted(node.value.args[0])
                            outer = self.drf_parent_prefixes.get(parent_router, "")
                            self.drf_parent_prefixes[t.id] = join_paths(
                                outer, parent + "/{" + lookup + "_pk}"
                            )
            for t in node.targets:
                if isinstance(t, ast.Name):
                    if leaf in {"Flask", "Blueprint"}:
                        self.frameworks[t.id] = "flask"
                    elif leaf in {"RouteTableDef", "Application"}:
                        self.frameworks[t.id] = "aiohttp"
            if dotted.endswith("APIRouter") or dotted.endswith("FastAPI"):
                prefix = ""
                for kw in node.value.keywords:
                    if kw.arg == "prefix":
                        prefix = self._string(kw.value)
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        self.router_prefixes[t.id] = prefix
        self.visit(node.value)
        for target in node.targets:
            # Direct assignments were bound above. Nested targets can shadow a known app.
            if not isinstance(target, ast.Name):
                self.visit(target)

    # -- calls ---------------------------------------------------------------
    def visit_Call(self, node: ast.Call) -> None:
        if (
            _dotted(node.func).endswith("environ.setdefault")
            and len(node.args) >= 2
            and _str_const(node.args[0]) == "DJANGO_SETTINGS_MODULE"
        ):
            if value := _str_const(node.args[1]):
                self.facts.constants.setdefault("__django_settings_module__", []).append(value)
        dotted = _dotted(node.func)
        caller = self._caller()
        if dotted.endswith((".extend", ".append")) and node.args:
            name, method = dotted.rsplit(".", 1)
            if name in self.patterns:
                extra = self._patterns(node.args[0]) if method == "extend" else [node.args[0]]
                if extra is not None:
                    self.patterns[name] = self.patterns[name] + extra
                    if name == "urlpatterns":
                        for item in extra:
                            self._visit_pattern(item)
                    return
        if (
            dotted == "getattr"
            and len(node.args) >= 2
            and _dotted(node.args[0]) in {"self", "cls"}
            and isinstance(node.args[1], ast.JoinedStr)
        ):
            values = node.args[1].values
            if (
                values
                and isinstance(values[0], ast.Constant)
                and isinstance(values[0].value, str)
                and values[0].value
            ):
                self.dynamic_members.append((caller, values[0].value, node.lineno))
        if dotted:
            callable_args: list[tuple[int, str]] = []
            for i, arg in enumerate(node.args):
                if isinstance(arg, (ast.Attribute, ast.Name)):
                    ref = _dotted(arg)
                    if ref and ref != dotted:
                        callable_args.append((i, ref))
                elif (
                    isinstance(arg, ast.Lambda)
                    and isinstance(arg.body, ast.Call)
                    and isinstance(arg.body.func, ast.Name)
                ):
                    # lambda: fn(...) — an invoked parameter in disguise;
                    # record it as a callable ref to that parameter.
                    callable_args.append((i, arg.body.func.id))
            self.facts.calls.append(
                CallFact(
                    caller,
                    dotted,
                    node.lineno,
                    _first_str_arg(node),
                    callable_args,
                    {
                        **{str(i): self._string(arg) for i, arg in enumerate(node.args)},
                        **{
                            kw.arg: self._string(kw.value)
                            for kw in node.keywords
                            if kw.arg is not None
                        },
                    },
                    [(i, self._reference(a)) for i, a in enumerate(node.args) if self._reference(a)]
                    + [
                        (kw.arg or "**", self._reference(kw.value))
                        for kw in node.keywords
                        if self._reference(kw.value)
                    ],
                    argument_count=len(node.args) + len(node.keywords),
                )
            )
        canonical = self.facts.import_map.get(dotted.split(".")[0], dotted.split(".")[0]) + (
            "." + dotted.split(".", 1)[1] if "." in dotted else ""
        )
        handoffs: list[tuple[ast.expr, str]] = []
        if canonical in {"threading.Thread", "multiprocessing.Process", "threading.Timer"}:
            handoffs.extend(
                (kw.value, "call:thread-target")
                for kw in node.keywords
                if kw.arg in {"target", "function"}
            )
            if canonical == "threading.Timer" and len(node.args) > 1:
                handoffs.append((node.args[1], "call:thread-target"))
        if dotted.endswith((".submit", ".map")) and node.args:
            handoffs.append((node.args[0], "call:executor"))
        if (
            canonical
            in {"functools.partial", "transaction.on_commit", "django.db.transaction.on_commit"}
            and node.args
        ):
            handoffs.append((node.args[0], "call:callable-arg"))
        if (
            canonical in {"asyncio.create_task", "asyncio.ensure_future"}
            and node.args
            and isinstance(node.args[0], ast.Call)
        ):
            if task := _dotted(node.args[0].func):
                self.facts.calls.append(
                    CallFact(caller, task, node.lineno, rule="call:callable-arg")
                )
        if dotted.endswith(".run_in_executor") and len(node.args) > 1:
            handoffs.append((node.args[1], "call:callable-arg"))
        if dotted.endswith((".delay", ".apply_async", ".s", ".si")):
            self.facts.calls.append(
                CallFact(caller, dotted.rsplit(".", 1)[0], node.lineno, rule="call:celery-async")
            )
        for target, rule in handoffs:
            if ref := _dotted(target):
                self.facts.calls.append(CallFact(caller, ref, node.lineno, rule=rule))
        if dotted.endswith(".connect") and node.args:
            sender = next((_dotted(kw.value) for kw in node.keywords if kw.arg == "sender"), "")
            self.facts.signals.append(
                SignalFact(_dotted(node.args[0]), dotted.rsplit(".", 1)[0], sender, node.lineno)
            )
        self._drf_registration(node, dotted)
        self._registered_route(node, dotted)
        self._django_route(node, dotted)
        self._include_router(node, dotted)
        before_http = len(self.facts.http_calls)
        direct_import = self._http_name(dotted) if isinstance(node.func, ast.Name) else ""
        self._http_call(node, dotted, caller, direct_import)
        if len(self.facts.http_calls) > before_http:
            http = self.facts.http_calls[-1]
            request = (direct_import or dotted).rsplit(".", 1)[-1] == "request"
            position = 1 if request else 0
            url_node = next(
                (kw.value for kw in node.keywords if kw.arg == "url"),
                node.args[position] if len(node.args) > position else None,
            )
            if isinstance(url_node, ast.Name):
                for variant in self.string_alternatives.get((caller, url_node.id), []):
                    if variant != http.url:
                        self.facts.http_calls.append(replace(http, url=variant))
            params = next((sym.params for sym in self.facts.symbols if sym.qualified == caller), [])
            if isinstance(url_node, ast.Name) and url_node.id in params and not http.url:
                http.url_param = url_node.id
            method_node = next(
                (kw.value for kw in node.keywords if kw.arg == "method"),
                node.args[0] if request and node.args else None,
            )
            if isinstance(method_node, ast.Name) and method_node.id in params and not http.method:
                http.method_param = method_node.id
        inline = self._inline_include(node, dotted)
        if inline is not None:
            pattern, elts = inline
            self.url_prefixes.append(join_paths(self.url_prefixes[-1], pattern))
            for elt in elts:
                self._visit_pattern(elt)
            self.url_prefixes.pop()
            return
        self.generic_visit(node)

    def _inline_include(self, node: ast.Call, dotted: str) -> tuple[str, list[ast.expr]] | None:
        """path("api/", include([...])): routes inside the literal list."""
        if dotted.rsplit(".", 1)[-1] not in ("path", "re_path", "url"):
            return None
        if len(node.args) < 2:
            return None
        view = node.args[1]
        if not (isinstance(view, ast.Call) and _dotted(view.func).endswith("include")):
            return None
        if not view.args:
            return None
        target = view.args[0]
        if (
            isinstance(target, ast.Tuple)
            and target.elts
            and isinstance(target.elts[0], (ast.Name, ast.List, ast.BinOp))
        ):
            target = target.elts[0]
        patterns = self._patterns(target)
        if patterns is None:
            return None
        return self._string(node.args[0]), patterns

    def _include_router(self, node: ast.Call, dotted: str) -> None:
        if not dotted.endswith("include_router"):
            return
        kwargs = {kw.arg: kw.value for kw in node.keywords}
        target = node.args[0] if node.args else kwargs.get("router")
        if target is None or not (child := _dotted(target)):
            return
        prefix: str | None = ""
        if "prefix" in kwargs:
            expr = kwargs["prefix"]
            if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
                prefix = expr.value
            else:
                resolved = self._string(expr)
                # _string also supplies symbolic URL templates for outbound calls.
                prefix = resolved if resolved and "{" not in resolved else None
        elif None in kwargs:
            prefix = None
        owner = dotted.rsplit(".", 1)[0]
        router = self._route_binding(owner)
        if isinstance(router, _FastAPIRouter) and prefix is not None:
            prefix = join_paths(router.prefix, prefix) if router.prefix is not None else None
        self.facts.includes.append(
            IncludeFact(prefix, child, node.lineno, kind="fastapi", router=owner)
        )

    def _drf_registration(self, node: ast.Call, dotted: str) -> None:
        owner, _, method = dotted.rpartition(".")
        if method != "register" or owner not in self.drf_routers or len(node.args) < 2:
            return
        prefix, handler = self._string(node.args[0]), _dotted(node.args[1])
        if owner in self.drf_parent_prefixes:
            prefix = join_paths(self.drf_parent_prefixes[owner], prefix)
        if not prefix or not handler:
            return
        self.facts.router_registrations.append(
            RouterRegistrationFact(owner, prefix, handler, node.lineno)
        )
        standard = {
            "list": ("GET", ""),
            "create": ("POST", ""),
            "retrieve": ("GET", "{pk}"),
            "update": ("PUT", "{pk}"),
            "partial_update": ("PATCH", "{pk}"),
            "destroy": ("DELETE", "{pk}"),
        }
        for symbol in self.facts.symbols:
            if symbol.qualified.rpartition(".")[0] != handler:
                continue
            if symbol.name in standard:
                verb, suffix = standard[symbol.name]
                self.drf_routers[owner].append(
                    RouteFact(
                        verb,
                        join_paths(prefix, suffix),
                        symbol.qualified,
                        node.lineno,
                        "django",
                        symbol.name,
                    )
                )
            elif symbol.qualified in self.actions:
                methods, detail, action_path = self.actions[symbol.qualified]
                path = join_paths(prefix, join_paths("{pk}" if detail else "", action_path))
                for verb in methods:
                    self.drf_routers[owner].append(
                        RouteFact(verb, path, symbol.qualified, node.lineno, "django", symbol.name)
                    )

    def _registered_route(self, node: ast.Call, dotted: str) -> None:
        leaf = dotted.rsplit(".", 1)[-1]
        if leaf == "add_api_route":
            self._fastapi_registration(node)
        elif leaf == "add_url_rule" and node.args:
            handler = next((_dotted(kw.value) for kw in node.keywords if kw.arg == "view_func"), "")
            if not handler and len(node.args) > 2:
                handler = _dotted(node.args[2])
            methods = ["GET"]
            for kw in node.keywords:
                if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple)):
                    methods = [self._string(item).upper() for item in kw.value.elts]
            for method in methods:
                if handler:
                    self.facts.routes.append(
                        RouteFact(method, self._string(node.args[0]), handler, node.lineno, "flask")
                    )
        elif leaf.startswith("add_") and leaf[4:] in HTTP_METHODS and len(node.args) > 1:
            handler = _dotted(node.args[1])
            if handler:
                self.facts.routes.append(
                    RouteFact(
                        leaf[4:].upper(),
                        self._string(node.args[0]),
                        handler,
                        node.lineno,
                        "aiohttp",
                    )
                )

    def _fastapi_registration(self, node: ast.Call) -> None:
        if not isinstance(node.func, ast.Attribute):
            return
        receiver = node.func.value
        if isinstance(receiver, ast.Name):
            owner = receiver.id
        elif (
            isinstance(receiver, ast.Attribute)
            and receiver.attr == "router"
            and isinstance(receiver.value, ast.Name)
        ):
            owner = receiver.value.id
        else:
            return
        router = self._route_binding(owner)
        if not isinstance(router, _FastAPIRouter) or router.prefix is None or len(node.args) > 2:
            return
        if isinstance(receiver, ast.Attribute) and not router.has_builtin_router:
            return
        kwargs = {kw.arg: kw.value for kw in node.keywords}
        if (
            None in kwargs
            or (node.args and "path" in kwargs)
            or (len(node.args) == 2 and "endpoint" in kwargs)
        ):
            return
        path = node.args[0] if node.args else kwargs.get("path")
        endpoint = node.args[1] if len(node.args) == 2 else kwargs.get("endpoint")
        if (
            not isinstance(path, ast.Constant)
            or not isinstance(path.value, str)
            or (path.value and not path.value.startswith("/"))
            or endpoint is None
        ):
            return
        # Calls, subscripts and other computed handlers cannot identify a definition.
        root = endpoint
        while isinstance(root, ast.Attribute):
            root = root.value
        if not isinstance(root, ast.Name):
            return
        binding = self._route_binding(root.id)
        if isinstance(binding, _RouteHandler) and isinstance(endpoint, ast.Name):
            handler = binding.qualified
        elif isinstance(binding, str):
            handler = binding + _dotted(endpoint)[len(root.id) :]
        else:
            return
        methods = ["GET"]
        explicit = kwargs.get("methods")
        if explicit is not None and not (
            isinstance(explicit, ast.Constant) and explicit.value is None
        ):
            if not isinstance(explicit, (ast.List, ast.Tuple, ast.Set)):
                return
            methods = []
            for element in explicit.elts:
                if not isinstance(element, ast.Constant) or not isinstance(element.value, str):
                    return
                methods.append(element.value.upper())
        operation_id = handler.rsplit(".", 1)[-1]
        operation = kwargs.get("operation_id")
        if operation is not None:
            operation_id = (
                operation.value
                if isinstance(operation, ast.Constant) and isinstance(operation.value, str)
                else ""
            )
        for method in dict.fromkeys(methods):
            self.facts.routes.append(
                RouteFact(
                    method,
                    join_paths(router.prefix, path.value),
                    handler,
                    node.lineno,
                    "fastapi",
                    router=owner,
                    operation_id=operation_id,
                )
            )

    def _django_route(self, node: ast.Call, dotted: str) -> None:
        leaf = dotted.rsplit(".", 1)[-1]
        if leaf not in ("path", "re_path", "url"):
            return
        if len(node.args) < 2:
            return
        pattern = self._string(node.args[0])
        view = node.args[1]
        if isinstance(view, ast.Call) and _dotted(view.func).endswith("include"):
            # include("app.urls") mounts another module's routes under
            # this pattern; include([...]) is expanded by visit_Call.
            if view.args:
                target_node = view.args[0]
                if isinstance(target_node, ast.Tuple) and target_node.elts:
                    target_node = target_node.elts[0]
                if self._patterns(target_node) is not None:
                    return
                target = _dotted(target_node)
                if target.endswith(".urls"):
                    self.facts.includes.append(
                        IncludeFact(
                            join_paths(self.url_prefixes[-1], pattern),
                            target[:-5],
                            node.lineno,
                            kind="drf",
                        )
                    )
                if target.endswith(".urls") and target[:-5] in self.drf_routers:
                    for route in self.drf_routers[target[:-5]]:
                        self.facts.routes.append(
                            RouteFact(
                                route.method,
                                join_paths(join_paths(self.url_prefixes[-1], pattern), route.path),
                                route.handler,
                                node.lineno,
                                "django",
                                route.operation_id,
                            )
                        )
                    return
                module = self._string(target_node) or _dotted(target_node)
                head, sep, tail = module.partition(".")
                imported = self.facts.import_map.get(head, head)
                module = imported + (sep + tail if sep else "")
                symbol = ""
                # Imported symbols may name a list rather than a URL module.
                # The indexer only uses this split when the module exists.
                if not isinstance(target_node, ast.Constant) and not module.endswith(".urls"):
                    module, _, symbol = module.rpartition(".")
                if module:
                    self.facts.includes.append(
                        IncludeFact(
                            prefix=join_paths(self.url_prefixes[-1], pattern),
                            module=module,
                            line=node.lineno,
                            symbol=symbol,
                        )
                    )
            return
        while (
            isinstance(view, ast.Call) and not _dotted(view.func).endswith("as_view") and view.args
        ):
            view = view.args[0]
        handler = _dotted(view)
        if isinstance(view, ast.Call) and isinstance(view.func, ast.Attribute):
            # View.as_view() in source is a Call, not a bare Attribute.
            if view.func.attr == "as_view":
                handler = _dotted(view.func.value)
                if view.args and isinstance(view.args[0], ast.Dict):
                    for key, value in zip(view.args[0].keys, view.args[0].values):
                        method, action = self._string(key), self._string(value)
                        if method and action:
                            self.facts.routes.append(
                                RouteFact(
                                    method.upper(),
                                    join_paths(self.url_prefixes[-1], pattern),
                                    f"{handler}.{action}",
                                    node.lineno,
                                    "django",
                                    action,
                                )
                            )
                    return
        elif isinstance(view, ast.Attribute) and view.attr == "as_view":
            handler = _dotted(view.value)
        if not handler:
            return
        view_name = handler.rsplit(".", 1)[-1]
        # Django views answer any method; record common verbs as ANY->GET
        # plus note. Keep one endpoint per pattern with method ANY mapped
        # to GET is lossy, so store method ANY as-is.
        self.facts.routes.append(
            RouteFact(
                method="ANY",
                path=join_paths(self.url_prefixes[-1], pattern),
                handler=handler,
                line=node.lineno,
                framework="django",
                operation_id=view_name,
                catch_all=bool(re.search(r"<path:|\.\*|\.\+", pattern)),
            )
        )

    def _http_call(self, node: ast.Call, dotted: str, caller: str, direct_import: str) -> None:
        if not caller:
            # At module scope a URL-shaped key or a method name alone is weak
            # evidence. Require a visible, unshadowed verb or module import.
            name, _, verb = dotted.partition(".")
            origin = self._http_name(name)
            if (
                len(self.http_name_scopes) != 1
                or origin != self.facts.import_map.get(name)
                or not (origin in _HTTP_MODULES and verb in HTTP_METHODS or "." in direct_import)
            ):
                return
            caller = _MODULE
        inline_base = None
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call):
            inline_base = self._http_client_base(node.func.value)
            if inline_base is not None:
                dotted = _dotted(node.func.value.func) + "." + node.func.attr
        if not dotted:
            return
        parts = dotted.split(".")
        root = parts[0]
        leaf = parts[-1]
        # SDK dependencies stay visible without pretending operation arguments are URLs.
        receiver = dotted.rsplit(".", 1)[0] if "." in dotted else ""
        root = self.facts.import_map.get(root, root)
        if "." in direct_import:
            root, leaf = direct_import.split(".")
        if leaf == "get" and receiver and self._http_name(receiver) == "dict":
            return
        bound = next(
            (
                b.source
                for b in reversed(self.facts.bindings)
                if b.var == receiver and b.caller in {caller, caller.rsplit(".", 1)[0], ""}
            ),
            "",
        )
        provider = sdk_provider(bound) or sdk_provider(root)
        if provider:
            self.facts.http_calls.append(
                HttpFact(caller, node.lineno, via="sdk", call_name=dotted, provider=provider)
            )
            return
        # Swagger-codegen style: self.api_client.call_api("/path", "GET", ...)
        # inside a generated API class method. Emit the operation directly
        # from the method so the handler closure can reach it.
        if leaf == "call_api" and len(node.args) >= 2:
            path = self._string(node.args[0])
            method = self._string(node.args[1]).upper()
            if path.startswith("/"):
                self.facts.http_calls.append(
                    HttpFact(caller, node.lineno, method, path, "generated-source", caller)
                )
                return
        url = next((self._string(kw.value) for kw in node.keywords if kw.arg == "url"), "") or (
            self._string(node.args[0]) if node.args else ""
        )
        base = inline_base
        if isinstance(node.func, ast.Attribute) and not isinstance(node.func.value, ast.Call):
            for scope in (caller, caller.rpartition(".")[0], ""):
                key = (scope, receiver)
                if key in self.mapping_receivers:
                    return
                if key in self.http_bases:
                    base = self.http_bases[key]
                    break
        if isinstance(node.func, ast.Attribute):
            root = root.partition(".")[0]
        if (root in CLIENT_ROOTS or base is not None) and leaf in HTTP_METHODS:
            method = "" if leaf == "request" else leaf.upper()
            for kw in node.keywords:
                if kw.arg == "url":
                    url = self._string(kw.value)
            if leaf == "request":
                method = self._string(node.args[0]).upper() if node.args else ""
                if len(node.args) > 1:
                    url = self._string(node.args[1])
                for kw in node.keywords:
                    if kw.arg == "method":
                        method = self._string(kw.value).upper()
            if (
                base
                and url
                and not url.lower().startswith(("http://", "https://", "{"))
                and not re.search(r"\s", url)
            ):
                url = base.rstrip("/") + "/" + url.lstrip("/")
            if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
                method = ""
            if (
                url
                and not url_shaped(url)
                and not re.fullmatch(r"\{(?:env|setting|attr):[^}]+\}", url)
            ):
                self.facts.suppressed_calls += 1
                self.facts.diagnostics.append(
                    ParseDiagnostic(node.lineno, "Suppressed", "suppressed: non-url literal")
                )
                return
            self.facts.http_calls.append(
                HttpFact(
                    caller,
                    node.lineno,
                    method,
                    url,
                    root if root in CLIENT_ROOTS else "http-client",
                    dotted,
                    column=node.col_offset + 1,
                )
            )
            return
        # Instance clients: client.get/post(...), self.http.get(...)
        if leaf in HTTP_METHODS and len(parts) >= 2 and url.startswith(("http", "/")):
            self.facts.http_calls.append(
                HttpFact(
                    caller,
                    node.lineno,
                    leaf.upper(),
                    url,
                    "http-client",
                    dotted,
                    column=node.col_offset + 1,
                )
            )
            return
        # Package evidence is resolved at index time. Name-only guesses become
        # coverage diagnostics, never ExternalApi identities.
        if len(parts) >= 2 and any(token in parts[-2].lower() for token in ("client", "_api")):
            self.facts.suppressed_calls += 1
            if (
                sum(d.category == "untyped-client" for d in self.facts.diagnostics)
                < MAX_DIAGNOSTICS_PER_FILE
            ):
                self.facts.diagnostics.append(
                    ParseDiagnostic(
                        node.lineno, "untyped-client", "untyped client receivers: " + dotted
                    )
                )

    def _string(self, node: ast.expr | None) -> str:
        if isinstance(node, ast.JoinedStr):
            return "".join(
                str(v.value)
                if isinstance(v, ast.Constant)
                else self._string(v.value) or "{var}"
                if isinstance(v, ast.FormattedValue)
                else "{var}"
                for v in node.values
            )
        if isinstance(node, ast.Attribute):
            dotted = _dotted(node)
            root = dotted.split(".", 1)[0]
            canonical = self.facts.import_map.get(root, root)
            if dotted.startswith("settings.") or canonical.endswith(".settings"):
                return "{setting:" + node.attr + "}"
            if node.attr.isupper() and root in self.facts.import_map:
                return "{setting:" + canonical + "." + node.attr + "}"
            if dotted.startswith(("self.", "cls.")):
                return self.strings.get((self._caller(), dotted), "{attr:" + dotted + "}")
        if isinstance(node, ast.Subscript) and _dotted(node.value) == "os.environ":
            key = _str_const(node.slice)
            return "{env:" + key + "}" if key else ""
        if isinstance(node, ast.Call):
            dotted = _dotted(node.func)
            head, dot, tail = dotted.partition(".")
            dotted = self.facts.import_map.get(head, head) + dot + tail
            if (
                dotted
                in {"os.environ.get", "os.getenv", "get_env_var", "config", "decouple.config"}
                and node.args
            ):
                key = _str_const(node.args[0])
                return "{env:" + key + "}" if key else ""
            if dotted in {"str", "int"}:
                return "{var}"
            if dotted.rsplit(".", 1)[-1] == "urljoin" or dotted == "posixpath.join":
                parts = [self._string(a) for a in node.args]
                if not all(parts) or not parts:
                    return ""
                if dotted == "posixpath.join":
                    return posixpath.join(*parts)
                if len(parts) != 2:
                    return ""
                if parts[0].startswith(("http://", "https://")):
                    return urljoin(parts[0], parts[1])
                # Symbolic bases preserve ownership while the second argument
                # supplies the path; an absolute replacement URL owns itself.
                if parts[1].startswith(("http://", "https://")):
                    return parts[1]
                return parts[0].rstrip("/") + "/" + parts[1].lstrip("/")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            template = self._string(node.left)
            return re.sub(r"%[sdr]", "{var}", template)
        if isinstance(node, ast.Name):
            value = self.strings.get((self._caller(), node.id), self.strings.get(("", node.id), ""))
            if value:
                return value
            imported = self.facts.import_map.get(node.id, "")
            return (
                "{setting:" + imported + "}"
                if imported and imported.rsplit(".", 1)[-1].isupper()
                else ""
            )
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self._string(node.left), self._string(node.right)
            return left + right if left and right else ""
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "format":
                template = self._string(node.func.value)
                if template:
                    args = [self._string(arg) or "{var}" for arg in node.args]
                    kwargs = {
                        kw.arg: self._string(kw.value) or "{var}"
                        for kw in node.keywords
                        if kw.arg is not None
                    }
                    try:
                        return template.format(*args, **kwargs)
                    except (ValueError, KeyError, IndexError):
                        return ""
        return _str_const(node)

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            self.facts.imports.append(a.name)
            name = a.asname or a.name.split(".")[0]
            imported = a.name if a.asname else name
            self.facts.import_map[name] = imported
            self.route_bindings[self._caller(), name] = imported

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        if node.level:
            components = self.facts.package.split(".") if self.facts.package else []
            module = ".".join(
                components[: len(components) - node.level + 1] + ([module] if module else [])
            )
        if module:
            self.facts.imports.append(module)
        for alias in node.names:
            name = alias.asname or alias.name
            imported = ".".join(filter(None, [module, alias.name]))
            self.facts.import_map[name] = imported
            self.route_bindings[self._caller(), name] = imported


def parse_python(path: str, text: str) -> FileFacts:
    facts = FileFacts(
        path=path, language="python", package=".".join(path.replace("\\", "/").split("/")[:-1])
    )
    try:
        with _PARSE_LOCK, warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            tree = ast.parse(text, filename=path)
    except SyntaxError as exc:
        facts.diagnostics.append(
            ParseDiagnostic(
                line=exc.lineno or 0,
                category="SyntaxError",
                message=exc.msg or str(exc),
            )
        )
        return facts
    for w in caught:
        if _is_invalid_escape(str(w.message)):
            if len(facts.diagnostics) < MAX_DIAGNOSTICS_PER_FILE:
                facts.diagnostics.append(
                    ParseDiagnostic(
                        line=w.lineno or 0,
                        category=w.category.__name__,
                        message=_normalize_escape_message(str(w.message)),
                    )
                )
            else:
                facts.diagnostics_truncated += 1
        else:
            warnings.warn_explicit(w.message, w.category, w.filename, w.lineno)
    visitor = _Visitor(facts)
    visitor.visit(tree)
    if any(h.caller == _MODULE for h in facts.http_calls):
        facts.symbols.append(SymFact(_MODULE, _MODULE, "FUNCTION", 1, len(text.splitlines())))
    standard_actions = {
        "list": ("GET", ""),
        "create": ("POST", ""),
        "retrieve": ("GET", "{pk}"),
        "update": ("PUT", "{pk}"),
        "partial_update": ("PATCH", "{pk}"),
        "destroy": ("DELETE", "{pk}"),
    }
    for symbol in facts.symbols:
        if symbol.kind != "METHOD":
            continue
        viewset = symbol.qualified.rpartition(".")[0]
        methods: list[str] = []
        route_path = ""
        if symbol.qualified in visitor.actions:
            methods, detail, action_path = visitor.actions[symbol.qualified]
            route_path = join_paths("{pk}" if detail else "", action_path)
        elif symbol.name in standard_actions:
            method, suffix = standard_actions[symbol.name]
            methods, route_path = [method], join_paths("", suffix)
        for method in methods:
            facts.view_actions.setdefault(viewset, []).append(
                RouteFact(
                    method, route_path, symbol.qualified, symbol.line_start, "django", symbol.name
                )
            )
    for name, patterns in visitor.patterns.items():
        if name == "urlpatterns":
            continue
        start = len(facts.routes)
        for pattern in patterns:
            visitor.visit(pattern)
        facts.pattern_routes[name] = facts.routes[start:]
        del facts.routes[start:]
    return facts
