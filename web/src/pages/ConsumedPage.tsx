import { useState } from "react";
import { ArrowUpRight } from "lucide-react";
import {
  Button, ButtonLink, Chip, EmptyState, FilterBar, List, ListItem, Loading, Page, PageBody, PageHeader,
  PageLink, PillTabs, ResourceView, SearchInput, Section, Select, Table, cx, plural, useResource,
} from "@arc-ui/react";
import { MethodChip, useNavigation } from "@components";
import {
  address, consumedSummary, filterConsumed, groupConsumed, invocationCount, locationLabel,
  operationKind, schemaMismatch,
} from "@base/consumed";
import { functionRoute } from "@base/routing";
import { evidenceLabel, indexOrigin, serviceOwner } from "@base/utils";
import type { ConsumedCall, ConsumedFilters, ConsumedTarget, GNode, Route } from "@base/types";
import * as api from "@client";

type Scope = Extract<Route, { kind: "consumed" }>;

const protocolLabel = (value: string) => value === "graphql" ? "GraphQL" : value.toUpperCase();
const operationLabel = (value: string) => ["query", "mutation", "subscription"].includes(value)
  ? value[0].toUpperCase() + value.slice(1) : value.toUpperCase();

/** The operations that call a target, or the reason why it is not an indexed API. */
function summaryOf({ resolved, status, protocol, reason, calls }: ConsumedTarget) {
  if (!resolved) return status === "unresolved" && protocol === "graphql" && calls.some(schemaMismatch)
    ? "Schema mismatch" : reason.replaceAll("-", " ");
  const [first, ...others] = new Set(calls.map((c) => c.operation || c.symbol).filter(Boolean));
  return others.length ? `${first} +${others.length}` : first;
}

function Site({ call: c }: { call: ConsumedCall }) {
  const { href } = useNavigation();
  const operation = locationLabel(c.operation_file, c.operation_line, c.operation_column);
  const caller = c.symbol || "Unknown caller";
  return (
    <ListItem
      title={
        <span className="row wrap">
          <span className="muted">{serviceOwner(c.repo_id, c.service_id)}</span>
          {c.symbol_id
            ? <PageLink className="mono t-accent" href={href(functionRoute({ id: c.symbol_id, repo_id: c.repo_id }))}>
                {caller} <ArrowUpRight size={12} aria-hidden /></PageLink>
            : caller}
          {c.via && <Chip>{c.via}</Chip>}
          {c.conditional_invocation && <Chip mono={false}>Conditional call</Chip>}
        </span>
      }
      sub={<span className="mono">{locationLabel(c.file, c.line, c.column) || "Unknown source location"}</span>}
    >
      <div className="muted t-sm wrap-anywhere">
        {c.operation && <div className="mono">{c.operation}</div>}
        {operation && <div>Document · <span className="mono">{operation}</span></div>}
        {c.selections.map((s, i) => (
          <div key={i}>
            Field{s.alias && ` as ${s.alias}`}{s.conditional && " (conditional)"} ·{" "}
            <span className="mono">{locationLabel(s.file, s.line, s.column)}</span>
          </div>
        ))}
        {c.attempted_coordinates.length > 0 && <div>Attempted · {c.attempted_coordinates.join(", ")}</div>}
        {c.diagnostic && <div className="t-risk">{c.diagnostic}</div>}
        <div className="dim">{[indexOrigin(c.plugin), c.rule && evidenceLabel(c.rule), c.routing_rule, c.confidence]
          .filter(Boolean).join(" · ")}</div>
      </div>
    </ListItem>
  );
}

function Evidence({ target: t }: { target: ConsumedTarget }) {
  const intended = !t.resolved && [t.repo_id, t.service_id].filter(Boolean).join("::");
  return (
    <>
      <div className="row wrap muted t-sm">
        <Chip>{protocolLabel(t.protocol)}</Chip>
        {intended && <span>Intended destination · {intended}</span>}
        {t.reason && t.reason !== "resolved" && <span>{t.reason.replaceAll("-", " ")}</span>}
      </div>
      <List label="Call sites">{t.calls.map((call, i) => <Site key={i} call={call} />)}</List>
    </>
  );
}

