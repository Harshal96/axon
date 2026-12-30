/* One invocation can select several GraphQL fields. Keep target, edge and
 * invocation counts separate even after filtering by caller or operation. */
import type { ConsumedApis, ConsumedCall, ConsumedFilters, ConsumedTarget, TargetStatus } from "./types.ts";

export function invocationCount(calls: ConsumedCall[]) {
  return new Set(calls.map(c => JSON.stringify([c.symbol_id, c.file, c.line, c.column]))).size;
}

export function consumedSummary(targets: ConsumedTarget[]): ConsumedApis["summary"] {
  const calls = targets.flatMap(t => t.calls);
  const counts = { resolved: 0, external: 0, unresolved: 0 };
  for (const target of targets) counts[target.status]++;
  return { ...counts, targets: targets.length, calls: calls.length, invocations: invocationCount(calls) };
}

export function destination(t: ConsumedTarget) {
  if (t.status === "external") return "External dependencies";
  if (t.status === "unresolved") return "Unresolved calls";
  return [t.repo_id, t.service_id].filter(Boolean).join("::") || "Unknown destination";
}

export function address(t: ConsumedTarget) {
  if (t.status === "external" && t.provider && t.path) return `${t.provider} · ${t.path}`;
  return t.coordinate || t.path || t.name || t.id;
}

export function operationKind(t: ConsumedTarget) {
  return (t.operation_kind || t.method).toLowerCase();
}

export function schemaMismatch(c: Pick<ConsumedCall, "reason">) {
  return ["invalid-document", "unknown-field", "unknown-root"].includes(c.reason);
}

function matchesCall(c: ConsumedCall, q: string) {
  return [c.repo_id, c.service_id, c.symbol, c.file, c.via, c.operation, c.operation_file,
    c.selection_file, c.reason, c.diagnostic, c.rule, c.plugin, ...c.attempted_coordinates,
    ...c.selections.flatMap(s => [s.alias, s.file])].join(" ").toLowerCase().includes(q);
}

/** Return only matching sites for a source-level search. A matching target
 * includes all its sites in the selected service and operation scope. */
export function filterConsumed(targets: ConsumedTarget[], f: ConsumedFilters): ConsumedTarget[] {
  const q = f.q?.trim().toLowerCase() || "";
  const result: ConsumedTarget[] = [];
  for (const t of targets) {
    if (f.protocol && t.protocol !== f.protocol) continue;
    if (f.destination && destination(t) !== f.destination) continue;
    if (f.status && t.status !== (f.status === "mismatch" ? "unresolved" : f.status)) continue;
    const match = !q || [t.name, t.provider, t.method, t.path, t.coordinate, t.protocol, t.operation_kind,
      destination(t), t.repo_id, t.service_id, t.reason].join(" ").toLowerCase().includes(q);
    const calls = t.calls.filter(c =>
      (!f.service || f.service === c.service_id)
      && (!f.unowned || !c.service_id)
      && (!f.operation || (c.operation_kind || operationKind(t)).toLowerCase() === f.operation)
      && (f.status !== "mismatch" || (t.protocol === "graphql" && schemaMismatch(c)))
      && (match || matchesCall(c, q)));
    if (calls.length) result.push({ ...t, calls });
  }
  return result;
}

const order: Record<TargetStatus, number> = { resolved: 0, external: 1, unresolved: 2 };
export function groupConsumed(targets: ConsumedTarget[]) {
  const groups = new Map<string, ConsumedTarget[]>();
  for (const t of targets) {
    const key = destination(t);
    const group = groups.get(key) ?? [];
    group.push(t);
    groups.set(key, group);
  }
  return [...groups].sort(([a, first], [b, second]) =>
    order[first[0].status] - order[second[0].status] || a.localeCompare(b));
}

export function locationLabel(file: string, line: number, column: number) {
  return file ? [file, line || "", column || ""].filter(Boolean).join(":") : "";
}

/** Older API detail snapshots store GraphQL locations as optional JSON strings. */
export function graphLocations(props: Record<string, string> = {}) {
  const result: string[] = [];
  for (const field of ["operation_location", "selections"]) {
    if (!props[field]) continue;
    let value: unknown;
    try { value = JSON.parse(props[field]); } catch { continue; }
    for (const site of Array.isArray(value) ? value : [value]) {
      if (!site || typeof site.file !== "string" || !site.file) continue;
      const location = locationLabel(site.file, Number(site.line), Number(site.column));
      const label = field === "operation_location" ? "Document" : "Field";
      const alias = typeof site.alias === "string" && site.alias ? ` as ${site.alias}` : "";
      result.push(`${label}${alias}${site.conditional === true ? " (conditional)" : ""} · ${location}`);
    }
  }
  return result;
}
