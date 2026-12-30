import { useState } from "react";
import { ArrowRight, ArrowUpRight, Bot, Wrench } from "lucide-react";
import {
  Button, ButtonLink, Card, Chip, CodeBlock, Disclosure, EmptyState, Grid, List, ListItem, Loading, Page,
  PageBody, PageHeader, PageLink, ResourceView, Section, Stat, plural, useResource,
} from "@arc-ui/react";
import { EgoGraph, MethodChip, useNavigation } from "@components";
import { apiOperation, apiQuestionRef, nodeLabel } from "@base/catalog";
import { graphLocations, locationLabel } from "@base/consumed";
import { definitionUrl } from "@base/functions";
import { functionRoute } from "@base/routing";
import { evidenceLabel, indexOrigin, serviceOwner } from "@base/utils";
import type { ApiDetail, CallSite } from "@base/types";
import * as api from "@client";
import { FixApi } from "./FixApi";

/** Where a call is written, and why the target is unknown when it is. */
function CallSites({ sites, label = plural(sites.length, "call site") }: { sites: CallSite[]; label?: string }) {
  const { href } = useNavigation();
  return (
    <Disclosure label={label}>
      <ul className="stack muted t-sm wrap-anywhere">
        {sites.map(({ evidence, props, confidence, reason, candidate_nodes, ...site }, i) => {
          const target = [site.target_repo, site.target_service].filter(Boolean).join("::");
          return (
            <li key={i} className="stack">
              <div>
                {evidence?.file && <span className="mono">
                  {locationLabel(evidence.file, evidence.line || 0, Number(props?.column))}</span>}
                {props?.operation_name && <strong className="mono"> · {props.operation_name}</strong>}
                {props?.via && ` · ${props.via}`}
                {props?.conditional_invocation === "true" && " · Conditional call"}
                {props?.external_provider && ` · ${props.external_provider}`}
                {props?.index_plugin && ` · ${indexOrigin(props.index_plugin)}`}
                <span className="dim"> · {evidenceLabel(evidence?.rule, props)}{confidence && ` · ${confidence}`}</span>
                {graphLocations(props).map((text, index) => <div className="mono" key={index}>{text}</div>)}
                {reason && <div>{reason.replaceAll("-", " ")}{target && ` · ${target}`}</div>}
              </div>
              {candidate_nodes && candidate_nodes.length > 0 && <div className="row wrap">
                {candidate_nodes.map((candidate) => (
                  <ButtonLink key={candidate.id} size="sm" href={href({ kind: "api", id: candidate.id })}>
                    {candidate.repo_id}::{candidate.service_id} · {nodeLabel(candidate)}</ButtonLink>
                ))}
              </div>}
            </li>
          );
        })}
      </ul>
    </Disclosure>
  );
}

function sitesBy(sites: CallSite[] | undefined, key: "from_id" | "to_id") {
  const groups = new Map<string, CallSite[]>();
  for (const site of sites ?? []) groups.set(site[key], [...groups.get(site[key]) ?? [], site]);
  return groups;
}

function Facts({ detail }: { detail: ApiDetail }) {
  const { href } = useNavigation();
  const { endpoint, handler, handlers = [] } = detail;
  const graphql = endpoint.props.protocol === "graphql";
  const implicit = detail.handler_edges?.find((edge) => edge.props.implicit_action)?.props;
  const definition = handler && definitionUrl(detail.handler_source_path, handler.file, handler.line_start);
  const name = handler ? nodeLabel(handler) : handlers.length > 1 ? `${handlers.length} handlers` : "—";
  return (
    <Grid min={180} stretch>
      <Card><Stat label="Service" value={endpoint.service_id} sub={endpoint.repo_id} /></Card>
      <Card className="stack">
        <Stat label={graphql ? "Resolver" : "Handler"}
          value={graphql && handler
            ? <PageLink className="mono t-sm t-accent" href={href(functionRoute(handler))}>
              {name} <ArrowUpRight size={12} aria-hidden /></PageLink>
            : <span className="mono t-sm">{name}</span>}
          sub={implicit ? `implicit ${implicit.implicit_action} from ${implicit.inherited_from}`
            : handler?.file ? `${handler.file}:${handler.line_start}`
              : handlers.length > 1 ? "See request flow"
                : graphql ? "No indexed resolver" : "No handler in code"} />
        {definition && <div><ButtonLink size="sm" href={definition}>Open definition</ButtonLink></div>}
      </Card>
      <Card><Stat label="In-graph callers" value={detail.callers.length} sub="symbols calling this API" /></Card>
      <Card><Stat label="Outbound APIs" value={detail.outbound.length} sub="reached from handler code" /></Card>
    </Grid>
  );
}

