import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import {
  ButtonLink, Chip, CopyButton, DescriptionList, InspectorPanel, List, ListItem, Loading, ResourceView,
  TableFrame, Tabs, cx, plural, type Resource, type Tone,
} from "@arc-ui/react";
import { nodeLabel } from "@base/catalog";
import { definitionUrl, groupByName, ownerChipLabel } from "@base/functions";
import { evidenceLabel } from "@base/utils";
import type { FunctionDetail, FunctionOwner, FunctionRow } from "@base/types";
import { useNavigation } from "../nav/navigation";

const OWNER_TONES: Record<string, Tone> = { shared: "info", client: "accent", unowned: "risk" };

function OwnerChip({ owner, multiRepo, wrap }: { owner: FunctionOwner; multiRepo: boolean; wrap?: boolean }) {
  return <Chip tone={OWNER_TONES[owner.kind]} title={owner.key} wrap={wrap}>{ownerChipLabel(owner, multiRepo)}</Chip>;
}

/** Functions with their reach. Definitions that share a name can be folded under it. */
export function FunctionTable({ rows, selected, grouped, unreached, multiRepo, onSelect }: {
  rows: FunctionRow[];
  selected?: string;
  grouped: boolean;
  unreached: boolean;
  multiRepo: boolean;
  onSelect: (id: string) => void;
}) {
  const [unfolded, setUnfolded] = useState<readonly string[]>([]);
  const row = ({ symbol, owner, package: pkg, ...counts }: FunctionRow) => {
    const current = symbol.id === selected;
    const location = `${symbol.file}:${symbol.line_start}`;
    return (
      <tr key={symbol.id} className={cx("fn-row", current && "on")} onClick={(event) => {
        // Selecting text ends with a click too.
        if ((event.target as Element).closest("button") || getSelection()?.toString()) return;
        event.currentTarget.querySelector("button")?.click();
      }}>
        <th scope="row">
          <button type="button" className="code-name mono truncate" title={nodeLabel(symbol)}
            aria-label={`${nodeLabel(symbol)}, ${ownerChipLabel(owner, multiRepo)}`}
            aria-current={current || undefined} onClick={() => onSelect(symbol.id)}>{nodeLabel(symbol)}</button>
          <span className="row wrap">
            <Chip>{symbol.props.kind?.toLowerCase() || "function"}</Chip>
            {counts.same_name_count >= 2 && (
              <Chip title="Definitions with this name in distinct owners">{counts.same_name_count} definitions</Chip>)}
          </span>
        </th>
        <td><OwnerChip owner={owner} multiRepo={multiRepo} /></td>
        <td><span className="code-name mono dim truncate" title={pkg}>{pkg || "—"}</span></td>
        {!unreached && <>
          <td className="end">{counts.api_count}</td>
          <td className="end">
            {counts.service_count >= 2 && (
              <Chip tone="info" title="Reached by APIs in at least two services">cross-service</Chip>)}{" "}
            {counts.service_count}
          </td>
        </>}
        <td className="end">{counts.caller_count}</td>
        <td><span className="code-name mono dim truncate" title={location}>{location}</span></td>
      </tr>
    );
  };
  return (
    <TableFrame label="Functions" className="flush">
      <table aria-label="Functions">
        <thead>
          <tr>
            <th scope="col">Function</th>
            <th scope="col" title="Owner declared by axon.yaml: service, shared root, client, or unowned top directory">
              Defined in</th>
            <th scope="col" title="Module or package derived from the file path and language">Package</th>
            {!unreached && <>
              <th scope="col" className="end"
                title="Endpoints whose handler CALLS closure contains this symbol, at depth ≤ 12">APIs</th>
              <th scope="col" className="end"
                title="Distinct repository and service pairs among reached APIs">Services</th>
            </>}
            <th scope="col" className="end" title="Distinct symbols with a CALLS edge into this symbol">Callers</th>
            <th scope="col">Location</th>
          </tr>
        </thead>
        {(grouped ? groupByName(rows) : [{ name: "", rows }]).map(({ name, rows: definitions }) => {
          const count = Math.max(...definitions.map((r) => r.same_name_count));
          const folds = grouped && count >= 2;
          const open = unfolded.includes(name);
          return (
            <tbody key={name}>
              {folds && (
                <tr>
                  <th colSpan={unreached ? 5 : 7} scope="rowgroup">
                    <button type="button" className="row" aria-expanded={open} onClick={() =>
                      setUnfolded(open ? unfolded.filter((each) => each !== name) : [...unfolded, name])}>
                      {open ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
                      {name}
                      <span className="dim">{plural(count, "definition")} · {definitions.length} on this page</span>
                    </button>
                  </th>
                </tr>
              )}
              {(!folds || open) && definitions.map(row)}
            </tbody>
          );
        })}
      </table>
    </TableFrame>
  );
}

/** APIs that reach a function, by service, each with its shortest call path. */
function ReachingApis({ detail, multiRepo, used, repo }: {
  detail: FunctionDetail; multiRepo: boolean; used: string[]; repo?: string;
}) {
  const { href } = useNavigation();
  const groups = new Map<string, FunctionDetail["apis"]>();
  for (const api of detail.apis) {
    const { repo_id, service_id } = api.endpoint;
    const key = `${repo_id}/${service_id}`;
    if ((repo && repo_id !== repo) || (used.length && !used.includes(key))) continue;
    groups.set(key, [...groups.get(key) ?? [], api]);
  }
  return (
    <div className="stack">
      <p className="dim t-sm">Shortest handler → function paths, up to 12 calls.
        Confidence is the weakest CALLS edge on each path.</p>
      {groups.size === 0 && <p className="dim t-sm">Not reached by any indexed API in this scope.</p>}
      {[...groups].map(([key, apis]) => {
        const name = multiRepo ? key : apis[0].endpoint.service_id;
        return (
          <section key={key}>
            <h3 className="t-label">{name}</h3>
            <List label={`APIs of ${name}`} className="flush">
              {apis.map(({ endpoint, confidence, depth, path, edges }) => (
                <ListItem key={endpoint.id} href={href({ kind: "api", id: endpoint.id })}
                  title={<span className="mono">{nodeLabel(endpoint)}</span>} sub={`depth ${depth}`}
                  end={<Chip tone={confidence === "AMBIGUOUS" ? "risk" : undefined}>{confidence}</Chip>}>
                  <ol className="stack mono t-sm wrap-anywhere">
                    {path.map((node, i) => {
                      const edge = i > 0 ? edges[i - 1] : undefined;
                      return (
                        <li key={`${node.id}-${i}`}>
                          {i > 0 && <span aria-hidden>→ </span>}{nodeLabel(node)}
                          <div className="dim t-xs">{node.file}:{node.line_start}</div>
                          {edge && <div className="dim t-xs">
                            {edge.confidence} · {evidenceLabel(edge.evidence?.rule, edge.props)}</div>}
                        </li>
                      );
                    })}
                  </ol>
                </ListItem>
              ))}
            </List>
          </section>
        );
      })}
    </div>
  );
}

function DirectCallers({ detail: { symbol, callers }, multiRepo }: { detail: FunctionDetail; multiRepo: boolean }) {
  return (
    <div className="stack">
      <p className="dim t-sm">Direct CALLS evidence includes callers outside API closures.</p>
      {callers.length === 0 ? <p className="dim t-sm">No direct callers in indexed code.</p> : (
        <List label="Direct callers">
          {callers.map(({ symbol: caller, owner, evidence, confidence, rule }, i) => (
            <ListItem key={`${caller.id}-${i}`} title={<span className="mono">{nodeLabel(caller)}</span>}
              sub={<span className="mono">
                {evidence.file || caller.file}:{evidence.line || caller.line_start}</span>}>
              <div className="row wrap dim t-sm">
                <OwnerChip owner={owner} multiRepo={multiRepo} wrap />
                {caller.service_id && (caller.repo_id !== symbol.repo_id || caller.service_id !== symbol.service_id)
                  && <Chip mono={false} tone="info">other service</Chip>}
                <Chip>{confidence}</Chip>
                {evidenceLabel(rule || evidence.rule)}
              </div>
              {evidence.detail && <p className="dim t-sm">{evidence.detail}</p>}
            </ListItem>
          ))}
        </List>
      )}
    </div>
  );
}

/** Where a function is defined, which APIs reach it and who calls it. Goes into `WithInspector`. */
export function FunctionInspector({ detail, multiRepo, used, repo, onClose }: {
  detail: Resource<FunctionDetail>;
  multiRepo: boolean;
  /** Services the APIs are limited to, as `repository/service`. All of them when it is empty. */
  used: string[];
  repo?: string;
  onClose: () => void;
}) {
  const { href } = useNavigation();
  const name = detail.data && nodeLabel(detail.data.symbol);
  return (
    <InspectorPanel label={name ? `Function inspector for ${name}` : "Function inspector"} onClose={onClose}
      title={name ? <span className="mono">{name}</span> : "Function"}
      sub={detail.data?.package && <span className="wrap-anywhere">{detail.data.package}</span>}>
      <ResourceView resource={detail} errorTitle="Could not load this function"
        loading={<Loading label="Loading function evidence…" />}>
        {(data) => {
          const { symbol } = data;
          const location = `${symbol.file}:${symbol.line_start}`;
          const definition = definitionUrl(data.source_path, symbol.file, symbol.line_start);
          return (
            <div className="stack">
              <DescriptionList items={[
                { label: "Defined in", value: <OwnerChip owner={data.owner} multiRepo={multiRepo} wrap /> },
                {
                  label: "Location",
                  value: <span className="mono wrap-anywhere">
                    {location} <CopyButton label="Copy definition location" value={location} /></span>,
                },
                {
                  label: "Symbol id",
                  value: <span className="mono wrap-anywhere">
                    {symbol.id} <CopyButton label="Copy symbol id" value={symbol.id} /></span>,
                },
              ]} />
              <div className="row wrap">
                <ButtonLink size="sm" href={href({
                  kind: "ask", repo: symbol.repo_id,
                  q: `Which APIs include the function ${symbol.props.qualified || symbol.name} (${symbol.id})?`,
                })}>Ask about this function</ButtonLink>
                {definition && <ButtonLink size="sm" href={definition}>Open definition</ButtonLink>}
              </div>
              <Tabs label="Function evidence" items={[
                {
                  value: "apis", label: "APIs",
                  content: <ReachingApis detail={data} multiRepo={multiRepo} used={used} repo={repo} />,
                },
                {
                  value: "callers", label: "Direct callers",
                  content: <DirectCallers detail={data} multiRepo={multiRepo} />,
                },
              ]} />
            </div>
          );
        }}
      </ResourceView>
    </InspectorPanel>
  );
}
