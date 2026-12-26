# Language and framework evals

The evals in `tests/evals/` are semantic regression contracts for the v1
parsers. Each case indexes a small fixture repository with `index_repo()`
and compares the graph with a human-authored expectation: services,
endpoints, handler names, framework tags, OpenAPI `source`, outbound links,
service-map aggregation, source-file count, and unresolved-call count.

They are not generated snapshots. When a parser change breaks a case, fix
the parser or update the contract in the same change with a reason. Never
copy observed output into a case without reading the fixture and deciding
that the new behavior is the intended contract.

## Coverage matrix

`tests/evals/matrix.json` is the machine-readable source of truth.

| Language | Framework | Cases | What is covered |
| --- | --- | --- | --- |
| Python | FastAPI | `python-fastapi-monorepo`, `python-fastapi-router` | Decorators, `APIRouter` prefix, PUT/DELETE, generated client linking, OpenAPI code/spec/both reconciliation, unresolved external call |
| Python | Django | `python-django-urls` | `path()` converters, `url()` with a literal route, `ANY` methods, external `httpx` call |
| Java | Spring | `java-spring-basic`, `java-spring-webclients` | Class `@RequestMapping` prefix, GET/POST/PUT/PATCH/DELETE, `RestTemplate` and WebClient links |
| Java | Vert.x | `java-vertx-basic`, `java-vertx-router` | Router registrations, handler method references, WebClient links |
| Go | net/http and router style | `go-net-http`, `go-router` | `HandleFunc`, method-prefixed patterns, router verbs, `:id` normalization, `http.Post` and `http.NewRequest` links |
| JavaScript | Express | `javascript-express-axios` | CommonJS imports, callable Axios with its default verb, a DELETE call to an indexed service, and a Map lookup that produces no HTTP edge |
| TypeScript | Express | `typescript-express-axios` | An inline handler reaches a helper using an imported Axios instance. Its configured base selects the catalog service when two routes share a path. A config-object call retains an external audit URL. |
| GraphQL | SDL | `graphql-sdl` | Declared split schemas, custom query/mutation/subscription roots, list signatures, client-side copies and schema-only fields |
| TypeScript | Apollo | `typescript-apollo` | A client selects two fields through an alias and a composed fragment. Its provider resolver reaches a REST endpoint. Additional calls exercise a mutation, an imported document and unresolved targets. |
| Python | Strawberry | `python-strawberry` | A FastAPI router prefix supplies a custom mount for a declared SDL schema. An Apollo client calls a query and a mutation at that mount. |
| TypeScript | Apollo React | `typescript-apollo-react` | A provider-backed component uses an imported query, alias and fragment. An explicit client handles a mutation. A cache-only read creates no caller. |
| JavaScript | GraphQL over HTTP | `javascript-graphql-http` | Fetch and Axios link to selected fields without duplicate HTTP transport edges. A separate health request stays an HTTP call. |

Known limitations are still documented in `docs/v1.md`. In particular:
FastAPI prefixes from cross-file `include_router()` composition, Django REST
framework viewsets, generic Spring `RequestMapping` method extraction, most
Vert.x lambda handlers, and Go routes built from variables are not claimed
by these evals.

## Run them

The cases run as part of the default infrastructure-free pytest gate:

```bash
uv run pytest
```

For a compact per-case report, run the harness directly:

```bash
uv run python -m tests.evals.harness
uv run python -m tests.evals.harness python-fastapi-router
uv run python -m tests.evals.harness --json eval-report.json
make evals
```

CI runs the same cases through pytest, then runs the harness with `--json`
and uploads the report as the `axon-language-evals` artifact.

## Case format

Each file in `tests/evals/cases/` contains:

- `id`, `language`, `framework`, and `repo` (a path under `tests/fixtures/`)
- `variant` — the parser behavior the case exists to pin
- `services` — exact service ids expected in the graph
- `endpoints` — exact `service`, `method`, and `path`, plus `handler`,
  `framework`, `source`, and `operation_id` when they are part of the contract
- `links` — outbound refs from endpoints or direct calls from source symbols
- `service_map` — aggregated service edges and counts
- `source_files` and `unresolved_count` — guard against silent parser drops

HTTP endpoint refs use `service:METHOD /path`. GraphQL endpoint refs use
`service:RootType.field`. Case rows identify a GraphQL endpoint with
`service` and `coordinate` and can assert its operation kind and return type.
Unresolved external HTTP targets use `external:METHOD /path`.

For callers without an inbound API, use a source such as
`symbol:ui/App.tsx::Availability`. Including a symbol source checks the
complete set of direct symbol-to-target pairs in that fixture in addition to
the usual endpoint links. This catches unexpected calls from cache reads
and duplicate HTTP transport edges. The service map still counts only
calls reachable from an endpoint.

## Add a language or framework

1. Add the parser to `axon/v1/indexer.py` and a minimal fixture repo under
   `tests/fixtures/evals/<language>-<framework>/`.
2. Add at least one case JSON covering route extraction, at least two HTTP
   methods, one linked call or documented unresolved call, and one edge the
   framework makes easy to break (prefix, path parameter, or client style).
3. Add the language/framework row to `tests/evals/matrix.json`.
4. Update this file and the supported-framework notes in `docs/v1.md`.
5. Run `make evals` and the full fast gate.

Two guard tests fail if coverage drifts:
`test_eval_matrix_covers_every_supported_framework` ties the matrix to the
case files, and `test_every_parser_language_has_eval_coverage` ties the
parser registry in `axon/v1/indexer.py` to the eval languages. Adding a
parser extension without evals is therefore a failing build.

A `known-gap` case is allowed only when the framework is explicitly not
supported. Its expected graph must state the current behavior exactly, so
support cannot appear (or regressions hide) without someone updating the
matrix and turning the gap into a real case.

## Ask contracts

`uv run python -m tests.evals.ask.harness` runs hand-authored question contracts
against a small multi-service graph. `--json` prints a machine-readable report;
`--json report.json` writes one. `tests/evals/test_ask_evals.py` runs the same
contracts in the default pytest suite and guards intent coverage, including
model-query rejection and execution failures. Cases pin bindings, exact cited
rows, blind spots, forbidden misleading text, and a 500 ms query budget.

Model-path accuracy is scored by execution, not prose: cases may pin
the final drafted Cypher (`expect.cypher`), the exact executed
evidence rows (`model_cypher` + `store_rows` as the oracle,
`expect.evidence`), required answer fragments (`answer_contains`),
draft repair recovery (`model_scenario: repair-write` /
`repair-execution`: first draft is rejected or fails to execute, the
repaired draft must succeed), and the layer that should have handled
the question (`expect.route`: `deterministic`, `model`, `clarify`,
`unknown`) for future decision-router comparisons. Live audits reuse
the same checks, so a real endpoint can be scored against
hand-authored goldens with `--golden`.
The parser-resolution fixture `python-settings-client-factory` independently
checks all six direct/pass-through factory patterns without `factories:`,
a dynamic-package decoy, and settings isolation between two services.

For a live index, run `uv run python -m tests.evals.tools.ask_audit --api
http://localhost:8080 --golden /path/to/verified-cases.json`. The golden is a JSON
list of Ask case objects (`id`, `question`, `engine`, `expect`, optional `max_ms`).
`expect.rows` contains exact `[source_node_id, target_node_id]` pairs. Check
these expectations against source before writing them; the tool never generates
a golden from observed output. Live audits are opt-in and are not CI prerequisites.
