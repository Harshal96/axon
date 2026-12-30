import test from "node:test";
import assert from "node:assert/strict";
import { callExplanation, selectWorkspaceLink, workspaceMap } from "../base/workspace.ts";
import { parseRoute, resolveRoute, routeUrl } from "../base/routing.ts";
import { indexOrigin, serviceOwner } from "../base/utils.ts";
import { fetchWorkspace } from "../src/lib/live-client.ts";
import { fetchWorkspace as demoWorkspace } from "../src/lib/demo-client.ts";

const repo = name => ({
  kind: "repo", id: `repo::${name}`, repo_id: name, service_id: "", label: name, graph_status: "complete",
});
const api = (name, path, service = "common") => ({
  kind: "api", id: `endpoint::${name}::${service}::GET:${path}`, repo_id: name, service_id: service,
  label: `GET ${path}`, handled: true,
});
const call = (from, target, line = 7) => ({
  source_ids: from.map(n => n.id), target_id: target.id, file: "lib/task.py", line, caller: "run",
  repo_id: from[0]?.repo_id || "worker", service_id: from[0]?.service_id || "jobs",
  caller_id: "symbol::lib/task.py::run", rule: "client:configured", confidence: "INFERRED",
});

test("all repositories stay visible, including standalone, partial and disconnected projects", () => {
  const repos = Array.from({ length: 9 }, (_, i) => repo(`project-${i}`));
  const target = api("project-4", "/run");
  const data = {
    nodes: [...repos, { ...repo("worker"), graph_status: "partial", file_degraded: 2 }, target],
    calls: [call([], target)],
  };
  const map = workspaceMap(data, { kind: "workspace" });
  assert.equal(map.left.length, 10);
  assert.equal(map.right.length, 10);
  assert.equal(map.edges.length, 1);
  assert.equal(map.edges[0].from.status, "partial (2)");
  assert.equal(map.edges[0].from.id, "repo::worker");
  assert.equal(map.edges[0].to.id, "repo::project-4");
  assert.equal(map.groups.get("repo::project-2").incoming, 0);
  assert.deepEqual(map.evidence[0].sources, []);
  const empty = workspaceMap(data, { kind: "workspace", to: "repo::project-2", upstream: true });
  assert.deepEqual(empty.right.map(g => g.id), ["repo::project-2"]);
  assert.equal(empty.evidence.length, 0);
});

test("one shared site retains its source APIs and counts once per directed group pair", () => {
  const a = api("a", "/get"), b = api("a", "/set"), c = api("a", "/get", "admin"), d = api("b", "/get");
  const data = { nodes: [a, b, c, d], calls: [call([a, b, c], d), call([b], d, 14)] };
  const repoMap = workspaceMap(data, { kind: "workspace" });
  assert.equal(repoMap.edges.length, 1);
  assert.equal(repoMap.edges[0].count, 2);
  const map = workspaceMap(data, { kind: "workspace", group: "service", from: "service::a::common", to: "service::b::common" });
  assert.equal(map.edges.length, 2);
  assert.equal(map.groups.get("service::b::common").incoming, 2);
  assert.deepEqual(map.evidence.map(s => s.sources), [[a, b], [b]]);
  assert.deepEqual(map.evidence.map(s => s.call.line), [7, 14]);
  assert.deepEqual(workspaceMap(data, { kind: "workspace", from: "repo::deleted" }).evidence, []);
});

test("upstream filtering joins exact API IDs and terminates on cycles", () => {
  const a = api("a", "/run"), b = api("b", "/run"), c = api("c", "/run");
  const unrelated = api("b", "/unrelated"), d = api("d", "/run");
  const data = {
    nodes: [a, b, c, unrelated, d],
    calls: [call([a], b), call([b], c), call([d], unrelated), call([b], a), call([], a)],
  };
  const route = { kind: "workspace", to: "repo::c" };
  assert.deepEqual(workspaceMap(data, route).evidence.map(s => s.call), [data.calls[1]]);
  const map = workspaceMap(data, { ...route, upstream: true });
  assert.deepEqual(map.evidence.map(s => [s.target.id, s.depth]), [[c.id, 0], [b.id, 1], [a.id, 2], [a.id, 2]]);
  assert.ok(!map.left.some(n => n.repo === "d"));
});

