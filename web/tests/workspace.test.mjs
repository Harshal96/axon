import test from "node:test";
import assert from "node:assert/strict";
import { callExplanation, selectWorkspaceLink, workspaceMap } from "../base/workspace.ts";
import { parseRoute, resolveRoute, routeUrl } from "../base/routing.ts";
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