function Neighbors({ detail: { callers, caller_sites, outbound, outbound_sites } }: { detail: ApiDetail }) {
  const { href } = useNavigation();
  const callerSites = sitesBy(caller_sites, "from_id");
  const targetSites = sitesBy(outbound_sites, "to_id");
  return (
    <Grid min={320} stretch>
      <Section title="Callers" sub={`${callers.length} in graph`}>
        {callers.length === 0 ? (
          <p className="muted t-sm">
            No indexed code calls this API. External or runtime-only callers are not visible statically.</p>
        ) : (
          <List label="Callers" className="flush">
            {callers.map((caller) => {
              const sites = callerSites.get(caller.id);
              return (
                <ListItem key={caller.id} href={href(functionRoute(caller))} icon={<ArrowUpRight size={13} />}
                  title={<span className="mono">{nodeLabel(caller)}</span>}
                  sub={<span className="mono">
                    {serviceOwner(caller.repo_id, caller.service_id)} · {caller.file}:{caller.line_start}</span>}>
                  {sites && <CallSites sites={sites} />}
                </ListItem>
              );
            })}
          </List>
        )}
      </Section>
      <Section title="Calls" sub={`${outbound.length} outbound`}>
        {outbound.length === 0 ? (
          <p className="muted t-sm">This handler calls no other indexed API.</p>
        ) : (
          <List label="Calls" className="flush">
            {outbound.map((target) => {
              const sites = targetSites.get(target.id);
              const external = target.kind !== "ApiEndpoint";
              return (
                <ListItem key={target.id} href={external ? undefined : href({ kind: "api", id: target.id })}
                  icon={<ArrowRight size={13} />}
                  title={<span className="mono">{nodeLabel(target)}</span>}
                  sub={!external && <span className="mono">{target.repo_id}::{target.service_id}</span>}
                  end={external && <Chip mono={false}>{target.props.provider || "external"}</Chip>}>
                  {sites && <CallSites sites={sites} label={external ? "Why this call is external" : undefined} />}
                </ListItem>
              );
            })}
          </List>
        )}
      </Section>
    </Grid>
  );
}

const isMissing = (error: unknown) => error instanceof Error && "status" in error && error.status === 404;

/** One API: who calls it, its handler code, what it calls, and the request flow between them. */
export function ApiPage({ id, repo, revision }: { id: string; repo?: string; revision: number }) {
  const { href } = useNavigation();
  const [fixing, setFixing] = useState(false);
  const [graphPage, setGraphPage] = useState(0);
  const view = useResource(JSON.stringify([id, revision, graphPage]), () => api.fetchView(id, graphPage),
    { keepPrevious: true, discardOn: isMissing });
  const endpoint = view.data?.detail.endpoint;
  if (isMissing(view.cause) || (repo && endpoint && endpoint.repo_id !== repo)) return (
    <Page>
      {endpoint
        ? <EmptyState title={<h1>API not found in this repository</h1>} text="Check the repository and API in the link." />
        : <EmptyState title={<h1>API no longer indexed</h1>}
            text="Check the repository's API catalog or re-index the checkout."
            actions={<Button busy={view.refreshing} onClick={view.refresh}>Try again</Button>} />}
    </Page>
  );
  if (!view.data || !endpoint) return (
    <Page><PageBody>
      <ResourceView resource={view} loading={<Loading label="Fetching the request flow…" />}
        errorTitle="Could not load this API">{() => null}</ResourceView>
    </PageBody></Page>
  );
  const { detail, graph } = view.data;
  const page = graph.page ?? 0;
  const graphql = endpoint.props.protocol === "graphql";
  const fixLabel = graphql ? "Re-check API" : "Fix this API";
  return (
    <Page>
      <PageHeader title={<span className="mono">{nodeLabel(endpoint)}</span>}
        meta={<span className="row wrap">
          <MethodChip method={apiOperation(endpoint)} />
          {endpoint.props.deprecated === "true" && <Chip mono={false} tone="off">deprecated in spec</Chip>}
          {detail.deprecatable
            ? <Chip mono={false} tone="risk">no in-graph callers — deprecation candidate</Chip>
            : <Chip mono={false} tone="ok">{plural(detail.callers.length, "caller")}</Chip>}
        </span>}
        actions={<>
          <ButtonLink href={href({ kind: "service", id: endpoint.service_id, repo: endpoint.repo_id })}>
            {endpoint.service_id}</ButtonLink>
          <ButtonLink variant="primary"
            href={href({ kind: "ask", repo: endpoint.repo_id, q: `Who calls ${apiQuestionRef(endpoint)}?` })}>
            <Bot size={14} aria-hidden /> Ask about this API</ButtonLink>
          <Button aria-expanded={fixing} onClick={() => setFixing(!fixing)}>
            <Wrench size={14} aria-hidden /> {fixLabel}</Button>
        </>} />
      <PageBody className="steady" aria-busy={view.refreshing}>
        <ResourceView resource={view} errorTitle="Could not load this API">
          {() => <>
            <Facts detail={detail} />
            {graphql && (
              <Section title="Schema declaration" sub={endpoint.file && `${endpoint.file}:${endpoint.line_start}`}>
                <CodeBlock label="Schema declaration" code={endpoint.props.signature || endpoint.props.coordinate} />
              </Section>
            )}
            {fixing && (
              <Section title={fixLabel} sub={!graphql && "re-check or correct just this endpoint"}>
                <FixApi detail={detail} onDone={view.refresh} />
              </Section>
            )}
            <Section title="Request flow" sub="callers → this API → handler code → calls">
              {(graph.truncated || page > 0) && (
                <div className="row wrap" role="group" aria-label="Graph pages">
                  {page > 0 ? <>
                    <Button size="sm" disabled={view.refreshing} onClick={() => setGraphPage(0)}>Compact graph</Button>
                    {page > 1 && <Button size="sm" disabled={view.refreshing}
                      onClick={() => setGraphPage(page - 1)}>Previous page</Button>}
                    {graph.has_more && <Button size="sm" disabled={view.refreshing}
                      onClick={() => setGraphPage(page + 1)}>Next page</Button>}
                  </> : <Button size="sm" disabled={view.refreshing} onClick={() => setGraphPage(1)}>Show more</Button>}
                  <span className="muted t-sm" role="status">{view.refreshing ? "Loading graph…" : page > 0
                    ? graph.truncated ? `Expanded page ${page}. Paths can repeat across pages.` : "Expanded graph"
                    : "The diagram omits some paths. All indexed callers and outbound targets are listed below."}</span>
                </div>
              )}
              <EgoGraph graph={graph} />
            </Section>
            <Neighbors detail={detail} />
          </>}
        </ResourceView>
      </PageBody>
    </Page>
  );
}
