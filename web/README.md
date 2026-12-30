# Axon Web — service & API catalog

The dashboard is a React app on the Arc UI library, `@arc-ui/react`. Tokens,
theme, shell, forms, tables, dialogs and the chat parts come from the library.
This folder holds what is about Axon.

The checkout includes the pinned `@arc-ui/react` 0.1.0 archive under `vendor/`.
Run `npm ci` to install it with the checksum in the lockfile. The archive
retains its own license and third-party notices. Axon's MIT license does
not cover the library. Both web builds include the notices and license.

```
web/
  vendor/       the library as a package file (package.json points to it)
  base/         pure domain modules
    types.ts        data model (mirrors /api/v1 shapes)
    routing.ts      the address of every page
    layout.ts catalog.ts workspace.ts consumed.ts functions.ts utils.ts
                    graph layout, catalog derivations, evidence labels
  components/   Axon's own components (import from "@components")
    nav/            pages.ts (names, icons, shortcuts), navigation.ts
                    (useNavigation), AppSidebar
    domain/         EgoGraph (animated per-API call flow) with its
                    inspector, WorkspaceFlow, AskResultGraph, FunctionTable,
                    FunctionInspector, ApiTable, MethodChip
  src/          the app
    main.tsx        library styles, theme, app.css
    App.tsx         address, catalog data, shell, shortcuts
    Palette.tsx     commands (⌘K)
    app.css         the graph drawings and a few rules for Axon's tables
    pages/          WorkspacePage, ServicesPage, ServicePage, ApisPage, ConsumedPage,
                    ApiPage, FixApi, AskPage, FunctionsPage, ToolsPages,
                    IndexCard
    lib/            live-client.ts (/api/v1 client), demo-client.ts +
                    demo.ts + demo-functions.ts (fixture dataset, demo
                    build only), pure helpers of Ask and of corrections
  tests/        node --test suites over the pure modules
```

## Run

```bash
# terminal 1: backend (from the repo root)
uv run axon-server            # http://127.0.0.1:8080

# terminal 2: web
cd web && npm install && npm run dev   # http://127.0.0.1:5174
npm run typecheck && npm test && npm run build
```

## Main build vs demo build

The data source is chosen at build time via the `@client` alias in
`vite.config.ts`; there is no runtime mode switch.

- **Main build** (`npm run dev` / `npm run build`): `@client` resolves to
  `src/lib/live-client.ts`, the `/api/v1` client. If the API is down the
  UI says **API unreachable** and shows no data. This build contains no
  demo code, labels, or fixture data — CI greps the bundle to prove it.
- **Demo build** (`npm run dev:demo` / `npm run build:demo`, i.e.
  `vite --mode demo`): `@client` resolves to `src/lib/demo-client.ts`,
  which serves the fixture graph from `src/lib/demo.ts` with no backend.
  Output goes to `dist-demo/` (`npm run preview:demo` serves it). The UI
  labels itself **Demo data**; actions that need the server (index,
  impact, onboard) are disabled or fail with that explanation.

`__AXON_DEMO__` (a Vite `define`, declared in `src/globals.d.ts`) gates
the few demo-only labels so they are removed from the main build at
bundle time.

## Rules

- Look for a part in `@arc-ui/react` before you write one, and import it
  from there directly. `components/` only holds what knows Axon's data.
- `src/app.css` has the drawings of the graph and a few rules for Axon's
  tables, written with the library's tokens. It does not change library parts.
- App and component code imports its own modules through `@base` and
  `@components`.
- `src/lib/*.ts` and `base/*.ts` pure modules use relative imports
  only — `node --test` loads them directly.
- Pages and `App.tsx` import the data source as `@client`, never
  `demo.ts` directly. Only `demo-client.ts` (and `tests/`) may import
  `demo.ts`; that is what keeps demo data out of the main build.
- Every number in the UI is graph-derived (services, APIs, calls,
  deprecated/spec-only flags). Axon has no runtime telemetry; do not
  add latency/traffic numbers.
- Call direction is shown by arrowheads plus animated dashes and
  packets on call edges. Motion honours `prefers-reduced-motion`,
  and every graph has a Play/Pause control.

## Update the library

Check redistribution permission for each new version before committing it.
The repository of the library has a command that replaces the package file
and renews the checksum in `package-lock.json`:

```bash
npm run vendor -- <path to axon>/web
```

Do not copy the file by hand. `npm ci` fails when the checksum is old.

## Large catalogs and API graphs

