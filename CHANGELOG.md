# Changelog

## Unreleased

- Discover endpoints registered through a FastAPI app's built-in router with
  `app.router.add_api_route(...)`. Re-index to include them in existing catalogs.

- Ask: prefer a primary self-hosted OpenAI-compatible generative
  endpoint with an optional generative fallback used only on
  connection, timeout, rate-limit, or 5xx failures
  (`LLM_FALLBACK_*`), plus an `LLM_ALLOWED_MODELS` allowlist. Drafts
  now include a schema card derived from the actual snapshot and are
  repaired with validator/executor feedback (up to two repairs).
  Ask evals score complex questions by executed evidence, pin repair
  recovery, and label the expected route per case.

- Open another API's page straight from a request-flow graph: non-centre API
  cards get an open button, and the node inspector Info tab gets the same
  action. Single click still selects and inspects.
- Add clone-free deployment: prebuilt `ghcr.io/harshal96/axon` and
  `axon-web` images (published by GitHub Actions on `main` and `v*`
  tags), an image-based `deploy/docker-compose.yml` with an `axon-init`
  one-shot service and a read-only `/repos` mount for indexing, and a
  `deploy/setup.sh` one-command installer that generates secrets.
  See `deploy/README.md`.
- Fix parse diagnostics on Python 3.12 and newer: the invalid escape warning
  changed wording there, so it leaked to stderr and never reached the graph.
  Messages are stored in the pre-3.12 wording on every version. Help output
  tests no longer break when the runner forces ANSI color.

- Version persisted graphs: snapshot JSON, Neo4j publication markers and Repo
  nodes carry graph schema 1, readers reject newer graphs with the fix named,
  and `axon.yaml` rejects a version above the supported one. Existing graphs
  load as schema 1 and need no rebuild for this change; the indexer
  fingerprint change forces the usual one full rebuild.
- Add read-only `axon upgrade-check`, previous-generation retention with
  `axon graph-rollback`, a safety snapshot before upgrade publishes,
  `axon snapshot-import`, and `axon graph-compare`. Health reports the server
  and graph schema versions, and the CLI and MCP adapter warn on schema skew.
- Freeze schema 1 artifacts under `tests/fixtures/compat/` and pin node ID
  formats, `props` keys per node kind, and API response shapes in tests.

- Split static graph/core, CLI with bundled agent skills, and server into
  separate uv workspace distributions; slim CLI/core imports do not require
  FastAPI or Neo4j. Package publishing remains a separate release step.
- Add local dry-run configuration maintenance, source tracking, generated-file
  tombstones, opt-in scoped team overlays and repo-wide client id validation.
- Add evidence-backed client proposals, scoped manual graph corrections,
  diagnosis/reference views, isolated impact previews and service-fresh indexing.
- Ship onboarding/maintenance skills with versioned, guarded installation and
  expose read-only MCP diagnosis tools/prompts. Static-analysis gaps remain
  explicit; configuration writes stay in the local CLI.

- Expand overloaded symbol spans to cover every declaration and record their count.
- Deduplicate Go Handle and HandleFunc route facts for the same registration.
- Exempt annotation-only route-to-handler gaps from verify-sample review flags.

- Recover DRF router URL-list mounts and Java annotation string/constant paths.
- Add conservative path specificity, literal parameter binding, scoped base
  consensus and generated operation/source identity rules.
- Recognize Java generated HTTP transports, locate declared client sources,
  suppress model/transport noise and report SDK dependencies separately.
- Replace manual-only cache keys with AST parser/build/state fingerprints.
  Existing graphs require one automatic full rebuild after upgrading; stale
  same-commit graphs and resolved facts are not reused.
- Keep informational parse warnings compatible with incremental indexing;
  retry degraded files and reserve full fallback for unsound graph synthesis.
