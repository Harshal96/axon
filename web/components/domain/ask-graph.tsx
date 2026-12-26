/* Usage graph of an answer. It is drawn from the rows that the answer has already. The whole flow of
 * one API is loaded when someone asks for it, once for each answer. */
import { useId, useRef, useState } from "react";
import { ArrowLeft } from "lucide-react";
import {
  Button, ButtonLink, Loading, Pill, ResourceView, ScrollArea, plural, useResource, type Tone,
} from "@arc-ui/react";
import { BOX_H, BOX_W, edgePath } from "@base/layout";
import { citationRoute } from "@base/routing";
import type { ApiGraph, AskGraphData, AskGraphNode, Citation } from "@base/types";
import { useNavigation } from "../nav/navigation";
import { ArrowMarker, EgoGraph, FlowCard, FlowEdge } from "./graph";

export interface AskGraphLayout {
  placed: { node: AskGraphNode; x: number; y: number; col: number }[];
  width: number;
  height: number;
}

const TONES: Record<AskGraphNode["kind"], Tone> = {
  endpoint: "accent", service: "ok", external: "risk", symbol: "info",
};

export function AskResultGraph({
  full, data, layout, rowCount, citations, expanded, open, onToggle, selectedId, onSelect, fetchGraph,
}: {
  /** Graph of every row. */
  full: AskGraphData;
  /** Graph of the rows that are shown. */
  data: AskGraphData;
  layout: AskGraphLayout;
  rowCount: number;
  citations: Citation[];
  expanded: boolean;
  open: boolean;
  onToggle: () => void;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  fetchGraph: (id: string) => Promise<ApiGraph>;
}) {
  const { href } = useNavigation();
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const [apiId, setApiId] = useState<string | null>(null);
  const loaded = useRef(new Map<string, ApiGraph>());
  const flow = useResource(apiId, async () => {
    const graph = loaded.current.get(apiId!) ?? await fetchGraph(apiId!);
    loaded.current.set(apiId!, graph);
    return graph;
  });
  const endpoints = citations.filter((c) => c.node_id.startsWith("endpoint::"));
  if (!full.graphable && !endpoints.length) return null;

  const { totals } = full;
  const size = full.graphable
    ? `${plural(totals.apis, "API")} · ${plural(totals.calls, "call")}`
    : plural(endpoints.length, "API");
  const selected = data.nodes.find((node) => node.id === selectedId);
  const near = new Set(data.edges.flatMap(({ from, to }) => from === selectedId ? [to] : to === selectedId ? [from] : []));
  const places = new Map(layout.placed.map((place) => [place.node.id, place]));

  const results = () => <>
    {data.aggregated && <p className="muted t-sm">Aggregated by service — {totals.apis} APIs · {totals.calls} calls
      in this answer. Expand the list or open one API for detail.</p>}
    {!expanded && rowCount > 8 && <p className="muted t-sm">
      Showing first 8 rows — “Show all” expands the graph too.</p>}
    <ScrollArea label="Rows as a graph" className="flow-box">
      <div className="ask-flow" style={{ width: layout.width, height: layout.height }}>
        <svg className="flow-edges" width={layout.width} height={layout.height} aria-hidden>
          <ArrowMarker id={`arrow-${uid}`} />
          {data.edges.map(({ from, to, kind, count, viaLabel, rule }, i) => {
            const a = places.get(from), b = places.get(to);
            if (!a || !b) return null;
            const text = [kind === "include" ? "included in" : "calls", viaLabel && `via ${viaLabel}`, rule && `· ${rule}`];
            return (
              <g key={i} opacity={selected && from !== selectedId && to !== selectedId ? 0.15 : 1}>
                <FlowEdge id={`edge-${uid}-${i}`} arrow={`arrow-${uid}`} d={edgePath(a, b)}
                  tone={kind === "include" ? "code" : "call"} dashed={kind === "include"}
                  label={text.filter(Boolean).join(" ")} />
                {count > 1 && <text className="flow-count" textAnchor="middle"
                  x={(a.x + BOX_W + b.x) / 2} y={(a.y + b.y + BOX_H) / 2 - 4}>×{count}</text>}
              </g>
            );
          })}
        </svg>
        {layout.placed.map(({ node, x, y }) => (
          <FlowCard key={node.id} x={x} y={y} tone={TONES[node.kind]} name={node.label} sub={node.sub}
            selected={node.id === selectedId}
            faded={Boolean(selected) && node.id !== selectedId && !near.has(node.id)}
            title={[node.label, node.sub].filter(Boolean).join(" · ")}
            onClick={() => onSelect(node.id === selectedId ? null : node.id)} />
        ))}
      </div>
    </ScrollArea>
    {selected && (
      <div className="row wrap">
        <span className="muted t-sm wrap-anywhere">{selected.label}</span>
        {selected.citation && selected.kind === "endpoint" && <Button variant="primary" size="sm"
          onClick={() => setApiId(selected.id)}>View full graph</Button>}
        {selected.citation && <ButtonLink variant="ghost" size="sm" href={href(citationRoute(selected.citation))}>
          {selected.kind === "endpoint" ? "Open API" : "Open"}</ButtonLink>}
      </div>
    )}
  </>;

  return (
    <div>
      <Button variant="ghost" size="sm" aria-expanded={open} onClick={onToggle}>
        {open ? "Hide usage graph" : `Show usage graph · ${size}`}</Button>
      {open && (
        // A region of its own, so the focus stays here when the button that was pressed goes away.
        <section className="stack" aria-label="Usage graph">
          {apiId ? <>
            <div className="row wrap">
              <Button variant="ghost" size="sm" onClick={() => setApiId(null)}>
                <ArrowLeft size={13} aria-hidden /> Back to result graph</Button>
              <ButtonLink size="sm" href={href({ kind: "api", id: apiId })}>Open API</ButtonLink>
            </div>
            <ResourceView resource={flow} errorTitle="Could not load this graph"
              loading={<Loading label="Loading graph…" />}>
              {(graph) => <EgoGraph graph={graph} height={320} />}
            </ResourceView>
          </> : full.graphable ? results() : <>
            <p className="muted t-sm">No call edges in this answer. Pick an API for its full graph:</p>
            <div className="row wrap">
              {endpoints.map(({ node_id, label }) => (
                <Pill key={node_id} onClick={() => setApiId(node_id)}>{label}</Pill>))}
            </div>
          </>}
        </section>
      )}
    </div>
  );
}
