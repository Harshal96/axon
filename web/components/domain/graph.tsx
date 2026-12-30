/* The flow around one API: cards on a canvas that pans and zooms, with connectors between them.
 *
 * Call direction is shown three ways, so it reads even with motion off: an arrowhead, a marching
 * dash, and packets travelling the path. Packets use SVG animateMotion; when the user prefers
 * reduced motion (or pauses), only the arrowheads remain. Edge kinds that are not calls (EXPOSES)
 * never get packets.
 *
 * Clicking a card keeps its whole flow path lit, dims the rest and opens the NodeInspector.
 * Double-clicking the card of an API opens its page, as does the button on it.
 */
import {
  useCallback, useEffect, useId, useMemo, useRef, useState, type ButtonHTMLAttributes, type PointerEvent,
  type ReactNode,
} from "react";
import { ArrowUpRight, Maximize, Minus, Pause, Play, Plus } from "lucide-react";
import {
  Button, Chip, Dot, IconButton, WithInspector, cx, usePrefersReducedMotion, type Tone,
} from "@arc-ui/react";
import { nodeLabel } from "@base/catalog";
import {
  BOX_H, BOX_W, egoEdges, elbowPath, elbowPathVertical, flowPair, focusSet, layoutGraph, visibleGraphNodes,
} from "@base/layout";
import { evidenceLabel } from "@base/utils";
import type { ApiGraph, GNode } from "@base/types";
import { useNavigation } from "../nav/navigation";
import { NodeInspector } from "./inspector";

/** Arrowhead for the connectors of one graph. The id has to be unique in the page. */
export function ArrowMarker({ id }: { id: string }) {
  return (
    <defs>
      <marker id={id} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7"
        orient="auto-start-reverse">
        <path d="M 0 1 L 10 5 L 0 9 z" className="flow-arrow" />
      </marker>
    </defs>
  );
}

type FlowTone = "call" | "code" | "meta";

export function FlowToggle({ animate, setAnimate, reduced }: {
  animate: boolean; setAnimate: (value: boolean) => void; reduced: boolean;
}) {
  return (
    <Button variant="ghost" size="sm" aria-pressed={animate} disabled={reduced} onClick={() => setAnimate(!animate)}
      title={reduced ? "Flow animation off (reduced motion)" : animate ? "Pause call flow" : "Play call flow"}>
      {animate ? <Pause size={13} aria-hidden /> : <Play size={13} aria-hidden />}
      {reduced ? "Flow off" : animate ? "Pause flow" : "Play flow"}
    </Button>
  );
}

/** Connector from one card to another. Dashed when it is not a call that stands in the code. */
export function FlowEdge({ id, arrow, d, tone, animate = false, label, dashed }: {
  id: string; arrow: string; d: string; tone: FlowTone; animate?: boolean; label: string; dashed?: boolean;
}) {
  const moving = animate && tone !== "meta";
  return (
    <g className={cx("flow-edge", tone, dashed && "dashed")}>
      <title>{label}</title>
      <path id={id} d={d} className="flow-base" markerEnd={`url(#${arrow})`} />
      {moving && <>
        <path d={d} className="flow-dash" aria-hidden />
        <circle r={tone === "call" ? 3 : 2.2} className="flow-packet" aria-hidden>
          <animateMotion dur="2.8s" repeatCount="indefinite"><mpath href={`#${id}`} /></animateMotion>
        </circle>
      </>}
    </g>
  );
}

/** Card of a node, placed on the canvas. The children stand on the card, beside its button. */
export function FlowCard({ x, y, tone, name, sub, chip, center, selected, faded, children, ...button }: {
  x: number; y: number; tone: Tone; name: string; sub: string; chip?: ReactNode;
  center?: boolean; selected: boolean; faded: boolean; children?: ReactNode;
} & ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <div className="flow-place" style={{ left: x, top: y, width: BOX_W, height: BOX_H }}>
      <button type="button" aria-pressed={selected} {...button}
        className={cx("flow-card", center && "center", selected && "selected", faded && "faded")}>
        <span className="row">
          <Dot tone={tone} size={8} />
          <span className="grow truncate mono">{name}</span>
          {chip}
        </span>
        {sub && <span className="flow-sub truncate">{sub}</span>}
      </button>
      {children}
    </div>
  );
}

