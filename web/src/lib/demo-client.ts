/* Demo-build data source: serves the fixture dataset from demo.ts.
   Only reachable in the demo build (`vite --mode demo`), where the
   @client alias points here instead of live-client.ts. The main build
   never imports this module, so no demo data ships in it.
   Signatures are pinned to the live client with type-only imports. */
import type * as Live from "./live-client.ts";
import type { WorkspaceNode } from "../../base/types.ts";
import { DEMO_APIS, DEMO_CALLS, DEMO_EXTERNAL, DEMO_SERVICES, DEMO_SYMBOLS, demoGraph } from "./demo.ts";

export type AskEngine = Live.AskEngine;

export const probe: typeof Live.probe = async () => true;

export const fetchServices: typeof Live.fetchServices = async () => DEMO_SERVICES;

export const fetchApis: typeof Live.fetchApis = async (service = "", q = "", repo = "") =>
  DEMO_APIS.filter((a) =>
    (!service || a.service_id === service)
    && (!repo || a.repo_id === repo)
    && (!q || (a.props.path + " " + (a.props.operation_id ?? "") + " " + a.service_id)
      .toLowerCase().includes(q.toLowerCase())));

export const fetchWorkspace: typeof Live.fetchWorkspace = async () => {
  const repo = DEMO_SERVICES[0].repo_id;
  const nodes: WorkspaceNode[] = [{ id: `repo::${repo}`, kind: "repo", repo_id: repo, label: repo,
    service_id: "", graph_status: "complete", provider: "", handled: false }];
  for (const n of [...DEMO_SERVICES, ...DEMO_APIS, DEMO_EXTERNAL]) {
    nodes.push({ id: n.id, label: n.name, repo_id: n.repo_id, service_id: n.service_id,
      kind: n.kind === "Service" ? "service" : n.kind === "ApiEndpoint" ? "api" : "unresolved",
      handled: n.kind === "ApiEndpoint" && n.props.source !== "spec", provider: "", graph_status: "" });
  }
  const calls = DEMO_CALLS.map(c => {
    const source = DEMO_APIS.find(a => a.props.path === c.fromPath && a.props.method === c.fromMethod)!;
    const symbol = DEMO_SYMBOLS.find(s => s.props.qualified === (c.via || source.props.operation_id))!;
    return { source_ids: [source.id], target_id: c.toId, caller_id: symbol.id, caller: symbol.props.qualified,
      repo_id: symbol.repo_id, service_id: symbol.service_id, file: symbol.file, line: symbol.line_start,
      rule: "demo", confidence: "MANUAL" };
  });
  return { publication_id: "demo", nodes, calls, limitations: [] };
};

export const fetchGraph: typeof Live.fetchGraph = async (endpointId) => demoGraph(endpointId);

export const fetchView: typeof Live.fetchView = async (endpointId) => {
  const g = demoGraph(endpointId);
  const ep = g.endpoint;
  if (!ep || ep.id !== endpointId) throw Object.assign(new Error("endpoint not found"), { status: 404 });
  const inbound = new Set(
    g.edges.filter((e) => e.kind === "CALLS_API" && e.to_id === ep.id).map((e) => e.from_id));
  const outboundIds = new Set(
    g.edges.filter((e) => e.kind === "CALLS_API" && e.to_id !== ep.id).map((e) => e.to_id));
  return { graph: g, detail: {
    endpoint: ep,
    handler: g.nodes.find((n) => n.kind === "Symbol"
      && n.props.qualified === ep.props.operation_id) ?? null,
    outbound: g.nodes.filter((n) => outboundIds.has(n.id)),
    callers: g.nodes.filter((n) => inbound.has(n.id)),
    deprecatable: inbound.size === 0,
  } };
};

export const fetchFunctionApis: typeof Live.fetchFunctionApis = async (q) => {
  const hit = DEMO_SYMBOLS
    .filter((s) => s.name.toLowerCase().includes(q.toLowerCase()));
  return hit.map((symbol) => ({
    symbol,
    apis: DEMO_APIS.filter((a) => a.props.operation_id === symbol.name),
  }));
};

export const ask: typeof Live.ask = async () => ({
  answer: "Demo build: start the Axon API (uv run axon-server), index a repo, and use the main build to ask real questions. Deterministic questions need no model.",
  summary: "Start the Axon API and index a repository to ask questions.",
  rows: [], blind_spots: [], bindings: [],
  intent: "demo", citations: [], evidence: [], cypher: "",
  model_used: false, grounded: true,
});

const needsLiveApi = (what: string) => async (): Promise<never> => {
  throw new Error(`${what} needs the live Axon API — this is the demo build.`);
};

export const indexRepo: typeof Live.indexRepo = needsLiveApi("Indexing");
export const impact: typeof Live.impact = needsLiveApi("PR impact");
export const onboard: typeof Live.onboard = needsLiveApi("Onboarding");

export const recheckApi: typeof Live.recheckApi = needsLiveApi("Re-checking an API");
export const previewCorrection: typeof Live.previewCorrection = needsLiveApi("Correction preview");
export const applyCorrection: typeof Live.applyCorrection = needsLiveApi("Applying a correction");
export const fetchIndexJob: typeof Live.fetchIndexJob = needsLiveApi("Index jobs");

export const fetchFunctions: typeof Live.fetchFunctions = async (query = {}) => {
  const { demoFunctions } = await import("./demo-functions.ts");
  return demoFunctions({ hide_handlers: true, ...query });
};
export const fetchFunctionDetail: typeof Live.fetchFunctionDetail = async id => {
  const { demoFunctionDetail } = await import("./demo-functions.ts");
  return demoFunctionDetail(id);
};