const PAGE_SIZE = 100;

function Destination({ name, targets }: { name: string; targets: ConsumedTarget[] }) {
  const { href } = useNavigation();
  const [limit, setLimit] = useState(PAGE_SIZE);
  const { resolved } = targets[0];
  return (
    <Section title={name}
      sub={`${plural(targets.length, "target")} · ${plural(consumedSummary(targets).invocations, "call site")}`}>
      <Table className="flush" label={name} rows={targets.slice(0, limit)} rowKey={(t) => t.id}
        renderDetails={(t) => <Evidence target={t} />}
        columns={[
          {
            key: "target", header: "API", minWidth: "184px",
            cell: (t) => {
              const kind = operationKind(t);
              return (
                <span className="row wrap">
                  {t.protocol === "graphql"
                    ? <Chip tone={kind === "mutation" ? "accent" : "info"}>{kind ? operationLabel(kind) : "GraphQL"}</Chip>
                    : <MethodChip method={(kind || t.protocol).toUpperCase()} />}
                  <span className="mono wrap-anywhere">{address(t)}</span>
                </span>
              );
            },
          },
          {
            key: "summary", header: resolved ? "Operation" : "Reason", width: "30%", minWidth: "184px",
            cell: (t) => <span className={cx("wrap-anywhere", t.status === "unresolved" ? "t-risk" : "muted")}>
              {summaryOf(t)}</span>,
          },
          { key: "sites", header: "Call sites", align: "end", width: "90px", cell: (t) => invocationCount(t.calls) },
          ...(resolved ? [{
            key: "graph", header: <span className="sr-only">Graph</span>, align: "end" as const, width: "90px",
            cell: (t: ConsumedTarget) => (
              <ButtonLink variant="ghost" size="sm" href={href({ kind: "api", id: t.id })}
                aria-label={`Open graph for ${address(t)} in ${t.repo_id}::${t.service_id}`}>
                Graph <ArrowUpRight size={13} aria-hidden /></ButtonLink>
            ),
          }] : []),
        ]} />
      {limit < targets.length && <Button size="sm" onClick={() => setLimit(limit + PAGE_SIZE)}>
        Show {Math.min(PAGE_SIZE, targets.length - limit)} more</Button>}
    </Section>
  );
}

