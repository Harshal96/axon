import { useState } from "react";
import { Plus } from "lucide-react";
import {
  ButtonLink, EmptyState, FilterBar, Page, PageBody, PageHeader, ResourceView, SearchInput, Table, Tile,
  type Resource,
} from "@arc-ui/react";
import { useNavigation } from "@components";
import { serviceRows } from "@base/catalog";
import type { GNode } from "@base/types";
import { IndexCard } from "./IndexCard";

/** Every service with its number of APIs. How services call each other is shown per API. */
export function ServicesPage({ services, apis, onIndexed }: {
  services: Resource<GNode[]>;
  apis: Resource<GNode[]>;
  onIndexed: () => void;
}) {
  const { href } = useNavigation();
  const [query, setQuery] = useState("");
  return (
    <Page>
      <PageHeader title="Services" sub={services.data && `${services.data.length} indexed`}
        actions={<ButtonLink variant="primary" href={href({ kind: "onboard" })}>
          <Plus size={14} aria-hidden /> Onboard repo</ButtonLink>} />
      <FilterBar>
        <SearchInput label="Filter services" placeholder="Filter services…" value={query} onChange={setQuery} />
      </FilterBar>
      <PageBody className="stack">
        <IndexCard onIndexed={onIndexed} />
        <ResourceView resource={services} errorTitle="Could not load the services">
          {(all) => all.length === 0 ? (
            <EmptyState title="No services indexed yet"
              text={<>Index a repo above, or run <code className="c one-line">axon index --repo .</code> from the CLI.</>} />
          ) : (
            <Table className="flush" label="Service catalog"
              rows={serviceRows(all, apis.data ?? []).filter(({ service }) =>
                service.service_id.toLowerCase().includes(query.toLowerCase()))}
              rowKey={({ service }) => service.id}
              rowHref={({ service }) => href({ kind: "service", id: service.service_id, repo: service.repo_id })}
              empty={<EmptyState text="No services match — clear the filter." />}
              columns={[
                {
                  key: "service", header: "Service", sortBy: ({ service }) => service.service_id,
                  cell: ({ service }) => (
                    <span className="row">
                      <Tile>{service.service_id[0]?.toUpperCase()}</Tile>
                      <span>
                        <strong className="one-line">{service.service_id}</strong><br />
                        <span className="dim t-sm">
                          {service.repo_id} · {service.props.framework || service.props.language || "auto"}</span>
                      </span>
                    </span>
                  ),
                },
                {
                  key: "apis", header: "APIs", align: "end", width: "90px",
                  sortBy: (row) => row.apis, descendingFirst: true, cell: (row) => row.apis,
                },
                {
                  key: "deprecated", header: "Deprecated", align: "end", width: "120px",
                  sortBy: (row) => row.deprecated, descendingFirst: true, cell: (row) => apis.data ? row.deprecated : "–",
                },
              ]} />
          )}
        </ResourceView>
      </PageBody>
    </Page>
  );
}
