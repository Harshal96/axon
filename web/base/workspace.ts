import type { Route, WorkspaceAsyncFlow, WorkspaceCall, WorkspaceGraph, WorkspaceNode } from "./types.ts";
import { schemaMismatch } from "./consumed.ts";
import { serviceOwner } from "./utils.ts";

export type WorkspaceRoute = Extract<Route, { kind: "workspace" }>;

export interface Group {
  id: string;
  label: string;
  repo: string;
  service: string;
  kind: "repo" | "service" | "external" | "unresolved" | "unowned";
  status: string;
  apis: number;
  incoming: number;
  outgoing: number;
}

export interface Connection {
  from: Group;
  to: Group;
  count: number;
}

interface Site {
  call: WorkspaceCall;
  sources: WorkspaceNode[];
  target: WorkspaceNode;
  depth: number;
}

export function callExplanation(call: WorkspaceCall, target: WorkspaceNode): string {
  if (call.pinned_legacy) return "Historical link. Reindex the caller to check this match.";
  const rule = call.rule;
  if (target.kind === "unresolved") {
    if (rule.startsWith("unresolved:graphql-") && schemaMismatch({ reason: rule.slice("unresolved:graphql-".length) }))
      return "The operation does not match the indexed GraphQL schema.";
    if (rule.includes("ambiguous")) return "Several destinations match this call.";
    if (rule.includes("dynamic")) return "Part of this call is computed at runtime.";
    return "The index could not confirm a destination for this call.";
  }
  if (target.kind === "external") return "The call points to an external provider.";
  if (rule.startsWith("base-url:")) return "The configured base URL and route match this API.";
  if (rule.startsWith("client:")) return "A configured client links this call to the service.";
  if (rule.startsWith("manual:")) return "A manual mapping declares this call.";
  if (rule.startsWith("path-fallback:")) return "The route matches, but the base URL is unconfirmed.";
  if (rule.startsWith("match:method+path")) return "The HTTP method and route template match.";
  if (rule.startsWith("match:literal-param")) return "A path segment fits a route parameter.";
  if (rule.startsWith("match:operationId")) return "The client method matches an API operation ID.";
  if (/^graphql:(apollo|axios|fetch)-field$/.test(rule)) return "The GraphQL operation selects this root field.";
  return "";
}

export function selectWorkspaceLink(route: WorkspaceRoute, from?: string, to?: string): WorkspaceRoute {
  // Upstream expansion can show edges outside the original search. Preserve
  // the trace in browser history, but don't hide the newly selected edge.
  const q = route.upstream && (from || to) ? undefined : route.q;
  return { kind: "workspace", group: route.group, flow: route.flow, q, from, to };
}

type Owner = Pick<WorkspaceNode, "repo_id" | "service_id">;

