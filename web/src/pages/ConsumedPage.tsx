/* Caller-scoped inventory, including clients with no exposed endpoints. */
import { useEffect, useMemo, useState } from "react";
import { ArrowUpRight, ChevronDown, ChevronRight } from "lucide-react";
import { Button, Card, Chip, EmptyState, MethodChip, Page, PageHeader, Pill, Section } from "@components";
import {
  address, consumedSummary, filterConsumed, groupConsumed, invocationCount, locationLabel,
  operationKind, schemaMismatch,
} from "@base/consumed";
import { functionRoute } from "@base/routing";
import { evidenceLabel, indexOrigin, serviceOwner } from "@base/utils";
import type { ConsumedCall, ConsumedFilters, ConsumedTarget, GNode, Route } from "@base/types";
import * as api from "@client";

type Scope = Extract<Route, { kind: "consumed" }>;
interface Navigation { go: (route: Route, replace?: boolean) => void; openApi: (id: string) => void }
const count = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;
const protocolLabel = (value: string) => value === "graphql" ? "GraphQL" : value.toUpperCase();
const operationLabel = (value: string) => ["query", "mutation", "subscription"].includes(value)
  ? value[0].toUpperCase() + value.slice(1) : value.toUpperCase();

function Site({ call: c, go }: { call: ConsumedCall; go: Navigation["go"] }) {
  const location = locationLabel(c.file, c.line, c.column);
  const operation = locationLabel(c.operation_file, c.operation_line, c.operation_column);
  const caller = c.symbol || "Unknown caller";
  return <li className="consumed-site wrap-anywhere">
    <div>
      <div className="row wrap">
        <span className="muted">{serviceOwner(c.repo_id, c.service_id)}</span>
        {c.symbol_id ? <button className="consumed-symbol mono"
          onClick={() => go(functionRoute({ id: c.symbol_id, repo_id: c.repo_id }))}>
          {caller} <ArrowUpRight size={12} aria-hidden /></button> : <span>{caller}</span>}
        {c.via && <Chip>{c.via}</Chip>}
        {c.conditional_invocation && <Chip mono={false}>Conditional call</Chip>}
      </div>
      <div className="mono muted">{location || "Unknown source location"}</div>
    </div>
    <div>
      {c.operation && <strong className="mono">{c.operation}</strong>}
      {operation && <div className="muted">Document · <span className="mono">{operation}</span></div>}
      {c.selections.map((s, i) => <div key={i} className="muted">
        Field{s.alias && ` as ${s.alias}`}{s.conditional && " (conditional)"} ·{" "}
        <span className="mono">{locationLabel(s.file, s.line, s.column)}</span>
      </div>)}
      {c.attempted_coordinates.length > 0 && <div>Attempted · {c.attempted_coordinates.join(", ")}</div>}
      {c.diagnostic && <div className="t-risk">{c.diagnostic}</div>}
      <div className="dim">{[indexOrigin(c.plugin), c.rule && evidenceLabel(c.rule), c.routing_rule, c.confidence]
        .filter(Boolean).join(" · ")}</div>
    </div>
  </li>;
}

