import { useState } from "react";
import { ArrowUpRight } from "lucide-react";
import {
  ButtonLink, Chip, EmptyState, FilterBar, Page, PageBody, PageHeader, PillTabs, ResourceView, SearchInput,
  Select, useResource,
} from "@arc-ui/react";
import { ApiTable, useNavigation } from "@components";
import { apiOperation, serviceFilterGroups } from "@base/catalog";
import type { GNode, Route } from "@base/types";
import * as api from "@client";

const ALL = "All operations";

/** Every indexed API of a repository or service, with filters for text, operation and service. */
export function ApisPage({ repo = "", service = "", services, revision }: {
  repo?: string; service?: string; services: GNode[]; revision: number;
}) {
  const { href, go } = useNavigation();
  const [query, setQuery] = useState("");
  const [operation, setOperation] = useState(ALL);
  const apis = useResource(JSON.stringify([repo, service, query, revision]),
    () => api.fetchApis(service, query, repo), { keepPrevious: true });

  const all = apis.data ?? [];
  const operations = [ALL, ...[...new Set(all.map(apiOperation).filter(Boolean))].sort()];
  const selected = operations.includes(operation) ? operation : ALL;
  const shown = selected === ALL ? all : all.filter((a) => apiOperation(a) === selected);
  const deprecated = all.filter((a) => a.props.deprecated === "true").length;
  const { pills, overflow } = serviceFilterGroups(services, all);
  const label = (s: GNode) => repo ? s.service_id : `${s.repo_id}::${s.service_id}`;
  const page = (s: GNode): Route => ({ kind: "service", id: s.service_id, repo: s.repo_id });
  return (
    <Page>
      <PageHeader title={service ? `APIs · ${service}` : "API catalog"}
        sub={apis.data && `${shown.length} of ${all.length} endpoints`}
        meta={deprecated > 0 && <Chip mono={false} tone="off">{deprecated} deprecated</Chip>}
        actions={<>
          {service && <ButtonLink href={href({ kind: "service", id: service, repo })}>Open {service}</ButtonLink>}
          <ButtonLink href={href({ kind: "consumed", service })}>
            <ArrowUpRight size={14} aria-hidden /> APIs consumed</ButtonLink>
        </>} />
      <FilterBar>
        <SearchInput label="Filter APIs" placeholder="Path, field, operation, service" value={query} onChange={setQuery} />
        <PillTabs label="API operation filter" options={operations} value={selected} onChange={setOperation} />
      </FilterBar>
      {!service && services.length > 1 && (
        <FilterBar>
          <span className="dim t-sm">Service:</span>
          {pills.map(({ service: s, apis: count }) => (
            <ButtonLink key={s.id} variant="ghost" size="sm" href={href(page(s))}>{label(s)} · {count}</ButtonLink>
          ))}
          {overflow.length > 0 && (
            <Select label="More services" hideLabel value="" onChange={(event) => {
              const row = overflow.find(({ service: s }) => s.id === event.target.value);
              if (row) go(page(row.service));
            }}>
              <option value="" disabled>More services…</option>
              {overflow.map(({ service: s }) => <option key={s.id} value={s.id}>{label(s)}</option>)}
            </Select>
          )}
        </FilterBar>
      )}
      <PageBody className="steady" aria-busy={apis.refreshing}>
        <ResourceView resource={apis} errorTitle="Could not load the APIs">
          {() => <ApiTable apis={shown} showService={!service || !repo} showRepo={!repo}
            empty={<EmptyState title="No APIs found" text="Index a repo first, or clear the filter." />} />}
        </ResourceView>
      </PageBody>
    </Page>
  );
}