function edgeTone(kind: string): FlowTone {
  return kind === "CALLS_API" ? "call" : kind === "EXPOSES" ? "meta" : "code";
}

const TONES: Partial<Record<GNode["kind"], Tone>> = { ApiEndpoint: "accent", ExternalApi: "risk", Service: "ok" };

function nodeSub(node: GNode): string {
  const owner = [node.repo_id, node.service_id].filter(Boolean).join("::");
  if (node.kind === "ApiEndpoint") return [owner, node.props.operation_id].filter(Boolean).join(" · ");
  if (node.kind === "ExternalApi") return node.props.provider || node.props.host || "external";
  if (node.kind === "Service") return node.props.framework || node.props.language || node.repo_id;
  return [owner, node.file && `${node.file.split("/").pop()}:${node.line_start}`].filter(Boolean).join(" · ");
}

const HEAD_H = 34; // room for the floating column pills
const COLUMNS = ["Callers", "This API", "Handler code", "Calls"];
const MAX_HELPERS = 40;
const MAX_ANIMATED = 36;

const helpersByDefault = (graph: ApiGraph) =>
  !!graph.page || graph.nodes.filter((n) => n.kind === "Symbol").length <= MAX_HELPERS;
const isCall = (kind: string) => kind === "CALLS_API" || kind === "HANDLES";

