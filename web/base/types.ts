/* Axon base — shared DOMAIN data model (mirrors /api/v1 response shapes).
   App + components speak only this. Look-and-feel types live in ui.ts. */

export type NodeKind = "Repo" | "Service" | "SourceFile" | "Symbol"
  | "ApiEndpoint" | "ApiSpec" | "ApiClient" | "ExternalApi";

export interface GNode {
  id: string;
  kind: NodeKind;
  name: string;
  label?: string;
  repo_id: string;
  service_id: string;
  file: string;
  line_start: number;
  line_end: number;
  props: Record<string, string>;
  api_count?: number;
  resolver?: string;
}

export interface GEdge {
  props?: Record<string, string>;
  confidence?: string;
  evidence?: { file?: string; line?: number; rule?: string; detail?: string };
  from_id: string;
  to_id: string;
  kind: string;
  sites?: CallSite[];
}

export interface CallSite extends Omit<GEdge, "sites"> {
  reason?: string;
  target_repo?: string;
  target_service?: string;
  candidate_nodes?: GNode[];
}

export interface WorkspaceNode {
  id: string;
  kind: "repo" | "service" | "api" | "external" | "unresolved";
  label: string;
  repo_id: string;
  service_id: string;
  provider: string;
  graph_status: string;
  file_degraded?: number | null;
  handled: boolean;
  handlers?: { id: string; file: string; line: number; end_line: number }[];
}

export interface WorkspaceCall {
  source_ids: string[];
  target_id: string;
  caller_id: string;
  caller: string;
  repo_id: string;
  service_id: string;
  file: string;
  line: number;
  column?: number;
  rule: string;
  confidence: string;
  pinned_legacy?: boolean;
  plugin?: string;
}

export interface WorkspaceAsyncFlow {
  source_id: string; source_repo: string; source_service: string;
  target_id: string; target_repo: string; target_service: string;
  kind: "queue" | "outbox" | "event" | "job";
  channel: string;
  file: string; line: number;
  target_file: string; target_line: number;
  rule: string; plugin: string;
}

export interface WorkspaceGraph {
  publication_id: string;
  nodes: WorkspaceNode[];
  calls: WorkspaceCall[];
  async_flows?: WorkspaceAsyncFlow[];
  index_plugins?: string[];
  limitations: string[];
}

export interface ApiGraph {
  publication_id?: string;
  page?: number;
  has_more?: boolean;
  truncated?: boolean;
  total_symbols?: number;
  total_callers?: number;
  endpoint: GNode | null;
  nodes: GNode[];
  edges: GEdge[];
}

export interface ApiDetail {
  publication_id?: string;
  endpoint: GNode;
  handler: GNode | null;
  handler_source_path?: string;
  handlers?: GNode[];
  handler_edges?: { props: Record<string, string> }[];
  outbound: GNode[];
  outbound_sites?: CallSite[];
  callers: GNode[];
  caller_sites?: CallSite[];
  caller_edges?: GEdge[];
  schema_edges?: GEdge[];
  deprecatable: boolean;
  correction_llm_configured?: boolean;
}

export interface ApiView {
  detail: ApiDetail;
  graph: ApiGraph;
}

export interface CorrectionCall {
  to_service: string; to_method: string; to_path: string; to_repo?: string;
  evidence_file: string; evidence_line: number; evidence_text: string;
}
export interface CorrectionSuppress { to_repo?: string; to_service?: string; from_client?: string; reason: string }
export interface CorrectionBody {
  handler?: string; add_calls?: CorrectionCall[]; suppress?: CorrectionSuppress[]; prompt?: string;
}
export interface CorrectionPreview {
  endpoint: string; service: string;
  diffs: Record<string, string>;
  effects: Record<string, unknown>[];
  warnings: string[];
  draft?: CorrectionBody | null;
  llm_configured?: boolean;
  correction_writable?: boolean;
  applied?: boolean;
  job_id?: string;
}
export interface IndexJobStatus {
  job_id: string; status: string; phase?: string; done?: number; total?: number;
  error?: string; result?: Record<string, unknown> | null;
}

export interface Citation {
  repo_id?: string;
  service_id?: string;
  node_id: string;
  label: string;
  file: string;
  line: number;
}

export interface AnswerRow {
  source: Citation;
  target?: Citation | null;
  via?: Citation | null;
  rule: string;
  confidence?: string | null;
}

export interface AskResponse {
  publication_id?: string;
  answer: string;
  intent: string;
  citations: Citation[];
  evidence: Record<string, unknown>[];
  cypher: string;
  model_used: boolean;
  grounded: boolean;
  summary?: string;
  rows?: AnswerRow[];
  blind_spots?: string[];
  bindings?: Record<string, string>[];
}

