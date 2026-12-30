import { ArrowUpRight, Bot } from "lucide-react";
import {
  ButtonLink, Card, Chip, EmptyState, Grid, Page, PageBody, PageHeader, ResourceView, Section, Stat, Tile,
  type Resource,
} from "@arc-ui/react";
import { ApiTable, MethodChip, useNavigation } from "@components";
import type { GNode } from "@base/types";

/** One service with its APIs. Callers, calls and the request flow are on the page of each API. */
export function ServicePage({ id, services, apis }: {
  id: string;
  services: Resource<GNode[]>;
  apis: Resource<GNode[]>;
}) {
  const { href } = useNavigation();
  const service = services.data?.find((s) => s.service_id === id);
  if (!service) return (
    <Page><PageBody>
      <ResourceView resource={services} errorTitle="Could not load the services">
        {() => <EmptyState title={<h1>Service not found</h1>}
          text={`No indexed service named ${id}. It may not be indexed yet.`} />}
      </ResourceView>
    </PageBody></Page>
  );
  const { repo_id: repo } = service;
  const own = apis.data?.filter((a) => a.service_id === id && a.repo_id === repo);
  const framework = service.props.framework || service.props.language || "auto";
  const consumed = href({ kind: "consumed", repo, service: id });
  return (
    <Page>
      <PageHeader title={id} sub={repo}
        icon={<Tile>{id[0]?.toUpperCase()}</Tile>}
        meta={<Chip>{framework}</Chip>}
        actions={<>
          <ButtonLink href={href({ kind: "apis", repo, service: id })}>API catalog</ButtonLink>
          <ButtonLink href={consumed}><ArrowUpRight size={14} aria-hidden /> APIs consumed</ButtonLink>
          <ButtonLink variant="primary"
            href={href({ kind: "ask", repo, q: `What services does ${JSON.stringify(service.id)} call?` })}>
            <Bot size={14} aria-hidden /> Ask about {id}</ButtonLink>
        </>} />
      <PageBody>
        <Grid min={180} stretch>
          <Card><Stat label="APIs" value={own?.length ?? "–"} sub="in this service" /></Card>
          <Card><Stat label="Deprecated" sub="marked in spec"
            value={own?.filter((a) => a.props.deprecated === "true").length ?? "–"} /></Card>
          <Card><Stat label="Framework" value={framework} sub={repo} /></Card>
        </Grid>
        <Section title="APIs" count={own?.length}>
          <ResourceView resource={{ ...apis, data: own }} errorTitle="Could not load the APIs">
            {(rows) => (
              <div className="stack">
                <ApiTable apis={rows} showService={false}
                  empty={<EmptyState title="No exposed APIs indexed" text="This service may still call other APIs."
                    actions={<ButtonLink href={consumed}>View APIs consumed</ButtonLink>} />} />
                {rows.length > 0 && <p className="dim t-sm">
                  Tip: <MethodChip method="GET" /> rows open the per-API graph —
                  callers on the left, handler code in the middle, outbound calls flowing right.</p>}
              </div>
            )}
          </ResourceView>
        </Section>
      </PageBody>
    </Page>
  );
}
