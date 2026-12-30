import { useEffect, useId, useRef, useState } from "react";
import { ArrowRight } from "lucide-react";
import { cx, plural, usePrefersReducedMotion } from "@arc-ui/react";
import type { Group, WorkspaceMap, WorkspaceRoute } from "@base/workspace";
import { ArrowMarker, FlowEdge, FlowToggle } from "./graph";

export function WorkspaceFlow({ map, route, select }: {
  map: WorkspaceMap;
  route: WorkspaceRoute;
  select: (from?: string, to?: string) => void;
}) {
  const reduced = usePrefersReducedMotion();
  const [playing, setPlaying] = useState(true);
  const [width, setWidth] = useState(200);
  const [height, setHeight] = useState(0);
  const viewport = useRef<HTMLDivElement>(null);
  const wires = useRef<SVGSVGElement>(null);
  const uid = useId().replace(/[^a-zA-Z0-9]/g, "");
  useEffect(() => {
    const observer = new ResizeObserver(entries => {
      for (const entry of entries) {
        if (entry.target === viewport.current) setHeight(entry.contentRect.height);
        else setWidth(entry.contentRect.width);
      }
    });
    observer.observe(viewport.current!);
    observer.observe(wires.current!);
    return () => observer.disconnect();
  }, []);

  const { left, right, edges } = map;
  const asyncMode = route.flow === "async";
  const source = asyncMode ? "Producer" : "Caller";
  const target = asyncMode ? "Consumer" : "Destination";
  const unit = asyncMode ? "flow" : "call";
  // Fit both columns to the available space, scrolling before labels overlap.
  const step = Math.max(42, Math.min(58, Math.floor(height / right.length)));
  const from = route.from, to = route.to;
  const dense = edges.length > 80;
  const animate = !dense && !reduced && playing;
  const positions = new Map(right.map((group, index) => [group, step * (index + 0.5)]));
  const highlighted = edges.filter(edge => (!from || edge.from.id === from) && (!to || edge.to.id === to));
  const connected = new Set(highlighted.flatMap(edge => [edge.from, edge.to]));
  const column = (items: Group[], side: "from" | "to") => <div className="workspace-column" style={{ gridAutoRows: step }}>
    {items.map(group => {
      const selected = group.id === route[side];
      const outbound = side === "from";
      const count = outbound ? group.outgoing : group.incoming;
      const external = group.kind === "external" || group.kind === "unresolved";
      const status = group.status && group.status !== "complete" ? group.status : "";
      const sub = external ? group.kind === "external" ? "External provider" : "Target unknown"
        : group.kind === "unowned" ? "No service" : plural(group.apis, "API");
      const label = `${outbound ? source : target} ${group.label} · ${sub}${status && ` · ${status}`} · ${plural(count, unit)}`;
      return <button className={cx("workspace-node", group.kind, selected && "selected",
        !route.upstream && !selected && !connected.has(group) && (from || to) && "muted")}
        key={group.id} type="button" title={label} aria-label={label} aria-pressed={selected}
        onClick={() => outbound ? select(selected ? undefined : group.id) : select(undefined, selected ? undefined : group.id)}>
        <span className="workspace-name">{group.service || group.label}</span>
        <span className="workspace-meta">{group.service ? group.repo : sub}{status && <strong> · {status}</strong>}</span>
        <span className="workspace-count mono">{count}</span>
      </button>;
    })}
  </div>;

  return <section className="workspace-flow" aria-label={asyncMode ? "Async flow graph" : "Directed call graph"}>
    <div className="workspace-bar">
      <strong>{source}s</strong><ArrowRight size={14} aria-hidden /><strong>{target}s</strong>
      <span className="spacer" />
      {dense ? <span className="muted">Flow paused for large graph</span>
        : <FlowToggle animate={animate} setAnimate={setPlaying} reduced={reduced} />}
    </div>
    <div className="workspace-scroll" ref={viewport}>
      <div className="workspace-grid" style={{ gridAutoRows: right.length * step }}>
        {column(left, "from")}
        <svg ref={wires} width="100%" height="100%" className="workspace-wires" aria-label={asyncMode ? "Async connections" : "Call connections"}>
          <ArrowMarker id={`arrow-${uid}`} />
          {edges.map(({ from: a, to: b, count }, i) => {
            const y1 = positions.get(a)!, y2 = positions.get(b)!;
            const path = `M0 ${y1} C${width * .5} ${y1}, ${width * .5} ${y2}, ${width - 2} ${y2}`;
            const active = route.upstream || ((!from || from === a.id) && (!to || to === b.id));
            const selected = a.id === from && b.id === to;
            const choose = () => selected ? select() : select(a.id, b.id);
            const title = `${a.label} → ${b.label} · ${plural(count, unit)}`;
            return <g key={JSON.stringify([a.id, b.id])} className={cx("workspace-edge", !active && "faint")}
              role="button" tabIndex={0} aria-pressed={selected} aria-label={title}
              onClick={choose} onKeyDown={e => {
                if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(); }
              }}>
              <path d={path} fill="none" stroke="transparent" strokeWidth={12} />
              <FlowEdge arrow={`arrow-${uid}`} label={title} id={`workspace-${uid}-${i}`} d={path}
                tone={b.kind === "unresolved" ? "meta" : b.kind === "external" ? "code" : "call"}
                animate={animate && active && i < 36} />
            </g>;
          })}
        </svg>
        {column(right, "to")}
      </div>
    </div>
  </section>;
}