export function EgoGraph({ graph, height: viewHeight = 470 }: { graph: ApiGraph; height?: number }) {
  const { go } = useNavigation();
  const reduced = usePrefersReducedMotion();
  const [playing, setPlaying] = useState(true);
  const [dragging, setDragging] = useState(false);
  const animate = playing && !reduced && !dragging && graph.nodes.length <= 250 && graph.edges.length <= 80;
  const [showHelpers, setShowHelpers] = useState(() => helpersByDefault(graph));
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const centerId = graph.endpoint?.id ?? "";
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = graph.nodes.find((n) => n.id === selectedId);

  const { placed, width, height, pos, flowPairs, animated, heads } = useMemo(() => {
    const nodes = showHelpers ? graph.nodes : visibleGraphNodes(graph.nodes, graph.edges, centerId);
    const edges = egoEdges(graph.edges, centerId);
    const layout = layoutGraph(nodes, edges, centerId);
    const pos = new Map(layout.placed.map((p) => [p.node.id, p]));
    const flowPairs = edges.flatMap((e) => {
      const pair = flowPair(e, pos);
      return pair ? [{ e, pair }] : [];
    });
    return {
      ...layout, pos, flowPairs,
      animated: new Set([...flowPairs].sort((a, b) => Number(isCall(b.e.kind)) - Number(isCall(a.e.kind)))
        .slice(0, MAX_ANIMATED).map((p) => p.e)),
      heads: COLUMNS.flatMap((label, col) => {
        const first = layout.placed.find((p) => p.col === col);
        return first ? [{ label, x: first.x }] : [];
      }),
    };
  }, [graph, centerId, showHelpers]);
  const focus = useMemo(() => selectedId
    ? focusSet(selectedId, flowPairs.map(({ pair }) => ({ from_id: pair.from.node.id, to_id: pair.to.node.id })))
    : null, [selectedId, flowPairs]);

  // A selection never survives another graph.
  useEffect(() => {
    setSelectedId(null);
    setShowHelpers(helpersByDefault(graph));
  }, [centerId, graph]);

  /* Pan and zoom */
  const worldHeight = height + HEAD_H;
  const viewport = useRef<HTMLDivElement>(null);
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const viewRef = useRef(view);
  const interacted = useRef(false);
  const dragMoved = useRef(false);
  const drag = useRef<{ px: number; py: number; vx: number; vy: number } | null>(null);
  const frame = useRef<number | null>(null);

  const scheduleView = useCallback((next: typeof view) => {
    viewRef.current = next;
    frame.current ??= requestAnimationFrame(() => { frame.current = null; setView(viewRef.current); });
  }, []);
  useEffect(() => () => {
    if (frame.current !== null) cancelAnimationFrame(frame.current);
    frame.current = null;
  }, []);
  const fit = useCallback(() => {
    const el = viewport.current;
    if (!el) return;
    const k = Math.max(0.65, Math.min(el.clientWidth / width, el.clientHeight / worldHeight, 1));
    const center = pos.get(centerId);
    scheduleView({
      k,
      x: center ? el.clientWidth / 2 - (center.x + BOX_W / 2) * k : 0,
      y: center ? el.clientHeight / 2 - (center.y + HEAD_H + BOX_H / 2) * k : 0,
    });
  }, [width, worldHeight, pos, centerId, scheduleView]);
  /** Zooms by a factor and keeps the point (x, y) of the viewport where it is. */
  const zoom = useCallback((factor: number, x: number, y: number) => {
    interacted.current = true;
    const v = viewRef.current;
    const k = Math.min(2, Math.max(0.3, v.k * factor));
    scheduleView({ k, x: x - ((x - v.x) / v.k) * k, y: y - ((y - v.y) / v.k) * k });
  }, [scheduleView]);
  const zoomBy = (factor: number) =>
    zoom(factor, (viewport.current?.clientWidth ?? 0) / 2, (viewport.current?.clientHeight ?? 0) / 2);
  useEffect(() => {
    interacted.current = false;
    fit();
    const el = viewport.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const rect = el.getBoundingClientRect();
      zoom(Math.exp(-e.deltaY * 0.0015), e.clientX - rect.left, e.clientY - rect.top);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    const resized = new ResizeObserver(() => { if (!interacted.current) fit(); });
    resized.observe(el);
    return () => { el.removeEventListener("wheel", onWheel); resized.disconnect(); };
  }, [fit, zoom]);

  const onPointerDown = (e: PointerEvent) => {
    drag.current = { px: e.clientX, py: e.clientY, vx: viewRef.current.x, vy: viewRef.current.y };
    dragMoved.current = false;
    try { (e.target as HTMLElement).setPointerCapture?.(e.pointerId); } catch { /* synthetic pointer */ }
  };
  const onPointerMove = (e: PointerEvent) => {
    if (!drag.current) return;
    const dx = e.clientX - drag.current.px;
    const dy = e.clientY - drag.current.py;
    if (Math.abs(dx) + Math.abs(dy) > 4) { dragMoved.current = true; interacted.current = true; setDragging(true); }
    if (dragMoved.current)
      scheduleView({ ...viewRef.current, x: drag.current.vx + dx, y: drag.current.vy + dy });
  };
  const onPointerUp = () => {
    drag.current = null;
    setDragging(false);
    window.setTimeout(() => { dragMoved.current = false; }, 0);
  };

  // Panning only moves this layer, so its content is not rendered again for every frame.
  const layers = useMemo(() => <>
    <svg className="flow-edges" width={width} height={worldHeight} viewBox={`0 0 ${width} ${worldHeight}`} aria-hidden>
      <ArrowMarker id={`arrow-${uid}`} />
      {flowPairs.map(({ e, pair }, i) => {
        const from = { ...pair.from, y: pair.from.y + HEAD_H };
        const to = { ...pair.to, y: pair.to.y + HEAD_H };
        const dim = focus !== null && !(focus.has(pair.from.node.id) && focus.has(pair.to.node.id));
        return (
          <g key={i} opacity={dim ? 0.12 : 1}>
            <FlowEdge id={`edge-${uid}-${i}`} arrow={`arrow-${uid}`} tone={edgeTone(e.kind)}
              d={pair.vertical ? elbowPathVertical(from, to) : elbowPath(from, to)}
              animate={animate && !dim && animated.has(e)}
              dashed={e.evidence?.rule?.startsWith("framework:")}
              label={`${evidenceLabel(e.evidence?.rule, e.props, e.kind)}: ${nodeLabel(pair.from.node)} → ${nodeLabel(pair.to.node)}`} />
          </g>
        );
      })}
    </svg>
    {heads.map(({ label, x }) => <Chip key={label} mono={false} className="flow-head" style={{ left: x }}>{label}</Chip>)}
    {placed.map(({ node, x, y }) => {
      const isCenter = node.id === centerId;
      const canOpen = node.kind === "ApiEndpoint" && !isCenter;
      const open = () => { if (!dragMoved.current) go({ kind: "api", id: node.id }); };
      const name = nodeLabel(node);
      const owner = node.repo_id && node.service_id ? ` · ${node.repo_id}::${node.service_id}` : "";
      return (
        <FlowCard key={node.id} x={x} y={y + HEAD_H} tone={TONES[node.kind] ?? "info"} name={name} sub={nodeSub(node)}
          chip={node.props.deprecated === "true" && <Chip mono={false} tone="off">deprecated</Chip>}
          center={isCenter} selected={node.id === selectedId} faded={focus !== null && !focus.has(node.id)}
          aria-label={`${name} · ${node.kind}${owner}`}
          title={`${name} · ${node.kind}${node.file && ` · ${node.file}:${node.line_start}`}`}
          onClick={() => { if (!dragMoved.current) setSelectedId(node.id); }}
          onDoubleClick={canOpen ? open : undefined}>
          {canOpen && <IconButton size="sm" className="flow-open" label={`Open ${name} API page${owner}`} onClick={open}>
            <ArrowUpRight size={13} aria-hidden /></IconButton>}
        </FlowCard>
      );
    })}
  </>, [width, worldHeight, uid, flowPairs, focus, animate, animated, heads, placed, centerId, selectedId, go]);

  return (
    <WithInspector inspector={selected && (
      <NodeInspector key={selected.id} node={selected} graph={graph} centerId={centerId}
        onClose={() => setSelectedId(null)} onSelect={setSelectedId} />)}>
      <div className="flow-box stack">
        <div className="row wrap dim t-sm">
          <span className="row wrap">
            <Dot tone="accent" size={8} /> API call
            <Dot tone="info" size={8} /> in-service code
            <Dot size={8} /> exposes
          </span>
          {graph.truncated && <Chip mono={false} tone="risk">
            {graph.page ? "Paged" : "Partial"} graph · {graph.total_symbols ?? "?"} symbols · {graph.total_callers ?? "?"} callers</Chip>}
          <span className="spacer" />
          <span className="row" role="group" aria-label="Zoom">
            <IconButton size="sm" label="Zoom out" onClick={() => zoomBy(1 / 1.2)}><Minus size={13} aria-hidden /></IconButton>
            <span className="mono flow-scale">{Math.round(view.k * 100)}%</span>
            <IconButton size="sm" label="Zoom in" onClick={() => zoomBy(1.2)}><Plus size={13} aria-hidden /></IconButton>
            <IconButton size="sm" label="Fit to view" onClick={() => { interacted.current = false; fit(); }}>
              <Maximize size={13} aria-hidden /></IconButton>
          </span>
          <Button variant="ghost" size="sm" aria-pressed={showHelpers} onClick={() => setShowHelpers(!showHelpers)}>
            {showHelpers ? "Hide" : "Show"} internal helpers</Button>
          <FlowToggle animate={animate} setAnimate={setPlaying} reduced={reduced} />
        </div>
        <div ref={viewport} className="flow-view" style={{ height: viewHeight }}
          role="application" aria-label="API flow canvas"
          onPointerDown={onPointerDown} onPointerMove={onPointerMove}
          onPointerUp={onPointerUp} onPointerLeave={onPointerUp}
          onClick={(e) => {
            if (!dragMoved.current && !(e.target as Element).closest(".flow-place")) setSelectedId(null);
          }}>
          <div className="flow-world" style={{
            width, height: worldHeight, transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})`,
          }}>{layers}</div>
        </div>
        <p className="dim t-sm">
          Drag to pan · scroll to zoom · click a node to inspect · use the arrow on an API card to open it</p>
      </div>
    </WithInspector>
  );
}
