import { useEffect, useMemo, useState } from "react";
import { ArrowDown, ArrowUpRight, RefreshCw } from "lucide-react";
import {
  Button, Chip, EmptyState, FilterBar, Page, PageBody, PageHeader, SearchInput, Segmented, plural,
} from "@arc-ui/react";
import { evidenceLabel, indexOrigin, serviceOwner } from "@base/utils";
import type { Route, WorkspaceAsyncFlow, WorkspaceGraph, WorkspaceNode } from "@base/types";
import { functionRoute } from "@base/routing";
import {
  callExplanation, selectWorkspaceLink, workspaceMap, type WorkspaceMap, type WorkspaceRoute,
} from "@base/workspace";
import { WorkspaceFlow } from "@components";
import * as api from "@client";

type Go = (next: Route, replace?: boolean) => void;

export function WorkspacePage({ route, go, refresh }: {
  route: WorkspaceRoute; go: Go; refresh: number;
}) {
  const [data, setData] = useState<WorkspaceGraph | null>(null);
  const [reload, setReload] = useState(0);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    setData(null);
    setError("");
    api.fetchWorkspace().then(graph => { if (live) setData(graph); })
      .catch(e => { if (live) setError(String(e)); });
    return () => { live = false; };
  }, [refresh, reload]);

  const map = useMemo(() => data && workspaceMap(data, route), [data, route]);
  const repos = data?.nodes.filter(n => n.kind === "repo") || [];
  const gaps = repos.filter(n => n.graph_status !== "complete");
  const apis = data?.nodes.filter(n => n.kind === "api").length || 0;
  const asyncMode = route.flow === "async";
  const flows = data?.async_flows?.length ?? 0;
  const reset: WorkspaceRoute = { kind: "workspace", group: route.group, flow: route.flow };
  return <Page className="workspace-page">
    <PageHeader title="Workspace graph" sub={data && `${repos.length} ${repos.length === 1 ? "repository" : "repositories"} · ${plural(apis, "API")} · ${plural(data.calls.length, "call edge")}`}
      actions={<Button size="sm" onClick={() => setReload(n => n + 1)}>
        <RefreshCw size={13} aria-hidden />Refresh</Button>} />
    {error ? <EmptyState title="Could not load the workspace graph" text={error} />
      : !data || !map ? <div className="page-pad muted" role="status">Loading workspace…</div>
      : !data.nodes.length ? <EmptyState title="No repositories indexed" text="Index a repository to see its API connections."
        actions={<Button onClick={() => go({ kind: "services" })}>Open services</Button>} /> : <>
      <FilterBar>
        {(flows > 0 || asyncMode) && <Segmented label="Connection type"
          options={[{ value: "api", label: "API calls" }, { value: "async", label: `Async flows · ${flows}` }]}
          value={route.flow || "api"}
          onChange={flow => go({ ...reset, q: route.q, flow: flow === "async" ? flow : undefined })} />}
        <Segmented label="Group connections by"
          options={[{ value: "repo", label: "Repositories" }, { value: "service", label: "Services" }]}
          value={route.group || "repo"}
          onChange={group => go({ ...reset, q: route.q, group: group === "service" ? group : undefined })} />
        <SearchInput label="Filter workspace graph"
          placeholder={asyncMode ? "Find a channel, symbol or plugin…" : "Find a repo, service, API, caller or plugin…"} value={route.q ?? ""}
          onChange={q => go({ ...reset, q }, true)} />
        {(route.q || route.from || route.to) &&
          <Button size="sm" variant="ghost" onClick={() => go(reset)}>Clear filters</Button>}
      </FilterBar>
      <PageBody className="workspace-body">
        {(gaps.length > 0 || data.limitations.length > 0) && <details className="workspace-limits">
          <summary>Static analysis limits {gaps.length > 0 && <span className="t-risk">
            · {gaps.length} {gaps.length === 1 ? "repository has" : "repositories have"} incomplete or unknown coverage
          </span>}</summary>
          {gaps.map(n => <p key={n.id}>{n.repo_id} · {n.graph_status || "unknown"}
            {!!n.file_degraded && ` · ${plural(n.file_degraded, "degraded file")}`}</p>)}
          {data.limitations.map((item, i) => <p key={i}>{item}</p>)}
        </details>}
        {!!data.index_plugins?.length && <details className="workspace-limits">
          <summary>Index plugins · {data.index_plugins.length}</summary>
          <p className="mono">{data.index_plugins.join(" · ")}</p>
        </details>}
        {asyncMode ? <p className="muted t-sm">Choose a producer, consumer or arrow to inspect the indexed symbols.
          Delivery and execution are unknown.</p> :
          <div className="row wrap t-sm" role="group" aria-label="Review calls across all repositories">
            <span className="muted">Review across all repositories</span>
            <Button size="sm" variant="ghost" onClick={() => go({ kind: "consumed", status: "unresolved" })}>Unresolved calls</Button>
            <Button size="sm" variant="ghost" onClick={() => go({ kind: "consumed", status: "mismatch", protocol: "graphql" })}>
              Schema mismatches</Button>
            <Button size="sm" variant="ghost" onClick={() => go({ kind: "consumed", unowned: true })}>Callers with no service</Button>
          </div>}
        {map.right.length === 0 ? <EmptyState title="Nothing matches this view"
          text={asyncMode ? "No indexed async flows match this filter." : "Try another repository, service or caller."}
          actions={<Button onClick={() => go({ kind: "workspace" })}>View all repositories</Button>} />
        : <div className="workspace-shell">
          <WorkspaceFlow map={map} route={route} select={(from, to) => go(selectWorkspaceLink(route, from, to))} />
          {asyncMode ? <AsyncEvidence key={JSON.stringify(route)} rows={map.flowEvidence} go={go} /> :
            <CallEvidence map={map} route={route} go={go} />}
        </div>}
      </PageBody>
    </>}
  </Page>;
}