API tables show 100 rows per page. The catalog links up to 20 services, with
remaining services available in a selector. Graph layout classifies nodes
in one edge pass and wraps each logical column after 12 cards; handler closures
are ordered breadth first. Initial framing centers the selected API at a readable
zoom, so large graphs may need panning. Internal leaf helpers are hidden by
default above 40 symbols; the helper toggle reveals them while API connection paths stay visible.
Partial graph responses display a badge with server-reported closure counts.

Pan and wheel updates are coalesced per animation frame. Node and edge layers
are cached across viewport changes. Motion uses at most 36 edges, prioritizes API
calls and handlers, and pauses during dragging or above 250 nodes / 80 edges.
Arrowheads retain call direction with motion paused.

Clicking a card selects it and opens the inspector. Non-centre API cards also
carry an open button (double-click does the same) that navigates to that API's
page. A Callers row opens the exact source symbol in its own repository.
The API handler's Open definition link uses its recorded checkout and file.
Call-site disclosures show the evidence for each connection and explain
unresolved targets where Axon has matching evidence.

## Direct links and browser navigation

Repository scope is the encoded path segment `/repos/<repo-id>`. Selection uses
query parameters:

- `/repos/sample` opens that repository's API catalog.
- `/repos/sample?service=items` opens its service detail page.
- `/repos/sample?service=items&api=<encoded-endpoint-id>` opens an API graph.
  `api` is the full endpoint node ID returned by `/api/v1/apis`; navigation
  encodes it with `URLSearchParams` and includes its owning service.
- `/repos/sample?view=apis&service=items` opens a service-filtered API catalog.
- `/repos/sample?view=consumed&service=items&protocol=graphql&kind=query`
  opens GraphQL queries made by that service.
- `view=services|workspace|ask|function|impact|onboard` opens another page; Ask and
  Function links can also contain `q`.

The repository switcher changes scope. On smaller screens, the sidebar
starts folded and the repository menu scrolls to reach every project.
**All repositories** clears the caller scope on **APIs consumed**.
Catalog requests include the repository filter, and cross-repository API
navigation follows the endpoint's ownership. URLs initialize the page before
catalog loading, and navigation uses browser history for Back/Forward. Refresh
and pasted links work when the host serves `index.html` for `/repos/*` paths
(the Vite development and preview servers provide this SPA fallback).
`base/routing.ts` owns URL parsing/serialization and has pure regression tests.
The API page loads detail and graph together from one committed publication.
Choose **Show more** on a partial request flow to expand internal helpers
and owner links. **Next page** and **Previous page** load bounded diagram
pages for larger closures. Each page repeats the paths needed to understand
its calls. **Compact graph** restores the initial diagram. All indexed
callers and outbound targets remain listed below the diagram on every page.

Framework-inferred call edges retain their evidence rule and use dashed base strokes,
including when motion is paused or reduced. Hover titles identify the inference rule.

## Workspace graph

Open **Explore → Workspace graph** or `/?view=workspace` to see all indexed
repositories in one publication, including projects with no known calls.
Switch to **Services** to split repositories into their services. Left
cards show outgoing calls and right cards show incoming calls. A horizontal
arrow connects two APIs within the same group. External HTTP and SDK providers and
unresolved destinations have separate cards.

Select a destination to see its callers, or select an arrow to inspect a
particular direction. Each static site counts once per group pair, including
when several API handlers reach the same helper. Expand the additional
source APIs to inspect all of them. Select an endpoint to open its request
flow or a caller to open the function. The displayed confidence and rule
apply to the final call site. The **Include upstream APIs** option walks
backwards through the selected calls by exact API ID. Search narrows direct
matches first, then upstream traversal adds the callers of those matches.

When Axon cannot trace an API handler to the caller, it shows the caller's
own repository and service. **No service** marks symbols and standalone
projects without a service assignment. Use **Unresolved calls**,
**Schema mismatches** or **Callers with no service** to review those groups in
**APIs consumed** across the workspace. Search also matches plugin names.
When provenance is available, call evidence identifies native matches and
names the plugin for plugin-supplied matches.

When the index supplies asynchronous connections, switch to **Async flows**
(`/?view=workspace&flow=async`). Group producers and consumers by repository
or service, or search by channel, kind, symbol, file, rule or plugin. Select
an arrow to see the matching flows. Open either symbol to inspect its code.
Async flows are separate from API calls and upstream traversal. The graph
cannot establish runtime delivery or execution.

`GET /api/v1/workspace-graph` supplies all nodes and calls in one read.
Refresh fetches the latest publication. Links preserve search (`q`),
grouping (`group=service`), selected group IDs (`from`, `to`) and
`upstream=true`. Missing calls remain unknown, particularly for partial
or unsound repositories. The graph reports static evidence only.

