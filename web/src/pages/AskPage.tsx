/* Questions about the graph. An answer is made of rows of the graph, each with its place in the code. */
import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, Bot } from "lucide-react";
import {
  Button, CodeBlock, Disclosure, EmptyState, List, ListItem, PageHeader, PageLink, Problem, Tile, errorMessage,
  useNow,
} from "@arc-ui/react";
import {
  Composer, Message, MessageList, ModelPicker, StreamList, Suggestions, ThinkingLoader, type ModelOption,
} from "@arc-ui/react/ai";
import { AskResultGraph, MethodChip, useNavigation } from "@components";
import { citationRoute } from "@base/routing";
import type { AnswerRow, AskResponse, Citation } from "@base/types";
import * as api from "@client";
import type { AskEngine } from "@client";
import { citationParts, formatDuration, interpretation, toFacts } from "../lib/ask-format";
import { buildAskGraph, layoutAskGraph } from "../lib/ask-graph";

const ENGINES: (ModelOption & { id: AskEngine })[] = [
  { id: "auto", name: "Auto", sub: "Deterministic first, model second" },
  { id: "deterministic", name: "Deterministic", sub: "Graph intents only — never a model", speed: 5, quality: 4, cost: 1 },
  { id: "model", name: "Model", sub: "Drafts a read-only graph query (server LLM)", speed: 2, quality: 4, cost: 4 },
];
const EXAMPLES = ["What services does POST /checkout call?", "Who calls POST /v1/charges?", "Which APIs include the function price_cart?"];
const SKILLS = ["Service dependencies", "Callers", "Outbound APIs", "Functions → APIs", "Deprecation", "Catalog listings"];

/** Rows that an answer shows at first. */
const FEW = 8;

/** A question and what came of it. It waits for the answer while it has neither one nor an error. */
interface Turn { question: string; response?: AskResponse; error?: string; seconds?: number }

/** API, service or function that an answer names. Opens its page. */
function CitationLink({ citation }: { citation: Citation }) {
  const { href } = useNavigation();
  const { method, path, repo, service } = citationParts(citation);
  return (
    <PageLink className="row wrap" href={href(citationRoute(citation))}>
      {method && <MethodChip method={method} />}
      <span className="mono link">{path}</span>
      {service && <span className="dim t-xs">{repo ? `${repo}::${service}` : service}</span>}
    </PageLink>
  );
}

const placeOf = ({ file, line }: Citation) => file && `${file}:${line}`;

function Row({ row: { source, target, via, rule, confidence }, highlighted }: { row: AnswerRow; highlighted: boolean }) {
  const { href } = useNavigation();
  const place = (via && placeOf(via)) || placeOf(source);
  return (
    <ListItem current={highlighted}
      title={
        <span className="row wrap" title={confidence ? `Confidence: ${confidence}` : undefined}>
          <CitationLink citation={source} />
          {target && <>
            <ArrowRight size={14} className="dim" role="img" aria-label="calls" />
            <CitationLink citation={target} />
          </>}
        </span>
      }
      sub={(place || rule) && (
        <span className="mono dim t-xs">
          {via && place ? <PageLink href={href(citationRoute(via))}>{place}</PageLink> : place}
          {rule && ` · ${rule}`}
        </span>
      )} />
  );
}

