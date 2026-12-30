import { useState, type ReactNode } from "react";
import { Chip, Pager, Table, type TableColumn, type Tone } from "@arc-ui/react";
import { apiAddress, apiOperation } from "@base/catalog";
import type { GNode } from "@base/types";
import { useNavigation } from "../nav/navigation";

const METHOD_TONES: Record<string, Tone> = {
  GET: "info", POST: "ok", PUT: "risk", PATCH: "risk", DELETE: "off",
};

/** HTTP method or GraphQL operation. */
export function MethodChip({ method }: { method: string }) {
  return <Chip className="method" tone={METHOD_TONES[method.toUpperCase()]}>{method || "—"}</Chip>;
}

export function SourceChip({ api }: { api: GNode }) {
  const { source } = api.props;
  if (source === "spec") return <Chip mono={false} tone="risk" title="In the spec, no handler seen in code">spec only</Chip>;
  if (source === "code") return <Chip mono={false} tone="info" title="In code, no spec entry">code only</Chip>;
  return <Chip mono={false} title="Seen in both code and spec">code + spec</Chip>;
}

const PAGE_SIZE = 100;

/** APIs with their source, handler and location. A row opens the page of the API. */
export function ApiTable({ apis, showService = true, showRepo = false, empty }: {
  apis: GNode[];
  showService?: boolean;
  showRepo?: boolean;
  empty?: ReactNode;
}) {
  const { href } = useNavigation();
  const [chosen, setChosen] = useState(1);
  // A filter can leave fewer pages than the one that was open.
  const page = Math.min(chosen, Math.max(1, Math.ceil(apis.length / PAGE_SIZE)));
  const serviceName = (a: GNode) => showRepo ? `${a.repo_id}::${a.service_id}` : a.service_id;
  const columns: TableColumn<GNode>[] = [
    {
      key: "endpoint", header: "Endpoint", minWidth: "184px",
      cell: (a) => (
        <span className="row wrap">
          <MethodChip method={apiOperation(a)} />
          <span className="mono wrap-anywhere">{apiAddress(a)}</span>
          {showService && <span className="sr-only">in {serviceName(a)}</span>}
          {a.props.deprecated === "true" && <Chip mono={false} tone="off">deprecated</Chip>}
        </span>
      ),
    },
    { key: "service", header: "Service", cell: (a) => <span className="one-line">{serviceName(a)}</span> },
    { key: "source", header: "Source", cell: (a) => <SourceChip api={a} /> },
    {
      key: "handler", header: "Handler",
      cell: (a) => <div className="mono muted code-name">{a.resolver || a.props.operation_id || "—"}</div>,
    },
    {
      key: "location", header: "Location",
      cell: (a) => <div className="mono muted code-name">{a.file ? `${a.file}:${a.line_start}` : "—"}</div>,
    },
  ];
  return (
    <>
      <Table className="flush" label="APIs" empty={empty}
        columns={columns.filter(({ key }) => showService || key !== "service")}
        rows={apis.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)}
        rowKey={(a) => a.id} rowHref={(a) => href({ kind: "api", id: a.id })} />
      {apis.length > PAGE_SIZE && <Pager className="flush" noun="APIs"
        page={page} pageSize={PAGE_SIZE} total={apis.length} onPage={setChosen} />}
    </>
  );
}
