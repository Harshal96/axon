"""Extract JavaScript GraphQL invocations from source, never executing project code."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

from graphql import GraphQLError, OperationDefinitionNode, parse

from axon.v1.facts import FileFacts
from axon.v1.graphql_inputs import DocumentSource, InvocationInput
from axon.v1.js_apollo import _CLIENT_PACKAGES, _GQL_IMPORTS, ApolloExpressions
from axon.v1.js_axios import apply_axios_defaults
from axon.v1.js_bindings import field, literal, member, source
from axon.v1.js_graphql_values import Module, Project, Ref, Trace
from axon.v1.models import symbol_node_id

_REACT = {"@apollo/client", "@apollo/client/react", "@apollo/client/react/hooks"}
_LINKS = _CLIENT_PACKAGES | {
    "@apollo/client/link/http",
    "@apollo/client/link/batch-http",
    "@apollo/client/link/core",
}
_HOOKS = {
    "useQuery": "query",
    "useLazyQuery": "query",
    "useMutation": "mutation",
    "useSubscription": "subscription",
}
_Transport = tuple[str, str]


def _unique(refs: list[Ref]) -> Ref | None:
    return refs[0] if len(set(refs)) == 1 else None


def _template(trace: Trace, ref: Ref, *, raw: bool = False, depth: int = 0) -> list[DocumentSource]:
    if depth >= 16:
        return []
    module, node = ref.module, ref.node
    if raw and (text := literal(node)) is not None:
        return [
            DocumentSource(module.path, text, node.start_point.row + 1, module.column(node) + 1)
        ]
    if not raw:
        if node.type in {"identifier", "shorthand_property_identifier"}:
            spec, key = module.bindings.imported(node)
            if key == "default" and (document := trace.project.document(module, spec)):
                trace.paths.add(document.path)
                return [document]
        if ref.imported() not in _GQL_IMPORTS:
            return []
        template = field(node, "arguments")
        if not template:
            return []
        node = template
    if node.type != "template_string":
        return []
    # Apply the same escape/interpolation boundary checks as the base parser.
    parsed = ApolloExpressions(module.bindings, {}, module.data)._template(node, not raw, 0)
    if not parsed:
        return []
    docs = [DocumentSource(module.path, parsed["text"], parsed["line"], parsed["column"])]
    for sub in node.named_children:
        if sub.type != "template_substitution":
            continue
        expr = next((c for c in sub.named_children if c.type != "comment"), None)
        part = _unique(trace.values(Ref(module, expr))) if expr else None
        if not part or not (nested := _template(trace, part, depth=depth + 1)):
            return []
        docs.extend(doc for doc in nested if doc not in docs)
    return docs


def _agree(values: list[_Transport]) -> _Transport:
    """Both a symbolic base with a path and that same relative fallback are common."""
    paths = {p for p, _ in values}
    refs = {ref for _, ref in values if ref}
    if len(paths) != 1 or len(refs) > 1:
        return "", ""
    return paths.pop(), next(iter(refs), "")


def _uri(trace: Trace, ref: Ref | None, depth: int = 0) -> _Transport:
    if depth >= 8:
        return "", ""
    values = []
    for value in trace.values(ref):
        trace.record(value)
        node = value.node
        if (path := literal(node)) is not None:
            values.append((path, ""))
            continue
        base, key = member(node)
        if base and key:
            if source(base) in {"import.meta.env", "process.env"}:
                values.append(("", f"env:{key}"))
                continue
            if member(base)[1] == "secrets":
                values.append(("", f"secrets:{key}"))
                continue
        if node.type == "template_string":
            substitutions = [c for c in node.named_children if c.type == "template_substitution"]
            if not substitutions:
                values.append((source(node)[1:-1], ""))
                continue
            first = substitutions[0]
            if (
                len(substitutions) == 1
                and first.start_byte == node.start_byte + 1
                and first.named_children
            ):
                url, symbolic = _uri(trace, Ref(value.module, first.named_children[0]), depth + 1)
                suffix = (node.text or b"")[first.end_byte - node.start_byte : -1].decode()
                if (url or symbolic) and suffix.startswith("/"):
                    values.append((url + suffix, symbolic))
                    continue
        return "", ""
    return _agree(values)


def _link(trace: Trace, link: Ref, depth: int = 0) -> _Transport:
    if depth >= 16:
        return "", ""
    trace.record(link)
    module, name = link.imported()
    args = link.args()
    if module in _LINKS and name in {"HttpLink", "BatchHttpLink", "createHttpLink"}:
        options = _unique(trace.values(args[0])) if args else None
        if not args or (options and options.node.type == "object" and not options.prop("uri")):
            return "/graphql", ""
        return _uri(trace, options.prop("uri") if options else None)
    receiver, method = member(field(link.node, "function"))
    if receiver and method == "concat" and args:
        # concat(a, b) and a.concat(b) both terminate at the last link.
        targets = [args[-1]]
    elif module in _LINKS and name in {"from", "ApolloLink.from"} and args:
        links = _unique(trace.values(args[0]))
        if not links or links.node.type != "array":
            return "", ""
        items = [c for c in links.node.named_children if c.type != "comment"]
        targets = [Ref(links.module, items[-1])] if items else []
    elif module in _LINKS and name in {"split", "ApolloLink.split"} and len(args) == 3:
        targets = args[1:]
    else:
        return "", ""
    destinations: list[_Transport] = []
    for target in targets:
        resolved = trace.values(target)
        if not resolved:
            return "", ""
        destinations.extend(_link(trace, item, depth + 1) for item in resolved)
    return _agree(destinations)


def _providers(modules: list[Module], owners: dict[str, tuple[str, str]]) -> dict[str, list[Ref]]:
    providers: dict[str, list[Ref]] = defaultdict(list)
    for module in modules:
        kind, service = owners.get(module.path, ("", ""))
        if kind != "service" or not service:
            # Unowned and shared code have no common React provider scope.
            continue
        for node in module.providers:
            package, name = module.bindings.imported(field(node, "name"))
            if package not in _REACT or name != "ApolloProvider":
                continue
            for attr in node.named_children:
                if attr.type != "jsx_attribute" or len(attr.named_children) != 2:
                    continue
                key, value = attr.named_children
                if (
                    source(key) == "client"
                    and value.type == "jsx_expression"
                    and value.named_children
                ):
                    providers[service].append(Ref(module, value.named_children[0]))
    return providers


def _is_client(ref: Ref) -> bool:
    package, name = ref.imported()
    return (
        package in _CLIENT_PACKAGES and name == "ApolloClient" and ref.node.type == "new_expression"
    )


def _client(trace: Trace, expr: Ref | None, providers: list[Ref]) -> tuple[bool, Ref | None]:
    """Return whether Apollo is proven, and its options when unambiguous."""
    value = _unique(trace.values(expr))
    if value and value.imported()[0] in _REACT and value.imported()[1] == "useApolloClient":
        trace.record(value)
        args = value.args()
        expr = args[0] if args else None
        value = _unique(trace.values(expr))
        proven = True
    else:
        proven = expr is None
    if not expr:
        values = []
        for provider in providers:
            trace.record(provider)
            candidate = _unique(trace.values(provider))
            if not candidate:
                return True, None
            values.append(candidate)
        value = _unique(values)
    if not value or not _is_client(value):
        return proven, None
    trace.record(value)
    args = value.args()
    return True, _unique(trace.values(args[0])) if args else None


def _transport(trace: Trace, config: Ref | None, options: Ref | None) -> _Transport:
    if options and (entry := options.prop("context")):
        contexts = trace.values(entry)
        overrides: list[_Transport] = []
        for context in contexts:
            if context.node.type in {"undefined", "null"}:
                continue
            if context.node.type != "object":
                return "", ""
            if override := context.prop("uri"):
                overrides.append(_uri(trace, override))
        if not contexts or overrides:
            return _agree(overrides) if len(overrides) == len(contexts) else ("", "")
    if not config:
        return "", ""
    if link := config.prop("link"):
        return _agree([_link(trace, item) for item in trace.values(link)])
    return _uri(trace, config.prop("uri"))


def _refetched(call: Ref) -> bool:
    declaration = call.node.parent
    if not declaration or declaration.type != "variable_declarator":
        return False
    for candidate, _ in call.module.calls:
        fn = field(candidate, "function")
        init, key = call.module.bindings.destructured(fn)
        if init == call.node and key == "refetch":
            return True
        base, key = member(fn)
        if key == "refetch" and call.module.bindings.stable_expr(base) == call.node:
            return True
    return False


def _policy(trace: Trace, options: Ref | None, config: Ref | None, via: str) -> str:
    policy = options.prop("fetchPolicy") if options else None
    if not policy and config:
        defaults = _unique(trace.values(config.prop("defaultOptions")))
        name = "query" if via == "client.query" else "watchQuery"
        default = _unique(trace.values(defaults.prop(name))) if defaults else None
        policy = default.prop("fetchPolicy") if default else None
    value = _unique(trace.values(policy))
    return literal(value.node) or "" if value else ""


def _apollo(
    trace: Trace, call: Ref, providers: list[Ref], target: InvocationInput
) -> Iterator[InvocationInput]:
    package, hook = call.imported()
    args = call.args()
    receiver, method = member(call.callee())
    if package in _REACT and hook in _HOOKS:
        target.via = hook
        target.kind = _HOOKS[hook]
        target.conditional = hook in {"useLazyQuery", "useMutation"}
        opts = args[1] if len(args) > 1 else None
        options = _unique(trace.values(opts))
        if opts:
            bindings = opts.module.bindings
            origin, token = bindings.imported(opts.node)
            if origin in _REACT and token == "skipToken":
                return
            value = bindings.stable_expr(opts.node)
            if (
                not value
                or value.type == "ternary_expression"
                or not options
                or options.node.type != "object"
            ):
                target.conditional = True
        if options and (skip := options.prop("skip")):
            tst = _unique(trace.values(skip))
            if tst and tst.node.type == "true" and not _refetched(call):
                return
            target.conditional |= not tst or tst.node.type != "false"
        # Dynamic options may override both client and context.uri. Only consult
        # the enclosing provider when options are absent or proven to be one
        # object (including the executing arm of an options/skipToken branch).
        if opts and (not options or options.node.type != "object"):
            config = None
        else:
            _, config = _client(trace, options.prop("client") if options else None, providers)
        document = args[0] if args else None
    elif receiver and method in {"query", "mutate"} and args:
        options = _unique(trace.values(args[0]))
        if not options or options.node.type != "object":
            return
        target.kind = "mutation" if method == "mutate" else "query"
        target.via = "client." + method
        document = options.prop(target.kind)
        proven, config = _client(trace, Ref(call.module, receiver), providers)
        if not proven:
            return
    else:
        return
    if target.kind == "query" and _policy(trace, options, config, target.via) == "cache-only":
        target.cache_only = True
    target.uri, target.uri_ref = _transport(trace, config, options)
    choices = trace.values(document)
    target.conditional |= len(choices) > 1
    if not choices:
        yield target
    for choice in choices:
        documents = _template(trace, choice)
        yield replace(target, documents=documents)


def _http(trace: Trace, call: Ref, target: InvocationInput) -> Iterator[InvocationInput]:
    args = call.args()
    if len(args) < 2:
        return
    axios = None
    if member(call.callee())[1] == "post":
        axios = call.module.axios.extract(call.node, "")
        if not axios and (deferred := call.module.axios.imported_call(call.node, "")):
            spec, name, request = deferred
            exported = trace.project.export(call.module, spec, name)
            if exported and (defaults := exported.module.axios.export_defaults(exported.node)):
                trace.record(exported)
                axios = apply_axios_defaults(request, defaults)
        if not axios or axios.method != "POST":
            return
        target.via = "axios.post"
        payload = _unique(trace.values(args[1]))
    elif call.module.bindings.unbound(field(call.node, "function"), "fetch"):
        target.via = "fetch"
        options = _unique(trace.values(args[1]))
        method = _unique(trace.values(options.prop("method"))) if options else None
        if not method or (literal(method.node) or "").upper() != "POST":
            return
        body = _unique(trace.values(options.prop("body"))) if options else None
        if not body:
            return
        obj, name = member(field(body.node, "function"))
        if name != "stringify" or not body.module.bindings.unbound(obj, "JSON") or not body.args():
            return
        payload = _unique(trace.values(body.args()[0]))
    else:
        return
    if not payload or not (query := payload.prop("query")):
        return
    document = _unique(trace.values(query))
    if not document or not (docs := _template(trace, document, raw=True)):
        return
    operation = _unique(trace.values(payload.prop("operationName")))
    target.operation_name = literal(operation.node) or "" if operation else ""
    try:
        operations = [
            d
            for d in parse(docs[0].text).definitions
            if isinstance(d, OperationDefinitionNode)
            and (not target.operation_name or d.name and d.name.value == target.operation_name)
        ]
    except (GraphQLError, RecursionError):
        return
    if len(operations) != 1:
        return
    target.kind = operations[0].operation.value
    target.uri, target.uri_ref = _uri(trace, args[0])
    if axios and axios.url.startswith(("http://", "https://")):
        target.uri, target.uri_ref = axios.url, ""
    yield replace(target, documents=docs)


def discover_clients(
    root: Path, repo_id: str, files: list[FileFacts], owners: dict[str, tuple[str, str]]
) -> list[InvocationInput]:
    """Collect potential GraphQL requests without treating definitions as executions."""
    project = Project(root, files)
    modules = [mod for path in project.files if (mod := project.script(path, candidate=True))]
    providers = _providers(modules, owners)
    calls = []
    for module in modules:
        service = owners.get(module.path, ("", ""))[1]
        for node, caller in module.calls:
            call = Ref(module, node)
            fn = call.callee()
            if not fn:
                continue
            method = member(fn)[1]
            if not (
                method in {"query", "mutate", "post"}
                or module.bindings.unbound(fn, "fetch")
                or call.imported()[1] in _HOOKS
            ):
                continue
            trace = Trace(project)
            trace.record(call)
            target = InvocationInput(
                symbol_node_id(repo_id, module.path, caller),
                module.path,
                fn.start_point.row + 1,
                module.column(fn),
                "",
                "",
                [],
            )
            results = (
                _http(trace, call, target)
                if method == "post" or module.bindings.unbound(fn, "fetch")
                else _apollo(trace, call, providers[service], target)
            )
            for item in results:
                item.dependencies = sorted(trace.paths)
                item.evidence = sorted(trace.locations)
                calls.append(item)
    return calls