/** Aggregate call sites for display only. Reachability always joins exact API IDs. */
export function workspaceMap(data: WorkspaceGraph, route: WorkspaceRoute) {
  const nodes = new Map(data.nodes.map(n => [n.id, n]));
  const groups = new Map<string, Group>();
  const statuses = new Map(data.nodes.filter(n => n.kind === "repo").map(n => [n.repo_id,
    n.graph_status === "partial" && n.file_degraded ? `partial (${n.file_degraded})` : n.graph_status]));
  const serviceView = route.group === "service";
  const query = route.q?.trim().toLowerCase() || "";
  const matches = (...values: string[]) => !query || values.some(s => s.toLowerCase().includes(query));
  const matchesScope = (n: Owner) => {
    if (!query) return true;
    if (!n.repo_id) return false;
    const qualified = serviceOwner(n.repo_id, n.service_id);
    return matches(qualified, nodes.get(`service::${qualified}`)?.label || "");
  };
  const owner = (n: Owner) => {
    const repo = n.repo_id, service = serviceView ? n.service_id : "";
    const kind = !repo || (serviceView && !service) ? "unowned" : service ? "service" : "repo";
    const id = service ? `service::${repo}::${service}` : `${kind}::${repo}`;
    if (!groups.has(id)) groups.set(id, {
      id, repo, service, kind, status: statuses.get(repo) || "unknown", apis: 0, incoming: 0, outgoing: 0,
      label: service ? `${repo}::${service}` : repo || "Unknown repository",
    });
    return groups.get(id)!;
  };
  const destination = (n: WorkspaceNode) => {
    if (n.kind === "api") return owner(n);
    const known = n.kind === "external";
    const id = known ? `provider::${n.provider}` : "unresolved";
    if (!groups.has(id)) groups.set(id, {
      id, repo: "", service: "", status: "", apis: 0, incoming: 0, outgoing: 0,
      label: known ? n.provider || "External" : "Unresolved", kind: known ? "external" : "unresolved",
    });
    return groups.get(id)!;
  };

  const visible = new Set<Group>();
  const asyncMode = route.flow === "async";
  // Service grouping still needs a row for a standalone project. Avoid
  // creating an extra empty row for every project with assigned services.
  const serviceRepos = new Set(data.nodes.filter(n => n.service_id).map(n => n.repo_id));
  for (const n of data.nodes) {
    if (n.kind === "external" || n.kind === "unresolved"
      || (serviceView && n.kind === "repo" && serviceRepos.has(n.repo_id))) continue;
    const group = owner(n);
    if (n.kind === "api") group.apis++;
    if (!asyncMode && (matches(group.label, n.label) || matchesScope(n))) visible.add(group);
  }

  const incoming = new Map<string, WorkspaceCall[]>();
  const sites: Site[] = [];
  const seen = new Set<WorkspaceCall>();
  const include = (call: WorkspaceCall, depth = 0) => {
    const target = nodes.get(call.target_id);
    if (!target || seen.has(call)) return;
    const to = destination(target);
    if (!depth && route.upstream && to.id !== route.to) return;

    let sources = call.source_ids.flatMap(id => nodes.get(id) ?? []);
    const full = depth || matches(to.label, target.label, call.caller, call.file, call.rule, call.plugin || "")
      || matchesScope(target) || matchesScope(call);
    if (!full) {
      sources = sources.filter(n => matches(n.label) || matchesScope(n));
      if (!sources.length) return;
    }
    seen.add(call);
    sites.push({ call, target, sources, depth });
  };
  for (const call of asyncMode ? [] : data.calls) {
    if (route.upstream) {
      const rows = incoming.get(call.target_id) || [];
      rows.push(call);
      incoming.set(call.target_id, rows);
    }
    include(call);
  }
  if (!asyncMode && route.upstream) {
    visible.clear();
    const selected = route.to && groups.get(route.to);
    if (selected) visible.add(selected);
    // The growing array is a breadth-first queue. A shared helper or a cycle
    // can have several paths to the destination, so visit each API once.
    const visited = new Set<string>();
    for (const { sources, depth } of sites) {
      for (const source of sources) {
        if (visited.has(source.id)) continue;
        visited.add(source.id);
        for (const parent of incoming.get(source.id) || []) include(parent, depth + 1);
      }
    }
  }

  const connections = new Map<string, Connection>();
  const connect = (callers: Set<Group>, to: Group) => {
    visible.add(to);
    to.incoming++;
    for (const from of callers) {
      visible.add(from);
      from.outgoing++;
      const key = JSON.stringify([from.id, to.id]);
      const edge = connections.get(key) || { from, to, count: 0 };
      edge.count++;
      connections.set(key, edge);
    }
    const from = route.from ? groups.get(route.from) : undefined;
    return (!route.to || to.id === route.to) && (!route.from || (from && callers.has(from)));
  };
  const evidence: Site[] = [];
  for (const site of sites) {
    const { sources, call, target } = site;
    // A site may belong to multiple APIs (even in different services).
    // Count it once per directed group pair, and once in the evidence list.
    const callers = sources.length ? new Set(sources.map(owner)) : new Set([owner(call)]);
    if (connect(callers, destination(target)) || route.upstream) {
      evidence.push(!route.upstream && route.from
        ? { ...site, sources: sources.filter(n => owner(n).id === route.from) } : site);
    }
  }
  // Async flows join symbols. They never create API calls or upstream reachability.
  const flowEvidence: WorkspaceAsyncFlow[] = [];
  for (const flow of asyncMode ? data.async_flows ?? [] : []) {
    const source = { repo_id: flow.source_repo, service_id: flow.source_service };
    const target = { repo_id: flow.target_repo, service_id: flow.target_service };
    if (!matchesScope(source) && !matchesScope(target) &&
      !matches(flow.kind, flow.channel, flow.rule, flow.plugin, flow.file, flow.target_file,
        flow.source_id, flow.target_id)) continue;
    if (connect(new Set([owner(source)]), owner(target))) flowEvidence.push(flow);
  }
  const internal = [...visible].filter(g => g.kind !== "external" && g.kind !== "unresolved")
    .sort((a, b) => a.label.localeCompare(b.label));
  const outside = [...visible].filter(g => g.kind === "external" || g.kind === "unresolved")
    .sort((a, b) => a.label.localeCompare(b.label));
  return { left: internal, right: [...internal, ...outside], groups, edges: [...connections.values()], evidence, flowEvidence };
}

export type WorkspaceMap = ReturnType<typeof workspaceMap>;