function Target({ target: t, go, openApi }: { target: ConsumedTarget } & Navigation) {
  const [open, setOpen] = useState(false);
  const kind = operationKind(t);
  const mismatch = t.status === "unresolved" && t.protocol === "graphql" && t.calls.some(schemaMismatch);
  const reason = t.reason.replaceAll("-", " ");
  const label = address(t);
  const operations = [...new Set(t.calls.map(c => c.operation || c.symbol).filter(Boolean))];
  const summary = t.resolved ? operations[0] : mismatch ? "Schema mismatch" : reason;
  const intended = !t.resolved && [t.repo_id, t.service_id].filter(Boolean).join("::");
  return <div className="consumed-target">
    <div className="row trow">
      <button className="consumed-toggle grow" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? <ChevronDown size={15} aria-hidden /> : <ChevronRight size={15} aria-hidden />}
        <span className="row wrap">
          {t.protocol === "graphql"
            ? <Chip tone={kind === "mutation" ? "accent" : "info"}>{kind ? operationLabel(kind) : "GraphQL"}</Chip>
            : <MethodChip method={(kind || t.protocol).toUpperCase()} />}
          <span className="mono wrap-anywhere">{label}</span>
        </span>
        <span className={t.status === "unresolved" ? "t-risk truncate" : "muted truncate"} title={summary}>
          {summary}{t.resolved && operations.length > 1 && ` +${operations.length - 1}`}
        </span>
        <span className="muted">{count(invocationCount(t.calls), "site")}</span>
      </button>
      {t.resolved && <Button variant="ghost" size="sm" aria-label={`Open graph for ${label} in ${t.repo_id}::${t.service_id}`}
        onClick={() => openApi(t.id)}>Graph <ArrowUpRight size={13} aria-hidden /></Button>}
    </div>
    {open && <div className="consumed-evidence t-sm">
      <div className="row wrap muted">
        <Chip>{protocolLabel(t.protocol)}</Chip>
        {intended && <span>Intended destination · {intended}</span>}
        {reason && reason !== "resolved" && <span>{reason}</span>}
      </div>
      <ul>{t.calls.map((call, i) => <Site key={i} call={call} go={go} />)}</ul>
    </div>}
  </div>;
}

function Destination({ name, targets, go, openApi }: {
  name: string; targets: ConsumedTarget[];
} & Navigation) {
  const [limit, setLimit] = useState(100);
  const summary = consumedSummary(targets);
  return <Section title={name} sub={`· ${count(targets.length, "target")} · ${count(summary.invocations, "call site")}`}>
    <Card className="consumed-list">
      {targets.slice(0, limit).map(t => <Target key={t.id} target={t} go={go} openApi={openApi} />)}
      {limit < targets.length && <Button size="sm" onClick={() => setLimit(limit + 100)}>
        Show {Math.min(100, targets.length - limit)} more</Button>}
    </Card>
  </Section>;
}

export function ConsumedPage({ route, services, go, openApi }: {
  route: Scope; services: GNode[];
} & Navigation) {
  const [targets, setTargets] = useState<ConsumedTarget[]>();
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let live = true;
    setError("");
    api.fetchConsumed(route.repo, route.service)
      .then(result => { if (live) setTargets(result.targets); })
      .catch(err => { if (live) setError(err.message || "Request failed"); });
    return () => { live = false; };
  }, [route.repo, route.service, retry]);

  return <Page className="consumed">
    <PageHeader title="APIs consumed" sub={route.service || (route.unowned ? "Callers with no service" : route.repo || "All repositories")}
      actions={<Button onClick={() => go({ kind: "apis", service: route.service })}>API catalog</Button>} />
    {error ? <EmptyState title="Couldn’t load APIs consumed" text={error}
      action={<Button onClick={() => setRetry(retry + 1)}>Retry</Button>} />
      : targets ? <Results route={route} services={services} targets={targets} go={go} openApi={openApi} />
      : <div className="page-pad muted" role="status">Loading outbound calls…</div>}
  </Page>;
}