function AsyncEvidence({ rows, go }: { rows: WorkspaceAsyncFlow[]; go: Go }) {
  const [limit, setLimit] = useState(20);
  const site = (title: string, id: string, repo: string, service: string, file: string, line: number) =>
    <button className="workspace-link" onClick={() => go(functionRoute({ id, repo_id: repo }))}>
      <span>{title} · {serviceOwner(repo, service)}</span>
      <span className="mono">{file || id}{line > 0 && `:${line}`} <ArrowUpRight size={12} aria-hidden /></span>
    </button>;
  return <aside className="workspace-evidence" aria-label="Async flow evidence">
    <div className="row">
      <h2 className="t-h2">Async flow evidence</h2>
      <Chip aria-live="polite">{plural(rows.length, "flow")}</Chip>
    </div>
    <div className="workspace-sites">
      {!rows.length && <p className="muted">No indexed flows in this direction.</p>}
      {rows.slice(0, limit).map((row, i) => <article key={i} className="workspace-site">
        <div className="row wrap"><Chip tone="info">{row.kind}</Chip><strong className="mono">{row.channel}</strong></div>
        {site("Producer", row.source_id, row.source_repo, row.source_service, row.file, row.line)}
        <ArrowDown size={13} aria-hidden />
        {site("Consumer", row.target_id, row.target_repo, row.target_service, row.target_file, row.target_line)}
        <span className="muted">{indexOrigin(row.plugin)}</span>
        <span className="muted mono t-xs">{evidenceLabel(row.rule)}</span>
      </article>)}
      {limit < rows.length && <Button onClick={() => setLimit(n => n + 20)}>Show more flows</Button>}
    </div>
  </aside>;
}

function ApiLink({ node, go }: { node: WorkspaceNode; go: Go }) {
  return <button className="workspace-link" onClick={() => go({
    kind: "api", id: node.id, repo: node.repo_id, service: node.service_id,
  })}>
    <span className="muted">{node.repo_id}::{node.service_id}</span>
    <span className="mono">{node.label} <ArrowUpRight size={12} aria-hidden /></span>
    {node.handlers?.[0]?.file && <span className="muted t-xs">
      {node.handlers[0].file}:{node.handlers[0].line}
      {node.handlers.length > 1 && ` · +${node.handlers.length - 1} more`}
    </span>}
    {!node.handled && <span className="t-risk">Handler unknown</span>}
  </button>;
}