## APIs consumed

The sidebar, service detail and API catalog open the outbound inventory at
`?view=consumed`. The caller scope can span all repositories, one repository
or one service, including services with no exposed endpoints. With no service
filter, calls from unowned symbols are included. Use `unowned=true` to see
only those calls.

`GET /api/v1/consumed` takes optional `repo_id` and `service_id` filters.
The UI groups resolved targets by destination repository and service, and
lists external dependencies and unresolved calls separately. The URL also
retains `q`, `destination`, `protocol`, `kind` (HTTP method or GraphQL
operation kind) and `status` (`resolved`, `external`, `unresolved` or
`mismatch`). Schema mismatches are a subset of unresolved calls. The demo
build derives its inventory from the fixture graph.

Expand a target for source evidence and caller links. Graph opens the
destination API in its own repository. Counts describe static analysis.
One source invocation can select several GraphQL root fields. Distinct call
sites use the caller symbol, file, line and column. Dynamic calls can be
missing. A listed call does not establish runtime traffic.

## Functions → APIs

The Functions page opens with 50 ranked symbols per page. Usage is static reach
from indexed API handlers (CALLS depth ≤ 12), ordered by services, APIs, direct
callers and name. It provides faceted Used in, Defined in and Kind multi-selects,
handler hiding, same-name grouping and an unreached view with static-analysis
blind spots. Selecting a row opens API path and direct-caller evidence in an
inspector beside the table. API links open the corresponding API graph.

Function URLs retain `q`, repeated `used`, `defined` and `kind`, `sort`, and `fn`.
Display controls use `hide_handlers=false`, `unreached=true`, `group=true`, and
`offset`; the repository remains in `/repos/<repo-id>`. Refresh and Back/Forward
restore this state.
Definition links require a recorded source checkout root and open in VS Code;
older snapshots still expose a copyable definition location.

The repository switcher keeps the Functions view open, retaining its query,
kind and display controls while clearing repository-specific usage/owner filters,
selection and page offset. Older snapshots offer a copyable definition location;
fresh indexes record the checkout root for the local editor link.

## Ask page

Ask renders one plain summary, then compact endpoint relationship rows. Source
and target link to their API graphs; the muted file/line links to the caller
function. More than eight rows expand with “Show all”. Older responses fall back
to left-aligned citation rows. Static-analysis blind spots have a disclosure,
initially open for answers without rows. Interpretation, engine and elapsed query
time share a quiet metadata disclosure with intent, query and evidence details.
Query time is UI request duration, not API runtime telemetry.

Each answer also offers one collapsed “Show usage graph” slot (only one open
at a time). Tier 1 renders instantly from the answer rows already on the page —
no fetch — mirrors the first-eight/“Show all” state, highlights rows for a
selected node, and aggregates to service→service with counts above 24 nodes
or 40 edges. Citation-only answers invent no edges; they offer per-API
drill-down only. “View full graph” on one endpoint fetches its ego graph once
(cached per answer, with a way to try again after a failure) and shows it in the
same slot; the list stays intact on error.
`src/lib/ask-graph.ts` holds the pure row→graph derivation with Node tests.

An empty conversation names what Axon can answer and offers three prompts. The
composer stays below the conversation. Thinking shows actual elapsed request time,
without simulated progress steps, and a failed question can be asked again. Voice
input is shown only with browser speech recognition support. Native
buttons/disclosures preserve keyboard access and focus indicators; streaming and
automatic scrolling respect reduced motion.
`src/lib/ask-format.ts` contains pure formatting helpers with Node tests.

Manual correction evidence in graph hover titles and function paths displays
`manual (<file>)`, using the contributing configuration file retained on the edge.


Ask citation labels include `repo::service`. `base/routing.ts` derives endpoint,
service and function citation routes from their recorded ownership (with full node
ID fallback for older responses), before catalog fetches finish. Ask graph nodes
retain repo and service separately; aggregates use `service::{repo}::{service}`
so same-named services and their actual connecting edges stay distinct. Unknown
external nodes retain their identity instead of being merged into a synthetic
service. Aggregated services open their qualified catalog page.

The API correction form includes target repository for both added and suppressed
calls. A blank target is local; model preview drafts retain their explicit target
repo through apply. Existing native inputs/buttons preserve focus and keyboard
access. Request-flow cards and outbound/caller labels show repository ownership.
The impact page is labeled local/head-only; shared indexed cross-repo analysis is
available through `/impact/graph` and `axon pr-impact --server`.
