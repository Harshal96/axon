import { useEffect, useState } from "react";
import {
  Banner, Button, Checkbox, EmptyState, FieldGroup, FilterBar, MultiSelect, Page, PageBody, PageHeader,
  Pager, ResourceView, SearchInput, Segmented, Skeleton, WithInspector, useDebouncedValue, useResource,
} from "@arc-ui/react";
import { FunctionInspector, FunctionTable, useNavigation } from "@components";
import { facetOptions } from "@base/functions";
import type { Facet, FunctionQuery, Route } from "@base/types";
import * as api from "@client";

type FunctionRoute = Extract<Route, { kind: "function" }>;

const PAGE_SIZE = 50;

/** Every indexed function with the APIs that reach it. All filters are part of the address. */
export function FunctionsPage({ route, multiRepo, revision }: {
  route: FunctionRoute; multiRepo: boolean; revision: number;
}) {
  const { go } = useNavigation();
  const { q = "", used = [], defined = [], kindFilter = [], hideHandlers = true, unreached = false,
    group = false, sort = "usage", fn } = route;
  const update = (patch: Partial<FunctionRoute>) => go({ ...route, offset: 0, ...patch });

  const [text, setText] = useState(q);
  const settled = useDebouncedValue(text);
  useEffect(() => setText(q), [q]);
  useEffect(() => { if (settled !== q) update({ q: settled || undefined }); }, [settled]);

  const page = Math.floor((route.offset ?? 0) / PAGE_SIZE) + 1;
  const searching = q.trim().length >= 2;
  const query: FunctionQuery = {
    q: searching ? q.trim() : "", repo: route.repo, used_in: used, defined_in: defined, kind: kindFilter,
    hide_handlers: hideHandlers, unreached, sort, limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE,
  };
  const functions = useResource(JSON.stringify([query, revision]), () => api.fetchFunctions(query),
    { keepPrevious: true });
  const detail = useResource(fn ? JSON.stringify([fn, revision]) : null, () => api.fetchFunctionDetail(fn!));

  const pages = Math.max(1, Math.ceil((functions.data?.total ?? 0) / PAGE_SIZE));
  const showPage = (next: number, replace?: boolean) => go({ ...route, offset: (next - 1) * PAGE_SIZE }, replace);
  // The index can have shrunk since the address was made.
  const beyond = functions.data !== undefined && !functions.refreshing && page > pages;
  useEffect(() => { if (beyond) showPage(pages, true); }, [beyond]);

  const chosen = used.length + defined.length + kindFilter.length > 0;
  const filter = (label: string, key: "used" | "defined" | "kindFilter", value: string[], facets: Facet[] = []) => (
    <MultiSelect label={label} searchLabel={`Search ${label}`} chips value={value}
      options={facetOptions(facets, value)} onChange={(next) => update({ [key]: next })} />
  );
  const { used_in, defined_in, kind } = functions.data?.facets ?? {};
  return (
    <Page>
      <PageHeader title="Functions → APIs"
        sub={[
          functions.data ? `${functions.data.items.length} of ${functions.data.total}` : functions.loading && "Loading",
          "usage = static reach from indexed API handlers",
        ].filter(Boolean).join(" · ")} />
      <FilterBar>
        <SearchInput label="Search functions" placeholder="Function or method" value={text} onChange={setText} />
        {filter("Used in", "used", used, used_in)}
        {filter("Defined in", "defined", defined, defined_in)}
        {filter("Kind", "kindFilter", kindFilter, kind)}
        {chosen && <Button variant="ghost" size="sm"
          onClick={() => update({ used: [], defined: [], kindFilter: [] })}>Clear filters</Button>}
        <Segmented label="Sort functions" value={sort} onChange={(next) => update({ sort: next })}
          options={[
            { value: "usage", label: "Most used" },
            { value: "apis", label: "APIs" },
            { value: "callers", label: "Callers" },
            { value: "name", label: "Name" },
          ]} />
      </FilterBar>
      <FilterBar>
        <FieldGroup label="What the list shows" hideLabel inline>
          <Checkbox label="Hide API handlers" checked={hideHandlers}
            onChange={(event) => update({ hideHandlers: event.target.checked })} />
          <Checkbox label="Group by name" checked={group}
            onChange={(event) => update({ group: event.target.checked })} />
          <Checkbox label="Not reached by any API" checked={unreached}
            onChange={(event) => update({ unreached: event.target.checked })} />
        </FieldGroup>
      </FilterBar>
      <PageBody className="stack">
        {unreached && <Banner tone="info">
          Not reached by any indexed API. Static analysis may miss workers, CLIs, jobs, reflection and
          framework hooks. This is not evidence that code is unused.</Banner>}
        <WithInspector inspector={fn && !functions.loading && (
          <FunctionInspector key={fn} detail={detail} multiRepo={multiRepo} used={used} repo={route.repo}
            onClose={() => go({ ...route, fn: undefined })} />)}>
          <div className="steady" aria-busy={functions.refreshing}>
            <ResourceView resource={functions} errorTitle="Could not load functions"
              loading={<Skeleton label="Loading functions" lines={8} height={40} />}>
              {({ items, total }) => items.length === 0 ? (
                <EmptyState
                  title={searching ? "No matching function"
                    : chosen || unreached ? "No functions match these filters" : "No functions to show"}
                  text={searching ? "Try a different function or qualified name, or clear the filters."
                    : chosen || unreached ? "Clear or adjust the filters to see indexed functions."
                      : "Index a repository first, or turn off Hide API handlers to include its handlers."} />
              ) : <>
                <FunctionTable rows={items} selected={fn} grouped={group} unreached={unreached}
                  multiRepo={multiRepo} onSelect={(id) => go({ ...route, fn: id })} />
                {total > PAGE_SIZE && <Pager className="flush" noun="functions" page={page} pageSize={PAGE_SIZE}
                  total={total} onPage={(next) => showPage(next)} />}
              </>}
            </ResourceView>
          </div>
        </WithInspector>
      </PageBody>
    </Page>
  );
}