function CallEvidence({ map, route, go }: { map: WorkspaceMap; route: WorkspaceRoute; go: Go }) {
  const from = route.from && map.groups.get(route.from);
  const to = route.to && map.groups.get(route.to);
  const group = to || from;
  const { evidence } = map;
  return <aside className="workspace-evidence" aria-label="Call evidence">
    <div className="row">
      <h2 className="t-h2">Call evidence</h2>
      <Chip aria-live="polite">{plural(evidence.length, "edge")}</Chip>
    </div>
    <p className="muted t-xs">Select a group or arrow to filter. A call can select several fields.</p>
    {group && <>
      <div className="t-sm">{from ? from.label : "Any caller"} → {to ? to.label : "Any destination"}</div>
      <div className="row wrap workspace-actions">
        {to && !from && to.kind !== "unresolved" &&
          <label className="row"><input type="checkbox" checked={!!route.upstream}
            onChange={e => go({ ...route, upstream: e.target.checked })} />Include upstream APIs</label>}
        {group.repo && group.kind !== "unowned" && <Button size="sm" onClick={() => go({
          kind: "apis", repo: group.repo, service: group.service || undefined,
        })}>Browse APIs</Button>}
        {from && from.repo && <Button size="sm" onClick={() => go({
          kind: "consumed", repo: from.repo, service: from.service || undefined, unowned: from.kind === "unowned",
        })}>Browse outbound calls</Button>}
      </div>
    </>}
    <SiteList key={JSON.stringify(route)} evidence={evidence} upstream={route.upstream} go={go} />
  </aside>;
}

function SiteList({ evidence, upstream, go }: {
  evidence: WorkspaceMap["evidence"]; upstream?: boolean; go: Go;
}) {
  const [limit, setLimit] = useState(20);
  return <div className="workspace-sites">
    {!evidence.length && <p className="muted">No matching call is visible. Dynamic calls and missing handlers can leave gaps.</p>}
    {evidence.slice(0, limit).map(({ sources, target, call, depth }, i) =>
      <article key={i} className="workspace-site">
        {upstream && <Chip tone={depth ? "info" : "ok"}>{depth ? `${plural(depth, "hop")} upstream` : "Direct"}</Chip>}
        {sources.length ? <>
          <ApiLink node={sources[0]} go={go} />
          {sources.length > 1 && <details>
            <summary>{sources.length - 1} more source APIs</summary>
            {sources.slice(1).map(n => <ApiLink key={n.id} node={n} go={go} />)}
          </details>}
        </> : <span>No known source API. The index could not trace a handler to this caller.</span>}
        <span className="row muted"><ArrowDown size={13} aria-hidden />Calls</span>
        {target.kind === "api" ? <ApiLink node={target} go={go} />
          : <span className="mono">{target.kind === "external" ? "External" : "Unresolved"} · {target.label}</span>}
        <button className="workspace-link workspace-location mono" onClick={() =>
          go(functionRoute({ id: call.caller_id, repo_id: call.repo_id }))}>
          <span>Caller · {serviceOwner(call.repo_id, call.service_id)}</span>
          <span>{call.caller}</span>
          <span>{call.repo_id} / {call.file || "Unknown file"}{call.line > 0 && `:${call.line}`}{!!call.column && `:${call.column}`}</span>
        </button>
        <span className="muted">{callExplanation(call, target)}</span>
        <div className="row wrap">
          <Chip tone={call.confidence === "AMBIGUOUS" ? "risk" : undefined}>{call.confidence || "Unknown"}</Chip>
          <span className="muted">{indexOrigin(call.plugin)}</span>
          <span className="muted mono t-xs">{evidenceLabel(call.rule)}</span>
        </div>
      </article>)}
    {limit < evidence.length && <Button onClick={() => setLimit(n => n + 20)}>Show more calls</Button>}
  </div>;
}
