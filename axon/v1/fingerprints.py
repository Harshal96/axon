"""Content-addressed implementation versions, stable across formatting edits.

Manual epochs remain available for changes outside the fingerprinted modules.
No imports of implementation modules: safe for parsers, state and API to share.
"""

from __future__ import annotations

import ast
import hashlib
import json
from importlib.metadata import version
from pathlib import Path

from axon.v1.source_languages import GRAPHQL_SUFFIXES, JS_TS_SUFFIXES

PARSER_EPOCHS = {".py": 11, ".java": 5, ".go": 2}
JS_PARSER_EPOCH = 1
INDEXER_VERSION = 1
STATE_VERSION = 1
_ROOT = Path(__file__).parent


def module_fingerprint(source: str) -> str:
    tree = ast.parse(source)
    return hashlib.sha256(repr(_canonical_ast(tree)).encode()).hexdigest()


def _canonical_ast(value: object) -> object:
    """Avoid version-specific ast.dump formatting and empty AST fields.

    Python 3.12 adds empty type_params fields; 3.13 changes dump's treatment
    of empty fields. Retain populated fields so type parameters still affect
    cache compatibility, while equivalent source hashes alike on all hosts.
    """
    if isinstance(value, ast.AST):
        return (
            type(value).__name__,
            tuple(
                (name, _canonical_ast(field))
                for name, field in sorted(ast.iter_fields(value))
                if field is not None and field != []
            ),
        )
    if isinstance(value, list):
        return tuple(_canonical_ast(item) for item in value)
    return value


def _modules(names: list[str], extra: object = None) -> str:
    data = [module_fingerprint((_ROOT / (name + ".py")).read_text()) for name in names]
    return hashlib.sha256(json.dumps([data, extra], sort_keys=True).encode()).hexdigest()


PARSER_FINGERPRINTS = {
    suffix: _modules(
        ["parse_" + lang, "facts", "source_ranges"]
        + (["java_constants"] if lang == "java" else ["sdk_catalog"] if lang == "python" else []),
        PARSER_EPOCHS[suffix],
    )
    for suffix, lang in {
        ".py": "python",
        ".java": "java",
        ".go": "go",
    }.items()
}
# The JS, JSX, TS and TSX grammars share extraction code. Their suffix remains
# part of each per-file cache key. Bump the JS epoch when updating grammar pins.
JS_PARSER_FINGERPRINT = _modules(
    [
        "parse_javascript",
        "js_bindings",
        "js_axios",
        "js_modules",
        "js_apollo",
        "facts",
        "source_languages",
    ],
    (JS_PARSER_EPOCH, version("graphql-core")),
)
PARSER_FINGERPRINTS.update(dict.fromkeys(JS_TS_SUFFIXES, JS_PARSER_FINGERPRINT))
GRAPHQL_PARSER_FINGERPRINT = _modules(
    ["parse_graphql", "graphql_inputs", "facts"], version("graphql-core")
)
PARSER_FINGERPRINTS.update(dict.fromkeys(GRAPHQL_SUFFIXES, GRAPHQL_PARSER_FINGERPRINT))
INDEXER_FINGERPRINT = _modules(
    [
        "indexer",
        "fastapi_mounts",
        "python_sources",
        "strawberry_resolvers",
        "index_plugins",
        "linker",
        "endpoint_catalog",
        "repository_links",
        "link_inputs",
        "manual_corrections",
        "framework_hooks",
        "client_discovery",
        "servicemap",
        "sdk_catalog",
        "java_constants",
        "graph",
        "models",
        "incremental",
        "indexstate",
        "swagger",
        "graphql_calls",
        "graphql_discovery",
        "graphql_publication",
        "graphql_routing",
        "graphql_schema",
        "js_apollo_modules",
        "js_graphql_clients",
        "js_graphql_values",
    ],
    [INDEXER_VERSION, PARSER_FINGERPRINTS],
)
# Persistent state includes the private typed link codec and its model dependencies.
STATE_FINGERPRINT = _modules(
    [
        "indexstate",
        "link_publication",
        "persistent_publication",
        "link_inputs",
        "graphql_inputs",
        "graphql_publication",
        "graph",
        "facts",
        "models",
        "servicemap",
    ],
    STATE_VERSION,
)


def build_versions() -> str:
    return json.dumps(
        {
            "indexer": INDEXER_FINGERPRINT,
            "parsers": PARSER_FINGERPRINTS,
            "state": STATE_FINGERPRINT,
        },
        sort_keys=True,
    )