function Results({ route, services, targets, go, openApi }: {
  route: Scope; services: GNode[]; targets: ConsumedTarget[];
} & Navigation) {
  const change = (patch: ConsumedFilters, replace = false) => go({ ...route, ...patch }, replace);
  const { service, unowned, protocol, operation, status, q, destination } = route;
  const options = useMemo(() => {
    const protocols = new Set<string>(), kinds = new Set<string>();
    for (const t of targets) {
      protocols.add(t.protocol);
      if (protocol && t.protocol !== protocol) continue;
      for (const c of t.calls) kinds.add((c.operation_kind || operationKind(t)).toLowerCase());
    }
    if (protocol) protocols.add(protocol);
    if (operation) kinds.add(operation);
    return { protocols: [...protocols].filter(Boolean).sort(), kinds: [...kinds].filter(Boolean).sort() };
  }, [targets, protocol, operation]);

  const filtered = useMemo(() => filterConsumed(targets, { ...route, status: undefined }), [targets, route]);
  const totals = consumedSummary(filtered);
  const mismatches = filterConsumed(filtered, { status: "mismatch" });
  const shown = status === "mismatch" ? mismatches : status ? filtered.filter(t => t.status === status) : filtered;
  const visible = consumedSummary(shown);
  const destinations = useMemo(() => groupConsumed(targets).map(([name]) => name), [targets]);
  const scope = route.repo && services.find(s => s.service_id === service);
  const serviceKey = service ? (scope && scope.id) || "missing" : unowned ? "unowned" : "";
  const hasFilters = !!(q || status || operation || destination || protocol || unowned || service);
  const clear = () => go({ kind: "consumed" });

  return <div className="page-pad consumed-body">
    <div className="row wrap consumed-filters">
      <input type="search" className="field" aria-label="Search APIs consumed" value={q || ""}
        placeholder="Search endpoints, operations, callers, files or plugins…" onChange={e => change({ q: e.target.value }, true)} />
      <select className="field" aria-label="Calling service" value={serviceKey} onChange={e => {
        const next = services.find(s => s.id === e.target.value);
        go({ ...route, repo: next?.repo_id || route.repo, service: next?.service_id, unowned: e.target.value === "unowned" });
      }}>
        <option value="">All callers</option>
        <option value="unowned">No service</option>
        {serviceKey === "missing" && <option value="missing">{service}</option>}
        {services.map(s => <option value={s.id} key={s.id}>{route.repo ? s.service_id : `${s.repo_id}::${s.service_id}`}</option>)}
      </select>
      <select className="field" aria-label="Destination" value={destination || ""}
        onChange={e => change({ destination: e.target.value })}>
        <option value="">All destinations</option>
        {destination && !destinations.includes(destination) && <option>{destination}</option>}
        {destinations.map(name => <option key={name}>{name}</option>)}
      </select>
      <select className="field" aria-label="Protocol" value={protocol || ""}
        onChange={e => change({ protocol: e.target.value, operation: undefined })}>
        <option value="">All protocols</option>
        {options.protocols.map(p => <option key={p} value={p}>{protocolLabel(p)}</option>)}
      </select>
      <select className="field" aria-label="Operation kind" value={operation || ""}
        onChange={e => change({ operation: e.target.value })}>
        <option value="">All operations</option>
        {options.kinds.map(k => <option key={k} value={k}>{operationLabel(k)}</option>)}
      </select>
    </div>
    <div className="row wrap consumed-status" role="group" aria-label="Target status">
      <Pill on={!status} onClick={() => change({ status: undefined })}>All · {totals.targets}</Pill>
      {(["resolved", "external", "unresolved"] as const).map(s =>
        <Pill key={s} on={status === s} onClick={() => change({ status: s })}>
          {s[0].toUpperCase() + s.slice(1)} · {totals[s]}</Pill>)}
      {(mismatches.length > 0 || status === "mismatch") &&
        <Pill on={status === "mismatch"} onClick={() => change({ status: "mismatch" })}>
          <span className="t-risk">Schema mismatches · {mismatches.length}</span></Pill>}
      <span className="spacer" />
      {hasFilters && shown.length > 0 && <Button variant="ghost" size="sm" onClick={clear}>Clear filters</Button>}
    </div>
    <div className="row wrap muted t-sm" role="status">
      <strong>{count(visible.targets, "target")} · {count(visible.invocations, "distinct call site")}</strong>
      <span>Static analysis only. One call can select several fields.</span>
      {unowned && <span>These callers have no assigned service. They can include shared or standalone code.</span>}
    </div>
    {shown.length === 0 && <EmptyState title={hasFilters ? "No matching calls" : "No outbound calls indexed"}
      text="Dynamic or runtime-only calls may be missing from the graph."
      action={hasFilters && <Button onClick={clear}>Clear filters</Button>} />}
    {groupConsumed(shown).map(([name, rows]) =>
      <Destination key={name} name={name} targets={rows} go={go} openApi={openApi} />)}
  </div>;
}
