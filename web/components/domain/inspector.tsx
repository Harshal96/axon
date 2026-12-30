import type { ReactNode } from "react";
import { ArrowDownLeft, ArrowUpRight, Bot, Boxes, Crosshair, ScanSearch } from "lucide-react";
import {
  ButtonLink, Chip, CopyButton, DescriptionList, InspectorPanel, List, ListItem, Tabs, type DescriptionItem,
} from "@arc-ui/react";
import { apiOperation, apiQuestionRef, nodeLabel } from "@base/catalog";
import { egoEdges } from "@base/layout";
import { functionRoute } from "@base/routing";
import { evidenceLabel } from "@base/utils";
import type { ApiGraph, GNode, Route } from "@base/types";
import { useNavigation } from "../nav/navigation";
import { MethodChip, SourceChip } from "./catalog";

const mono = (text: ReactNode) => <span className="mono">{text}</span>;

const copyable = (text: string, label: string) => (
  <span className="mono">{text} <CopyButton label={label} value={text} /></span>
);

const ownFacts = (node: GNode): DescriptionItem[] => {
  const { kind, props } = node;
  const graphql = props.protocol === "graphql";
  if (kind === "Symbol") return [{ label: "Symbol", value: mono(props.qualified || node.name) }];
  if (kind === "ExternalApi") return graphql ? [{ label: "Protocol", value: "GraphQL" }] : [
    { label: "Host", value: props.host && mono(props.host) },
    { label: "URL", value: props.path && mono(props.path) },
  ];
  if (kind !== "ApiEndpoint") return [];
  return [
    { label: "Endpoint", value: mono(nodeLabel(node)) },
    graphql ? { label: "Declaration", value: mono(props.signature || props.coordinate) }
      : { label: "Handler", value: props.operation_id && mono(props.operation_id) },
    { label: "Source", value: <SourceChip api={node} /> },
    ...(props.deprecated === "true"
      ? [{ label: "Status", value: <Chip mono={false} tone="off">deprecated in spec</Chip> }] : []),
  ];
};

/** What the index knows about a node. */
function facts(node: GNode): DescriptionItem[] {
  const { framework, language } = node.props;
  return [
    ...ownFacts(node),
    { label: "Service", value: node.service_id || "external" },
    { label: "Repo", value: node.repo_id },
    ...(node.file ? [{ label: "Location", value: copyable(`${node.file}:${node.line_start}`, "Copy location") }] : []),
    ...(framework ? [{ label: "Framework", value: framework }] : []),
    ...(language ? [{ label: "Language", value: language }] : []),
    { label: "Node ID", value: copyable(node.id, "Copy node ID") },
  ];
}

/** Pages and questions about a node. */
function actions(node: GNode, isCenter: boolean): { icon: ReactNode; label: string; to: Route }[] {
  const { id, kind, repo_id: repo, service_id: service } = node;
  const ask = (label: string, q: string) => ({ icon: <Bot size={14} aria-hidden />, label, to: { kind: "ask", q, repo } as Route });
  return [
    ...(kind === "ApiEndpoint" ? [
      ...(isCenter ? [] : [
        { icon: <Crosshair size={14} aria-hidden />, label: "Centre flow on this API", to: { kind: "api", id } as Route },
      ]),
      ask(`Ask who calls ${nodeLabel(node)}`, `Who calls ${apiQuestionRef(node)}?`),
      ask("Ask what this API calls", `What services does ${apiQuestionRef(node)} call?`),
      ask("Ask if it can be deprecated", `Can ${apiQuestionRef(node)} be deprecated?`),
    ] : []),
    ...(kind === "Symbol" ? [
      { icon: <ScanSearch size={14} aria-hidden />, label: "Find APIs including this function", to: functionRoute(node) },
      ask("Ask which APIs include it", `Which APIs include the function ${JSON.stringify(id)}?`),
    ] : []),
    ...(service ? [{
      icon: <Boxes size={14} aria-hidden />, label: kind === "Service" ? `Open ${service}` : `Open service ${service}`,
      to: { kind: "service", id: service, repo } as Route,
    }] : []),
  ];
}

/** Details of a node in the flow of an API. Goes into `WithInspector`, with a key per node. */
export function NodeInspector({ node, graph, centerId, onClose, onSelect }: {
  node: GNode;
  graph: ApiGraph;
  centerId: string;
  onClose: () => void;
  onSelect: (id: string) => void;
}) {
  const { href } = useNavigation();
  const nodes = new Map(graph.nodes.map((n) => [n.id, n]));
  // The same cleaned edges that the graph draws.
  const connections = egoEdges(graph.edges, centerId).flatMap((edge) => {
    const inbound = edge.to_id === node.id;
    const other = nodes.get(inbound ? edge.from_id : edge.to_id);
    return other && (inbound || edge.from_id === node.id) ? [{ edge, other, inbound }] : [];
  }).sort((a, b) => Number(b.inbound) - Number(a.inbound));
  const isApi = node.kind === "ApiEndpoint";
  const isCenter = node.id === centerId;
  const links = actions(node, isCenter);
  return (
    <InspectorPanel label={`Inspector for ${nodeLabel(node)}`} title={mono(nodeLabel(node))} onClose={onClose}>
      <div className="stack">
        <div className="row wrap">
          <Chip tone="accent">{node.kind}</Chip>
          {isApi && <MethodChip method={apiOperation(node)} />}
          {isCenter && <Chip mono={false}>centred API</Chip>}
        </div>
        <Tabs label="Inspector tabs" items={[
          {
            value: "info", label: "Info", content: (
              <div className="stack">
                {isApi && !isCenter && <ButtonLink href={href({ kind: "api", id: node.id })}>
                  <ArrowUpRight size={14} aria-hidden /> Open API page</ButtonLink>}
                <DescriptionList items={facts(node)} />
                <h3 className="t-label">Connections in this flow</h3>
                {connections.length === 0 ? <p className="dim t-sm">No edges in this graph.</p> : (
                  <List label="Connections in this flow" className="flush">
                    {connections.map(({ edge, other, inbound }, i) => (
                      <ListItem key={i} onOpen={() => onSelect(other.id)}
                        icon={inbound ? <ArrowDownLeft size={13} /> : <ArrowUpRight size={13} />}
                        title={mono(nodeLabel(other))}
                        sub={<>
                          {other.repo_id && `${other.repo_id}::${other.service_id} · `}{edge.kind.toLowerCase()}
                          {edge.sites?.map(({ evidence, props }, n) => (
                            <div key={n}>
                              {evidence?.file && `${evidence.file}:${evidence.line} · `}{evidenceLabel(evidence?.rule, props)}
                            </div>
                          ))}
                        </>} />
                    ))}
                  </List>
                )}
              </div>
            ),
          },
          {
            value: "interact", label: "Interact", content: (
              <div className="stack">
                {links.map(({ icon, label, to }) => <ButtonLink key={label} href={href(to)}>{icon} {label}</ButtonLink>)}
                {!links.length && <p className="dim t-sm">No actions for this node yet.</p>}
                <p className="dim t-sm">Per-node actions live in this tab. Future node surfaces
                  (runs, edits, comments) plug in here.</p>
              </div>
            ),
          },
        ]} />
      </div>
    </InspectorPanel>
  );
}
