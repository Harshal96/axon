"""Bounded, read-only JS value resolution for GraphQL clients.

Only files in the index can supply a module. No project code, module loader,
compiler plugins or environment configuration are executed.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from tree_sitter import Node

from axon.v1.facts import FileFacts
from axon.v1.graphql_inputs import DocumentSource
from axon.v1.js_axios import AxiosCalls
from axon.v1.js_bindings import (
    FUNCTION_NODES,
    arguments,
    field,
    literal,
    member,
    source,
    unwrap,
)
from axon.v1.js_modules import find_module, runtime_exports
from axon.v1.parse_javascript import _parse_source, _Symbols

# Don't parse an entire frontend a second time. Imported values, including
# wrapper callers, are loaded on demand, even without one of these markers.
_CANDIDATE = re.compile(rb"@apollo/client|[.]\s*(?:query|mutate|post)\b|\b(?:axios|fetch)\b")
_JSONC = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.S)


def _read(root: Path, path: str) -> bytes:
    try:
        target = (root / path).resolve()
        if target.is_relative_to(root):
            return target.read_bytes()
    except (OSError, ValueError, RuntimeError):
        pass
    return b""


def _aliases(data: bytes, directory: str) -> dict[str, list[str]]:
    try:
        text = _JSONC.sub(lambda m: m[0] if m[0].startswith('"') else "", data.decode("utf-8-sig"))
        config = json.loads(re.sub(r",\s*([}\]])", r"\1", text))
    except (ValueError, RecursionError):
        return {}
    options = config.get("compilerOptions") if isinstance(config, dict) else None
    if not isinstance(options, dict):
        return {}
    base, paths = options.get("baseUrl", "."), options.get("paths", {})
    if not isinstance(base, str) or not isinstance(paths, dict):
        return {}
    result = {}
    for name, targets in paths.items():
        if isinstance(targets, list) and name.count("*") <= 1:
            result[name] = [
                posixpath.join(directory, base, t) for t in targets if isinstance(t, str)
            ]
    if "baseUrl" in options:
        result.setdefault("*", [posixpath.join(directory, base, "*")])
    return result


class Module:
    def __init__(self, facts: FileFacts, root: Node, data: bytes):
        self.path = facts.path
        self.data = data
        self.axios = AxiosCalls(root)
        self.bindings = self.axios.bindings
        symbols = _Symbols(root, FileFacts(facts.path, facts.language))
        self.calls = symbols.calls
        self.exports: dict[str, Node] = {}
        self.providers: list[Node] = []
        self.reexports: dict[str, tuple[str, str]] = {}
        for statement in root.named_children:
            if statement.type != "export_statement":
                continue
            self.exports.update(runtime_exports(statement))
            spec = literal(field(statement, "source"))
            if not spec or any(c.type == "type" for c in statement.children):
                continue
            for clause in statement.named_children:
                if clause.type != "export_clause":
                    continue
                for item in clause.named_children:
                    if not any(c.type == "type" for c in item.children):
                        name = source(field(item, "name"))
                        self.reexports[source(field(item, "alias")) or name] = spec, name
        if b"Provider" in data:
            stack = [root]
            while stack:
                node = stack.pop()
                if node.type in {"jsx_opening_element", "jsx_self_closing_element"}:
                    self.providers.append(node)
                stack.extend(node.named_children)

    def column(self, node: Node) -> int:
        start = node.start_byte - node.start_point.column
        return len(self.data[start : node.start_byte].decode("utf-8", errors="replace")) + 1


def _omits(node: Node | None, key: str, depth: int = 0) -> bool:
    node = unwrap(node)
    if not node or depth > 8:
        return False
    if node.type == "binary_expression" and source(field(node, "operator")) == "&&":
        return _omits(field(node, "right"), key, depth + 1)
    if node.type == "ternary_expression":
        return all(_omits(field(node, k), key, depth + 1) for k in ("consequence", "alternative"))
    if node.type != "object":
        return False
    for item in node.named_children:
        if item.type == "comment":
            continue
        name = field(item, "key") or field(item, "name") or item
        if (
            name.type in {"spread_element", "computed_property_name"}
            or (literal(name) or source(name)) == key
        ):
            return False
    return True


@dataclass(frozen=True)
class Ref:
    module: Module
    node: Node

    @property
    def location(self) -> str:
        return f"{self.module.path}:{self.node.start_point.row + 1}"

    def prop(self, key: str, depth: int = 0) -> Ref | None:
        if (
            self.node.type != "object"
            or self.module.bindings.mutated_object(self.node)
            or depth >= 8
        ):
            return None
        for entry in reversed(self.node.named_children):
            if entry.type == "comment":
                continue
            if entry.type == "spread_element":
                arg = entry.named_children[-1] if entry.named_children else None
                spread = self.module.bindings.stable_expr(arg)
                if spread and not self.module.bindings.mutated_object(spread):
                    if spread.type == "object" and (
                        value := Ref(self.module, spread).prop(key, depth + 1)
                    ):
                        return value
                    if _omits(spread, key):
                        continue
                # An opaque spread may override preceding entries. Preserve it
                # as an unknown value so callers cannot apply missing-key defaults.
                return Ref(self.module, entry)
            name = field(entry, "key") or field(entry, "name") or entry
            if name.type == "computed_property_name":
                if named := literal(name.named_children[0]) if name.named_children else None:
                    if named == key:
                        return Ref(self.module, field(entry, "value") or entry)
                    continue
                return Ref(self.module, name)
            if (literal(name) or source(name)) == key:
                return Ref(self.module, field(entry, "value") or entry)
        return None

    def args(self) -> list[Ref]:
        return [Ref(self.module, arg) for arg in arguments(self.node)]

    def callee(self) -> Node | None:
        # A TypeScript generic call can be parsed as (await client.query)<T>(...).
        fn = field(self.node, "function") or field(self.node, "constructor")
        if fn and fn.type == "await_expression" and fn.named_children:
            return fn.named_children[-1]
        return fn

    def imported(self) -> tuple[str, str]:
        return self.module.bindings.imported(self.callee())


class Project:
    def __init__(self, root: Path, files: list[FileFacts]):
        self.root = root.resolve()
        self.files = {
            f.path: f
            for f in files
            if f.language in {"javascript", "typescript"} and not f.diagnostics
        }
        self.documents = {f.path: f.graphql_document for f in files if f.graphql_document}
        self.loaded: dict[str, Module | None] = {}
        self.aliases: dict[str, dict[str, list[str]]] = {}
        self._paths: dict[tuple[str, str], str] = {}
        self._uses: dict[Ref, list[Ref]] = {}

    def script(self, path: str, *, candidate: bool = False) -> Module | None:
        if path not in self.files:
            return None
        if path not in self.loaded:
            data = _read(self.root, path)
            if candidate and not _CANDIDATE.search(data):
                return None
            facts = self.files[path]
            grammar = "tsx" if path.lower().endswith(".tsx") else facts.language
            data = data.decode("utf-8", errors="replace").encode()
            root = _parse_source(grammar, data)
            self.loaded[path] = Module(facts, root, data) if data and not root.has_error else None
        return self.loaded[path]

    def _paths_for(self, directory: str) -> dict[str, list[str]]:
        if directory not in self.aliases:
            for name in ("tsconfig.json", "jsconfig.json"):
                data = _read(self.root, posixpath.join(directory, name))
                if data:
                    self.aliases[directory] = _aliases(data, directory)
                    break
            else:
                parent = posixpath.dirname(directory)
                self.aliases[directory] = self._paths_for(parent) if parent != directory else {}
        return self.aliases[directory]

    def _candidates(self, directory: str, spec: str) -> Iterator[str]:
        if spec.startswith(("./", "../")):
            yield spec
            return
        matches = self._paths_for(directory)
        for pattern in sorted(matches, key=lambda p: ("*" in p, -len(p.partition("*")[0]))):
            prefix, star, suffix = pattern.partition("*")
            if not star and pattern != spec:
                continue
            if not spec.startswith(prefix) or not spec.endswith(suffix):
                continue
            middle = spec[len(prefix) : len(spec) - len(suffix)]
            for value in matches[pattern]:
                target = value.replace("*", middle)
                if not target.startswith("/"):
                    yield posixpath.relpath(target, directory or ".")
            return

    def path(self, path: str, spec: str) -> str:
        if (path, spec) not in self._paths:
            target = None
            for name in self._candidates(posixpath.dirname(path), spec):
                target = find_module(self.files[path], name, self.files)
                if not target:
                    target = find_module(self.files[path], name + "/index", self.files)
                if target:
                    break
            self._paths[path, spec] = target.path if target else ""
        return self._paths[path, spec]

    def export(self, module: Module, spec: str, key: str) -> Ref | None:
        for _ in range(16):
            target = self.script(self.path(module.path, spec))
            if not target:
                break
            if key in target.exports:
                return Ref(target, target.exports[key])
            if key not in target.reexports:
                break
            module = target
            spec, key = target.reexports[key]
        return None

    def document(self, module: Module, spec: str) -> DocumentSource | None:
        directory = posixpath.dirname(module.path)
        for name in self._candidates(directory, spec):
            path = posixpath.normpath(posixpath.join(directory, name))
            if document := self.documents.get(path):
                return document
        return None

    def uses(self, function: Ref) -> list[Ref]:
        """Find direct calls to this exact function, including imported aliases."""
        if function not in self._uses:
            calls = []
            target = function.module.path
            for path, facts in self.files.items():
                if path != target and not any(self.path(path, s) == target for s in facts.imports):
                    continue
                module = self.script(path)
                if module:
                    for call, _ in module.calls:
                        fn = module.bindings.stable_expr(field(call, "function"))
                        if not fn:
                            continue
                        if module == function.module and fn == function.node:
                            calls.append(Ref(module, call))
                        elif path != target:
                            spec, key = module.bindings.imported(fn)
                            exported = self.export(module, spec, key) if spec else None
                            if (
                                exported
                                and exported.module == function.module
                                and exported.module.bindings.stable_expr(exported.node)
                                == function.node
                            ):
                                calls.append(Ref(module, call))
            self._uses[function] = calls
        return self._uses[function]


def _parameter(fn: Node, name: str) -> tuple[int, str] | None:
    params = field(fn, "parameters")
    nodes = (
        [c for c in params.named_children if c.type != "comment"]
        if params
        else [field(fn, "parameter")]
    )
    for index, node in enumerate(nodes):
        pattern = field(node, "pattern") or field(node, "left") or node
        if not pattern:
            continue
        if pattern.type == "identifier" and source(pattern) == name:
            return index, ""
        if pattern.type == "object_pattern":
            for pair in pattern.named_children:
                if source(field(pair, "value") or pair) == name:
                    return index, source(field(pair, "key") or pair)
    return None


class Trace:
    """Resolve stable values and collect dependencies for one invocation."""

    def __init__(self, project: Project):
        self.project = project
        self.paths: set[str] = set()
        self.locations: set[str] = set()
        self._budget = 512

    def record(self, ref: Ref) -> None:
        self.paths.add(ref.module.path)
        self.locations.add(ref.location)

    def values(self, ref: Ref | None, key: str = "", depth: int = 0) -> list[Ref]:
        if ref is None or depth >= 32 or self._budget <= 0:
            return []
        self._budget -= 1
        module, node = ref.module, ref.node
        bindings = module.bindings
        value = bindings.stable_expr(node)
        if not value or bindings.mutated_object(value):
            return []
        self.paths.add(module.path)
        if value.type == "ternary_expression":
            predicate = source(field(value, "condition"))
            result = []
            for branch, excluded in (("consequence", "false"), ("alternative", "true")):
                expr = field(value, branch)
                if expr and predicate != excluded:
                    result.extend(self.values(Ref(module, expr), key, depth + 1))
            return list(dict.fromkeys(result))
        if value.type == "await_expression" and value.named_children:
            return self.values(Ref(module, value.named_children[-1]), key, depth + 1)
        if value.type == "call_expression" and key and source(field(value, "function")) == "import":
            args = arguments(value)
            spec = literal(args[0]) if args else ""
            return (
                self.values(self.project.export(module, spec, key), "", depth + 1) if spec else []
            )
        if value.type in {"identifier", "shorthand_property_identifier"}:
            expr, prop = bindings.destructured(value)
            if expr and prop:
                objects = self.values(Ref(module, expr), prop, depth + 1)
                return self._select(objects, key, depth)
            spec, exported = bindings.imported(value)
            if spec:
                if exported == "default" and not key and spec.endswith((".graphql", ".gql")):
                    return [Ref(module, value)]
                target = self.project.export(module, spec, key if exported == "*" else exported)
                return self.values(target, "" if exported == "*" else key, depth + 1)
            scope = bindings._scope_for(value)
            if (
                scope
                and scope.type in FUNCTION_NODES
                and (param := _parameter(scope, source(value)))
            ):
                index, prop = param
                result = []
                for call in self.project.uses(Ref(module, scope)):
                    params = call.args()
                    if index < len(params):
                        self.record(call)
                        result.extend(self.values(params[index], prop, depth + 1))
                return self._select(list(dict.fromkeys(result)), key, depth)
        base, prop = member(value)
        if base and prop:
            if source(base) in {"process.env", "import.meta.env"} or member(base)[1] == "secrets":
                return [Ref(module, value)] if not key else []
            objects = self.values(Ref(module, base), prop, depth + 1)
            return self._select(objects, key, depth)
        return self._select([Ref(module, value)], key, depth)

    def _select(self, refs: list[Ref], key: str, depth: int) -> list[Ref]:
        if not key:
            return refs
        return [item for ref in refs for item in self.values(ref.prop(key), "", depth + 1)]