function Results({ route, services, targets, loading }: {
  route: Scope; services: GNode[]; targets: ConsumedTarget[]; loading: boolean;
}) {
  const { go } = useNavigation();
  const { service, unowned, protocol, operation, status, q, destination } = route;
  // While the calls of another caller are on their way, the list stays as it was.
  const [listed, setListed] = useState(route);
  if (!loading && listed !== route) setListed(route);
  const change = (patch: ConsumedFilters, replace = false) => go({ ...route, ...patch }, replace);
  const clear = () => go({ kind: "consumed" });

  const protocols = new Set(targets.map((t) => t.protocol).concat(protocol || []));
  const kinds = new Set(targets.filter((t) => !protocol || t.protocol === protocol)
    .flatMap((t) => t.calls.map((c) => (c.operation_kind || operationKind(t)).toLowerCase())).concat(operation || []));
  const destinations = new Set(groupConsumed(targets).map(([name]) => name).concat(destination || []));
  const caller = route.repo ? services.find((s) => s.service_id === service)?.id : undefined;

  const matching = filterConsumed(targets, { ...listed, status: undefined });
  const mismatches = filterConsumed(matching, { status: "mismatch" });
  const totals = consumedSummary(matching);
  const shown = filterConsumed(matching, { status: listed.status });
  const visible = consumedSummary(shown);
  const filtered = Boolean(q || status || operation || destination || protocol || unowned || service);
  return (
    <>
      <FilterBar>
        <SearchInput label="Search APIs consumed" placeholder="Endpoint, operation, caller, file or plugin"
          value={q ?? ""} onChange={(text) => change({ q: text }, true)} />
        <Select label="Calling service" hideLabel
          value={service ? caller ?? "missing" : unowned ? "unowned" : ""}
          onChange={({ target: { value } }) => {
            const next = services.find((s) => s.id === value);
            go({ ...route, repo: next?.repo_id || route.repo, service: next?.service_id, unowned: value === "unowned" });
          }}>
          <option value="">All callers</option>
          <option value="unowned">No service</option>
          {service && !caller && <option value="missing">{service}</option>}
          {services.map((s) => (
            <option key={s.id} value={s.id}>{route.repo ? s.service_id : `${s.repo_id}::${s.service_id}`}</option>))}
        </Select>
        <Select label="Destination" hideLabel value={destination ?? ""}
          onChange={(event) => change({ destination: event.target.value })}>
          <option value="">All destinations</option>
          {[...destinations].map((name) => <option key={name}>{name}</option>)}
        </Select>
        <Select label="Protocol" hideLabel value={protocol ?? ""}
          onChange={(event) => change({ protocol: event.target.value, operation: undefined })}>
          <option value="">All protocols</option>
          {[...protocols].filter(Boolean).sort().map((p) => <option key={p} value={p}>{protocolLabel(p)}</option>)}
        </Select>
        <Select label="Operation kind" hideLabel value={operation ?? ""}
          onChange={(event) => change({ operation: event.target.value })}>
          <option value="">All operations</option>
          {[...kinds].filter(Boolean).sort().map((k) => <option key={k} value={k}>{operationLabel(k)}</option>)}
        </Select>
      </FilterBar>
      <FilterBar>
        <PillTabs label="Target status" value={status ?? "all"}
          options={[
            { value: "all", label: `All · ${totals.targets}` },
            { value: "resolved", label: `Resolved · ${totals.resolved}` },
            { value: "external", label: `External · ${totals.external}` },
            { value: "unresolved", label: `Unresolved · ${totals.unresolved}` },
            ...(mismatches.length > 0 || status === "mismatch" ? [{
              value: "mismatch" as const,
              label: <span className="t-risk">Schema mismatches · {mismatches.length}</span>,
            }] : []),
          ]}
          onChange={(next) => change({ status: next === "all" ? undefined : next })} />
        <span className="spacer" />
        {filtered && shown.length > 0 && <Button variant="ghost" size="sm" onClick={clear}>Clear filters</Button>}
      </FilterBar>
      <div className="steady" aria-busy={loading}>
        <p className="row wrap muted t-sm" role="status">
          <strong>{plural(visible.targets, "target")} · {plural(visible.invocations, "distinct call site")}</strong>
          <span>Static analysis only. One call can select several fields.</span>
          {listed.unowned && <span>These callers have no assigned service. They can include shared or standalone code.</span>}
        </p>
        {shown.length === 0 && (
          <EmptyState title={filtered ? "No matching calls" : "No outbound calls indexed"}
            text="Dynamic or runtime-only calls may be missing from the graph."
            actions={filtered && <Button onClick={clear}>Clear filters</Button>} />
        )}
        {groupConsumed(shown).map(([name, rows]) => <Destination key={name} name={name} targets={rows} />)}
      </div>
    </>
  );
}

/** Calls out of the indexed code, by destination. Clients without APIs of their own are part of it. */
export function ConsumedPage({ route, services, revision }: {
  route: Scope; services: GNode[]; revision: number;
}) {
  const { href } = useNavigation();
  const targets = useResource(JSON.stringify([route.repo, route.service, revision]),
    async () => (await api.fetchConsumed(route.repo, route.service)).targets, { keepPrevious: true });
  return (
    <Page>
      <PageHeader title="APIs consumed"
        sub={route.service || (route.unowned ? "Callers with no service" : route.repo || "All repositories")}
        actions={<ButtonLink href={href({ kind: "apis", service: route.service })}>API catalog</ButtonLink>} />
      <PageBody>
        <ResourceView resource={targets} loading={<Loading label="Loading outbound calls…" />}
          errorTitle="Couldn’t load APIs consumed">
          {(all) => <Results route={route} services={services} targets={all} loading={targets.refreshing} />}
        </ResourceView>
      </PageBody>
    </Page>
  );
}
