import { test } from "node:test";
import assert from "node:assert/strict";
import { address, consumedSummary, filterConsumed, graphLocations, groupConsumed } from "../base/consumed.ts";
import { parseRoute, repositoryRoute, resolveRoute, routeUrl } from "../base/routing.ts";
import { fetchConsumed } from "../src/lib/live-client.ts";
import { fetchConsumed as demoConsumed } from "../src/lib/demo-client.ts";

const invocation = {
  repo_id: "shop", service_id: "basket", symbol_id: "symbol::shop::cart.ts::load", symbol: "load",
  file: "cart.ts", line: 12, column: 3, via: "fetch", operation: "LoadCart", operation_kind: "query",
  operation_file: "documents/cart.graphql", selections: [{ alias: "total", file: "totals.graphql" }],
  attempted_coordinates: [], reason: "resolved",
};
const unowned = { ...invocation, service_id: "", symbol: "shared", symbol_id: "symbol::shop::shared.ts::shared",
  operation: "GetPrice", file: "shared.ts", selections: [] };
const field = {
  id: "endpoint::store::public::graphql::default::Root.price", repo_id: "store", service_id: "public",
  protocol: "graphql", operation_kind: "query", coordinate: "Root.price", status: "resolved",
  calls: [invocation, unowned], resolved: true,
};
const secondField = { ...field, id: "endpoint::stock::public::graphql::default::Root.items",
  coordinate: "Root.items", repo_id: "stock", calls: [invocation, { ...invocation, column: 19 }] };

test("distinct calls count a multi-field operation once and distinguish calls on the same line", () => {
  assert.deepEqual(consumedSummary([field, secondField]), {
    invocations: 3, calls: 4, targets: 2, resolved: 2, unresolved: 0, external: 0,
  });
  assert.deepEqual(groupConsumed([field, secondField]).map(([name]) => name), ["stock::public", "store::public"]);
  assert.deepEqual(filterConsumed([field, secondField], { destination: "store::public" }), [field]);
});

test("filtering by caller, document, alias or operation narrows the evidence and preserves unowned symbols", () => {
  for (const q of ["loadcart", "CART.TS", "Totals.graphql", "total", "basket"]) {
    const rows = filterConsumed([field], { q, protocol: "graphql", operation: "query" });
    assert.deepEqual(rows[0].calls, [invocation]);
  }
  assert.deepEqual(filterConsumed([field], { q: "Root.Price" }), [field]);
  assert.deepEqual(filterConsumed([field], { unowned: true })[0].calls, [unowned]);
  assert.deepEqual(filterConsumed([field], { service: "basket" })[0].calls, [invocation]);
  assert.deepEqual(filterConsumed([field], { operation: "mutation" }), []);
});

test("mismatches stay unresolved, distinct from missing routes and external SDKs", () => {
  const unresolved = { ...field, id: "invalid", resolved: false, status: "unresolved", coordinate: "",
    calls: [{ ...invocation, reason: "unknown-field", attempted_coordinates: ["Root.missing"] }] };
  const missing = { ...unresolved, id: "missing", calls: [{ ...invocation, reason: "unknown-target" }] };
  const sdk = { ...field, id: "sdk", resolved: false, protocol: "sdk", status: "external" };
  const http = { ...field, id: "http", protocol: "http", method: "POST", operation_kind: "", path: "/cart",
    calls: [{ ...invocation, operation_kind: "" }] };
  const targets = [field, unresolved, missing, sdk, http];
  assert.deepEqual(filterConsumed(targets, { status: "mismatch", q: "Root.missing" }), [unresolved]);
  assert.deepEqual(filterConsumed(targets, { status: "unresolved" }), [unresolved, missing]);
  assert.deepEqual(filterConsumed(targets, { status: "external" }), [sdk]);
  assert.deepEqual(filterConsumed(targets, { protocol: "http", operation: "post" }), [http]);
});

test("consumed filters round-trip and opening a foreign graph follows its endpoint ownership", () => {
  const route = { kind: "consumed", repo: "shop / orders", service: "basket & more", protocol: "graphql",
    q: "LoadCart +", operation: "query", destination: "store::public", status: "resolved" };
  const restore = r => parseRoute(new URL(routeUrl(r), "http://localhost"));
  assert.deepEqual(restore(route), route);
  assert.deepEqual(restore(repositoryRoute(route, "")), {
    kind: "consumed", protocol: "graphql", q: "LoadCart +", operation: "query", status: "resolved",
  });
  assert.deepEqual(restore(resolveRoute({ kind: "api", id: field.id }, route, [], [])),
    { kind: "api", repo: "store", service: "public", id: field.id });
  const mismatch = { kind: "consumed", unowned: true, status: "mismatch" };
  assert.deepEqual(restore(mismatch), mismatch);
});

test("external HTTP and SDK targets stay separate from unresolved calls and retain plugin evidence", () => {
  const scoped = { ...invocation, operation_kind: "", plugin: "rest-bindings" };
  const external = { ...field, status: "external", resolved: false, protocol: "http", operation_kind: "",
    coordinate: "", provider: "Supplier", method: "PUT", path: "/items", calls: [scoped, { ...scoped, plugin: "" }] };
  const sdk = { ...external, id: "sdk", protocol: "sdk", provider: "Shipping" };
  assert.equal(address(external), "Supplier · /items");
  assert.deepEqual(filterConsumed([external, sdk], { q: "supplier" }), [external]);
  assert.deepEqual(filterConsumed([external, sdk], { status: "unresolved" }), []);
  assert.deepEqual(filterConsumed([external, sdk], {
    status: "external", protocol: "http", operation: "put", q: "REST-BINDINGS",
  }), [{ ...external, calls: [scoped] }]);
  assert.deepEqual(groupConsumed([external, sdk]), [["External dependencies", [external, sdk]]]);
});

test("live inventory encodes caller scope, demo inventory follows actual fixture calls", async t => {
  const visited = [];
  t.mock.method(globalThis, "fetch", async path => {
    visited.push(new URL(path, "http://localhost"));
    return { ok: true, json: async () => ({ targets: [] }) };
  });
  await fetchConsumed("shop / orders", "basket & more");
  await fetchConsumed();
  assert.equal(visited[0].pathname, "/api/v1/consumed");
  assert.deepEqual(Object.fromEntries(visited[0].searchParams), { repo_id: "shop / orders", service_id: "basket & more" });
  assert.equal(visited[1].search, "");
  const demo = await demoConsumed();
  assert.equal(demo.summary.calls, 4);
  assert.equal(demo.summary.unresolved, 1);
  assert.equal((await demoConsumed("", "checkout")).summary.resolved, 3);
  assert.equal((await demoConsumed("no-such-repo")).summary.targets, 0);
  assert.equal(visited.length, 2);
});

test("API detail preserves GraphQL document, alias and field positions even if other evidence is malformed", () => {
  const operation_location = JSON.stringify({ file: "cart.graphql", line: 4, column: 2 });
  const selections = JSON.stringify([{ file: "fields.graphql", line: 7, column: 3, alias: "total", conditional: true }]);
  assert.deepEqual(graphLocations({ operation_location, selections }), [
    "Document · cart.graphql:4:2", "Field as total (conditional) · fields.graphql:7:3",
  ]);
  assert.deepEqual(graphLocations({ operation_location, selections: "bad-json" }), ["Document · cart.graphql:4:2"]);
  assert.deepEqual(graphLocations(), []);
});