function Answer({ response, seconds, streaming, graphOpen, onToggleGraph }: {
  response: AskResponse; seconds?: number; streaming: boolean; graphOpen: boolean; onToggleGraph: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const { answer, summary, rows = [], citations, blind_spots: spots = [], bindings, intent, cypher, evidence } = response;
  const shown = expanded ? rows : rows.slice(0, FEW);
  const fullGraph = useMemo(() => buildAskGraph(rows), [response]);
  const graph = useMemo(() => buildAskGraph(shown), [response, expanded]);
  const layout = useMemo(() => layoutAskGraph(graph), [graph]);
  const { headline, bullets } = toFacts(answer);
  const interpreted = interpretation(bindings);
  return <>
    <p>{summary || headline}</p>
    {rows.length > 0 && (
      <List label="Graph answer rows">
        {shown.map((row, i) => (
          <Row key={i} row={row} highlighted={selectedId !== null
            && [row.source, row.target, row.via].some((citation) => citation?.node_id === selectedId)} />
        ))}
      </List>
    )}
    {rows.length > FEW && <Button variant="ghost" size="sm" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      {expanded ? "Show fewer" : `Show all ${rows.length}`}</Button>}
    {!rows.length && !spots.length && bullets.length > 0 && <StreamList items={bullets} streaming={streaming} />}
    {!rows.length && citations.length > 0 && (
      <List label="Citations">
        {citations.map((citation) => (
          <ListItem key={citation.node_id}
            title={<span title={placeOf(citation) || citation.node_id}><CitationLink citation={citation} /></span>}
            sub={citation.file && <span className="mono dim t-xs">{placeOf(citation)}</span>} />
        ))}
      </List>
    )}
    <AskResultGraph full={fullGraph} data={graph} layout={layout} rowCount={rows.length} citations={citations}
      expanded={expanded} open={graphOpen} onToggle={onToggleGraph} selectedId={selectedId} onSelect={setSelectedId}
      fetchGraph={api.fetchGraph} />
    {spots.length > 0 && (
      <Disclosure label={`Not visible to static analysis (${spots.length})`} defaultOpen={!rows.length}>
        <StreamList items={spots} />
      </Disclosure>
    )}
    <Disclosure label={<span className="dim t-sm">
      {interpreted && `Interpreted as ${interpreted} · `}{response.model_used ? "Model" : "Deterministic"}
      {seconds !== undefined && ` · ${formatDuration(seconds)}`}
      {!response.grounded && <span className="t-off"> · not grounded</span>}
      {intent === "ambiguous" && <span className="t-off"> · ambiguous</span>} · Details</span>}>
      <div className="stack">
        <p className="muted t-sm">Intent: {intent}</p>
        {cypher && <CodeBlock label="Graph query" wrap code={cypher} />}
        {evidence.length > 0 && <CodeBlock label="Evidence" wrap code={JSON.stringify(evidence, null, 2)} />}
      </div>
    </Disclosure>
  </>;
}

/** Time since it came up. Not announced, because it never stands still. */
function Elapsed() {
  const [start] = useState(Date.now);
  return <span aria-hidden> · {formatDuration((useNow(100) - start) / 1000)}</span>;
}

export function AskPage({ initial }: { initial?: string }) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [engine, setEngine] = useState<AskEngine>("auto");
  const [graphOf, setGraphOf] = useState<number>();
  const sentInitial = useRef(false);
  const last = turns.at(-1);
  const asking = last !== undefined && !last.response && !last.error;

  const ask = async (question: string) => {
    const start = Date.now();
    const settle = (outcome: Partial<Turn>) => setTurns((all) => [...all.slice(0, -1), { question, ...outcome }]);
    setTurns((all) => [...all, { question }]);
    try {
      const response = await api.ask(question, engine);
      settle({ response, seconds: (Date.now() - start) / 1000 });
    } catch (error) {
      settle({ error: errorMessage(error) });
    }
  };
  useEffect(() => {
    const question = initial?.trim();
    if (!question || sentInitial.current) return;
    sentInitial.current = true;
    void ask(question);
  }, [initial]);

  return <>
    <PageHeader title="Ask about your APIs" sub="Answers from indexed code, with source evidence." />
    <MessageList label="Conversation with Axon" busy={asking}
      doneText={last?.error ? "" : "Axon has answered."}
      footer={<>
        {!turns.length && <Suggestions items={EXAMPLES} onSelect={ask} />}
        <Composer label="Ask a question" placeholder="Ask Axon…" size={turns.length ? "md" : "lg"} autoFocus
          dictation={{ language: "en-US" }}
          tools={<ModelPicker models={ENGINES} value={engine} onChange={(id) => setEngine(id as AskEngine)} />}
          hint={__AXON_DEMO__
            ? "Demo build — answers need the live API" : "Answers come only from the indexed graph"}
          onSend={(question) => !asking && void ask(question)} />
      </>}>
      {!turns.length && <EmptyState icon={<Bot size={20} />} title="What Axon can answer" text={SKILLS.join(" · ")} />}
      {turns.flatMap(({ question, response, error, seconds }, i) => [
        <Message key={`${i} question`} from="user">{question}</Message>,
        <Message key={`${i} answer`} from="assistant" author="Axon" avatar={<Tile size="sm"><Bot size={12} /></Tile>}>
          {response ? (
            <Answer response={response} seconds={seconds} streaming={i === turns.length - 1}
              graphOpen={graphOf === i} onToggleGraph={() => setGraphOf(graphOf === i ? undefined : i)} />
          ) : error ? (
            <Problem title="Ask failed" error={error} onRetry={asking ? undefined : () => void ask(question)} />
          ) : <ThinkingLoader label={<>Querying the graph<Elapsed /></>} />}
        </Message>,
      ])}
    </MessageList>
  </>;
}