test("search preserves endpoint identity and separates indexed targets from external providers and unknowns", () => {
  const a = api("a", "/run"), b = api("sql", "/query");
  const provider = { kind: "external", service_id: "", repo_id: "", id: "external::a", label: "connect", provider: "sql" };
  const unknown = { kind: "unresolved", service_id: "", repo_id: "", id: "external::b", label: "GET /query" };
  const data = { nodes: [a, b, provider, unknown], calls: [call([a], b), call([a], provider), call([a], unknown)] };
  const route = { kind: "workspace", q: "SQL" };
  const map = workspaceMap(data, route);
  assert.deepEqual(map.edges.map(edge => edge.to.id), ["repo::sql", "provider::sql"]);
  assert.deepEqual(workspaceMap(data, { ...route, to: "repo::sql" }).evidence.map(s => s.target), [b]);
  assert.equal(workspaceMap(data, { ...route, q: "unresolved" }).edges[0].to.kind, "unresolved");
});

test("workspace links round trip independently of the previous repository scope", () => {
  const route = { kind: "workspace", group: "service", to: "service::team/a::billing & orders", q: "/v2", upstream: true };
  assert.deepEqual(resolveRoute(route, { kind: "services", repo: "b" }, [], []), route);
  assert.deepEqual(parseRoute(new URL(routeUrl(route), "http://localhost")), route);
});

test("service names and qualified IDs preserve both directions under either grouping", () => {
  const a = api("a", "/run"), b = api("b", "/run", "lake"), c = api("c", "/run");
  const service = { kind: "service", id: "service::b::lake", label: "Data Platform", repo_id: "b", service_id: "lake" };
  const data = { nodes: [a, b, c, service], calls: [call([a], b), call([b], c), call([a], c)] };
  for (const q of ["Data Platform", "b::lake"]) {
    for (const group of ["repo", "service"]) {
      const map = workspaceMap(data, { kind: "workspace", group, q });
      assert.deepEqual(map.evidence.map(s => s.call), data.calls.slice(0, 2));
    }
  }
});

test("opening a traced edge outside the original search keeps its evidence", () => {
  const a = api("a", "/run"), b = api("b", "/run"), c = api("ledger", "/entries");
  const data = { nodes: [a, b, c], calls: [call([a], b), call([b], c)] };
  const trace = { kind: "workspace", q: "ledger", to: "repo::ledger", upstream: true };
  const parent = workspaceMap(data, trace).edges.find(e => e.from.repo === "a");
  const selected = selectWorkspaceLink(trace, parent.from.id, parent.to.id);
  assert.deepEqual(workspaceMap(data, selected).evidence.map(s => s.call), [data.calls[0]]);
});

test("call explanations qualify historical and unresolved matches", () => {
  const target = api("b", "/run"), site = call([], target);
  assert.match(callExplanation(site, target), /configured client/);
  assert.match(callExplanation({ ...site, pinned_legacy: true }, target), /Historical/);
  assert.match(callExplanation(site, { kind: "unresolved" }), /could not confirm/);
});

test("workspace graph uses one snapshot request and the demo derives its own calls", async () => {
  const original = globalThis.fetch;
  const urls = [];
  globalThis.fetch = async url => { urls.push(url); return { ok: true, json: async () => ({ publication_id: "p" }) }; };
  try {
    assert.deepEqual(await fetchWorkspace(), { publication_id: "p" });
    const map = workspaceMap(await demoWorkspace(), { kind: "workspace", group: "service" });
    assert.equal(map.evidence.length, 4);
    assert.equal(map.groups.get("service::fixture-monorepo::payment").incoming, 2);
    assert.deepEqual(urls, ["/api/v1/workspace-graph"]);
  } finally { globalThis.fetch = original; }
});