export type AskGraphNodeKind = "endpoint" | "external" | "symbol" | "service";
export interface AskGraphNode {
  id: string; kind: AskGraphNodeKind; label: string; sub: string; service: string; repo: string;
  citation: Citation | null;
}
export interface AskGraphEdge {
  from: string; to: string; kind: "call" | "include"; count: number;
  viaLabel: string; rule: string; confidence: string;
}
export interface AskGraphData {
  graphable: boolean; aggregated: boolean;
  nodes: AskGraphNode[]; edges: AskGraphEdge[];
  totals: { apis: number; calls: number; services: number; rows: number };
}

export interface ImpactResult {
  publication_id?: string; indexed_commit?: string;
  affected_endpoint_ids?: string[]; limitations?: string[];
  changed_files: string[];
  changed_symbols: string[];
  affected_apis: string[];
  affected_services: string[];
  markdown?: string;
}

export interface OnboardReport {
  draft_yaml: string;
  services: Record<string, unknown>[];
  ambiguities: string[];
  notes: string[];
  evidence?: Record<string, string[]>;
  written?: boolean;
}

/** Model thinking effort (Arc base/types vocabulary, used by the
 *  copied ModelPicker). Axon's ask engines don't expose effort yet. */
export type Effort = "low" | "medium" | "high" | "max";

export interface SourceLocation { file: string; line: number; column: number }
export interface FieldSelection extends SourceLocation { alias: string; conditional: boolean }
export interface ConsumedCall extends SourceLocation {
  plugin?: string;
  repo_id: string; service_id: string; symbol_id: string; symbol: string;
  via: string; confidence: string; conditional: boolean; conditional_invocation: boolean;
  rule: string; operation: string; operation_kind: string;
  operation_file: string; operation_line: number; operation_column: number;
  selection_file: string; selection_line: number; selection_column: number;
  selections: FieldSelection[]; routing_rule: string; uri_ref: string;
  diagnostic: string; attempted_coordinates: string[]; reason: string;
  provider_evidence: string[]; client_evidence: string[];
}
export type TargetStatus = "resolved" | "external" | "unresolved";
export interface ConsumedTarget {
  provider?: string;
  id: string; name: string; protocol: string; method: string; path: string;
  coordinate: string; operation_kind: string; repo_id: string; service_id: string;
  status: TargetStatus; resolved: boolean; reason: string; calls: ConsumedCall[];
}
export interface ConsumedApis {
  publication_id?: string;
  summary: { targets: number; calls: number; invocations: number } & Record<TargetStatus, number>;
  targets: ConsumedTarget[];
}
export interface ConsumedFilters {
  service?: string; unowned?: boolean; q?: string; protocol?: string;
  operation?: string; destination?: string; status?: TargetStatus | "mismatch";
}

export type Route = { repo?: string } & (
  | { kind: "workspace"; flow?: "async"; group?: "service"; from?: string; to?: string; upstream?: boolean; q?: string }
  | { kind: "services" }
  | { kind: "service"; id: string }
  | { kind: "apis"; service?: string }
  | ({ kind: "consumed" } & ConsumedFilters)
  | { kind: "api"; id: string; service?: string }
  | { kind: "ask"; q?: string }
  | { kind: "function"; q?: string; used?: string[]; defined?: string[]; kindFilter?: string[]; sort?: FunctionSort; fn?: string; hideHandlers?: boolean; unreached?: boolean; group?: boolean; offset?: number }
  | { kind: "impact" }
  | { kind: "onboard" });


export type FunctionSort = "usage" | "apis" | "callers" | "name";
export interface FunctionOwner { key: string; kind: string; id: string; label: string }
export interface Facet { key: string; label: string; count: number }
export interface FunctionUse { key: string; repo_id: string; service_id: string; api_count: number }
export interface FunctionRow {
  symbol: GNode; owner: FunctionOwner; package: string;
  api_count: number; service_count: number; caller_count: number;
  used_in: FunctionUse[]; same_name_count: number; is_handler: boolean; min_depth: number | null;
}
export interface FunctionsPage {
  items: FunctionRow[]; total: number;
  facets: { used_in: Facet[]; defined_in: Facet[]; kind: Facet[] };
}
export interface FunctionDetail {
  source_path?: string;
  symbol: GNode; owner: FunctionOwner; package: string;
  apis: { endpoint: GNode; path: GNode[]; depth: number; confidence: string; edges: GEdge[] }[];
  callers: { symbol: GNode; owner: FunctionOwner; confidence: string;
    evidence: { file?: string; line?: number; rule?: string; detail?: string }; rule?: string }[];
}
export interface FunctionQuery {
  q?: string; repo?: string; used_in?: string[]; defined_in?: string[]; kind?: string[];
  sort?: FunctionSort; hide_handlers?: boolean; unreached?: boolean; limit?: number; offset?: number;
}