test("plugin calls retain provenance, external HTTP and schema failures have distinct explanations", () => {
  const target = api("stock", "/items");
  const plugin = { ...call([], target), service_id: "", plugin: "client-bindings" };
  const native = { ...call([], target), plugin: "" };
  const data = { nodes: [target], calls: [native, plugin], index_plugins: ["client-bindings"] };
  const map = workspaceMap(data, { kind: "workspace", q: "Bindings", group: "service" });
  assert.deepEqual(map.evidence.map(row => row.call), [plugin]);
  assert.equal(map.edges[0].from.kind, "unowned");
  assert.equal(serviceOwner(plugin.repo_id, plugin.service_id), "worker::No service");
  assert.equal(indexOrigin(plugin.plugin), "Plugin · client-bindings");
  assert.equal(indexOrigin(native.plugin), "Native");
  assert.equal(indexOrigin(undefined), "");
  assert.match(callExplanation(native, { kind: "external" }), /external provider/);
  assert.match(callExplanation({ ...native, rule: "unresolved:graphql-unknown-field" },
    { kind: "unresolved" }), /indexed GraphQL schema/);
});

test("async flows group by exact symbol owners, separately from API calls and upstream traversal", () => {
  const a = api("shop", "/submit"), b = api("stock", "/reserve");
  const queue = {
    source_id: "symbol::shop::send", source_repo: "shop", source_service: "common",
    target_id: "symbol::stock::receive", target_repo: "stock", target_service: "common",
    channel: "shipments", kind: "queue", rule: "channel", plugin: "queue-bindings",
    file: "dispatch.ts", line: 4, target_file: "worker.ts", target_line: 14,
  };
  const job = { ...queue, kind: "job", channel: "refresh", source_service: "", target_service: "batch",
    source_id: "symbol::shop::enqueue", target_id: "symbol::stock::update", target_file: "batch.ts" };
  const data = { nodes: [a, b], calls: [call([b], a)], async_flows: [queue, job] };
  const apiMap = workspaceMap(data, { kind: "workspace", to: "repo::shop", upstream: true });
  assert.deepEqual(apiMap.flowEvidence, []);
  assert.equal(apiMap.edges[0].from.repo, "stock");
  const route = { kind: "workspace", flow: "async" };
  const map = workspaceMap(data, route);
  assert.deepEqual(map.evidence, []);
  assert.deepEqual(map.flowEvidence, [queue, job]);
  assert.deepEqual(map.edges.map(e => [e.from.id, e.to.id, e.count]), [["repo::shop", "repo::stock", 2]]);
  const byService = { ...route, group: "service" };
  const selected = selectWorkspaceLink(byService, "unowned::shop", "service::stock::batch");
  assert.deepEqual(workspaceMap(data, selected).flowEvidence, [job]);
  for (const q of ["SHIPMENTS", "worker.ts", "shop::common", "stock::receive"]) {
    assert.deepEqual(workspaceMap(data, { ...byService, q }).flowEvidence, [queue]);
  }
  const url = new URL(routeUrl({ ...selected, q: "queue-bindings" }), "http://localhost");
  url.searchParams.set("upstream", "true");
  assert.deepEqual(parseRoute(url), { ...selected, q: "queue-bindings" });
  assert.deepEqual(workspaceMap({ ...data, async_flows: undefined }, route).edges, []);
  const sameService = { ...queue, target_repo: "shop", target_id: "symbol::shop::receive" };
  const handoff = workspaceMap({ ...data, async_flows: [sameService] },
    selectWorkspaceLink(byService, "service::shop::common", "service::shop::common"));
  assert.deepEqual(handoff.flowEvidence, [sameService]);
  assert.equal(handoff.edges[0].from, handoff.edges[0].to);
  assert.equal(handoff.edges[0].from.outgoing, 1);
  assert.equal(handoff.edges[0].to.incoming, 1);
});

test("service grouping keeps standalone projects visible and shared code searchable without adding extra groups", () => {
  const target = api("inventory", "/items");
  const nodes = [repo("shared"), repo("library"), repo("inventory"), target];
  const data = { nodes, calls: [{ ...call([], target), service_id: "", repo_id: "shared" }] };
  const route = { kind: "workspace", group: "service" };
  const map = workspaceMap(data, route);
  assert.deepEqual(map.left.map(g => g.id), ["service::inventory::common", "unowned::library", "unowned::shared"]);
  assert.equal(map.groups.get("unowned::library").outgoing, 0);
  assert.equal(workspaceMap(data, { ...route, q: "no service" }).evidence.length, 1);
});
