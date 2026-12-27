export interface OntologyEntitySpec {
  parents?: string[];
  definition?: string;
  description?: string;
}

export interface OntologyRelationSpec {
  domain?: string | string[];
  range?: string | string[];
  inverse_of?: string;
  symmetric?: boolean;
  transitive?: boolean;
  definition?: string;
  description?: string;
}

export interface OntologyDict {
  entities: Record<string, OntologyEntitySpec>;
  relations: Record<string, OntologyRelationSpec>;
}

export interface SuggestedQuery {
  label: string;
  query: string;
  filters: string;
  entity_types: string;
  reasoning: boolean;
}

export interface OntologyPreset {
  label: string;
  description: string;
  ontology: OntologyDict;
  suggested_queries: SuggestedQuery[];
  source_kind?: "dict" | "file";
  class_count?: number;
  relation_count?: number;
}

export interface OntologyRootSummary {
  id: string;
  external_id?: string | null;
  name: string;
  descendant_count: number;
  definition?: string;
}

export interface OntologySummary {
  mode: "dict" | "large";
  source_kind: "dict" | "file";
  source_name?: string | null;
  format: string;
  class_count: number;
  property_count: number;
  tbox_relation_count: number;
  fingerprint?: string | null;
  top_roots: OntologyRootSummary[];
  full_po_available: boolean;
  slice_po_available: boolean;
}

export interface OntologyIndexStatus {
  rag_available: boolean;
  ready: boolean;
  generation_id: string | null;
  total_terms: number;
  class_count: number;
  property_count: number;
  vector_search: "exact" | "ann" | null;
  embedding_label: string;
  embedding_provider_id: string;
  embedding_dimension: number | null;
}

export interface EmbeddingConfigView {
  mode: "hash" | "provider" | "none";
  provider_id: string | null;
  provider_kind?: string;
  model?: string;
  dimension: number | null;
  consented?: boolean;
  label: string;
}

export interface EmbeddingProviderChoice {
  id: string;
  label: string;
  kind: string;
  model: string;
  needs_consent: boolean;
  default_dimension: number | null;
}

export interface OntologySearchHit {
  term_id: string;
  term_kind: "ontology_class" | "ontology_property";
  name: string;
  external_id: string | null;
  definition: string;
  score: number;
  lexical_rank: number | null;
  vector_rank: number | null;
  parents: string[];
  namespace: string | null;
  subsets: string[];
  status: string;
  synonyms: string[];
  relations: [string, string][];
}

export interface OntologySlicePreview {
  slice_fingerprint: string;
  parent_schema_fingerprint: string;
  class_count: number;
  predicate_count: number;
  classes: Array<{
    class_id: string;
    external_id: string | null;
    name: string;
    definition: string;
  }>;
  predicates: Array<{
    property_id: string;
    name: string;
  }>;
}

export interface OntologySearchRequest {
  query: string;
  mode?: "hybrid" | "lexical" | "vector";
  top_k?: number;
  kind?: "ontology_class" | "ontology_property" | null;
  branch?: string | null;
  preview_slice?: boolean;
  max_classes?: number;
  max_predicates?: number;
  consent?: boolean;
}

export interface OntologySearchResponse {
  query: string;
  mode: string;
  indexed: boolean;
  elapsed_ms: number;
  receipt_fingerprint: string | null;
  hits: OntologySearchHit[];
  slice: OntologySlicePreview | null;
}

export interface OntologyTermRef {
  id: string;
  name: string;
  external_id?: string | null;
}

export interface OntologyTermCard {
  term_id: string;
  term_kind: "ontology_class" | "ontology_property";
  name: string;
  external_id: string | null;
  definition: string;
  status: string;
  namespace: string | null;
  subsets: string[];
  synonyms: string[];
  parents: OntologyTermRef[];
  children: OntologyTermRef[];
  total_children: number;
  descendant_count: number;
  relations_out: Array<{
    predicate: string;
    target_id: string;
    target_name: string;
  }>;
  domains: OntologyTermRef[];
  ranges: OntologyTermRef[];
}

export interface SyncOntologyIndexRequest {
  vector_search?: "exact" | "ann" | "auto";
  embedding_provider_id?: string | null;
  embedding_dimension?: number | null;
  consent?: boolean;
  force_rebuild?: boolean;
}

export interface SyncOntologyIndexResponse {
  generation_id: string;
  ontology_fingerprint: string;
  reused: boolean;
  total_terms: number;
  class_count: number;
  property_count: number;
  vector_search: "exact" | "ann";
  elapsed_ms: number;
  embedding_config: EmbeddingConfigView;
  ontology_index: OntologyIndexStatus;
}

export interface AgentLoopLinkSuggestion {
  mention_key: string;
  mention_name: string;
  mention_class: string;
  status: string;
  candidates: Array<{
    entity_id: string;
    name: string;
    class_id: string;
    score: number;
  }>;
}

export interface AgentLoopReportView {
  cached: boolean;
  attempts: number;
  repairs: number;
  tool_steps: number;
  abstained: boolean;
  reason: string | null;
  prompt_chars: number;
  exposure_fingerprint: string | null;
  tbox_exposed_count: number;
  abox_exposed_count: number;
  tool_trace: Array<Record<string, unknown>>;
  diagnostics: string[];
  link_suggestions: AgentLoopLinkSuggestion[];
}

export interface SimpleSampleNote {
  id: string;
  title: string;
  preset: string;
  key: string;
  replaces_key?: string;
  media_type: "text/plain" | "text/markdown";
  metadata: Record<string, string | number | boolean>;
  text: string;
}

export interface CypherPreset {
  label: string;
  query: string;
}

export interface SimpleDocumentRecord {
  key: string;
  revision_id: string;
  document_id: string;
  source_kind: "text" | "markdown" | "pdf";
  chunks: number;
  sections: number;
  metadata: Record<string, string | number | boolean>;
  engine: string;
  context: string;
  preview: string;
  ingested_at: string;
  supersedes?: string | null;
  replaced_by?: string | null;
  run_id?: string | null;
  batches?: number | null;
}

export interface SimpleGraphEntitySummary {
  id: string;
  labels: string[];
  name: string | null;
}

export interface SimpleGraphRelationSummary {
  source: string | null;
  predicate: string;
  target: string | null;
}

export interface SimpleGraphSummary {
  entity_count: number;
  relation_count: number;
  structural_count: number;
  entities: SimpleGraphEntitySummary[];
  relations: SimpleGraphRelationSummary[];
}

export interface SimpleIndexStatus {
  rag_available: boolean;
  ready: boolean;
  stale: boolean;
  needs_rebuild: boolean;
  reason: string;
  generation_id: string | null;
  indexed_commit: number | null;
  graph_commit: number | null;
}

export interface EngineChoice {
  id: string;
  label: string;
  needs_consent: boolean;
  provider_id?: string;
  supports_large_ontology?: boolean;
}

export interface SimpleState {
  preset: string;
  ontology: OntologyDict;
  ontology_summary?: OntologySummary;
  ontology_index?: OntologyIndexStatus;
  embedding_config?: EmbeddingConfigView;
  embedding_providers?: EmbeddingProviderChoice[];
  presets: Record<string, OntologyPreset>;
  samples: SimpleSampleNote[];
  cypher_presets: CypherPreset[];
  documents: SimpleDocumentRecord[];
  graph: SimpleGraphSummary;
  index: SimpleIndexStatus;
  engines: EngineChoice[];
  default_docling_url: string;
}

export interface SaveOntologyResponse {
  preset: string;
  ontology: OntologyDict;
  ontology_summary?: OntologySummary;
  ontology_index?: OntologyIndexStatus;
  entity_types: string[];
  relation_types: string[];
}

export interface SyncIndexResponse {
  generation_id: string;
  mode: string;
  embedded: number;
  reused: number;
  removed: number;
  total: number;
  reason: string;
  index: SimpleIndexStatus;
}

export interface SubgraphNode {
  entity_id: string;
  labels: string[];
  properties: {
    name?: string;
    class_id?: string;
    approval?: string;
    [key: string]: unknown;
  };
  evidence_ids: string[];
  degree: number;
  is_seed: boolean;
}

export interface SubgraphEdge {
  relationship_id: string;
  source_id: string;
  target_id: string;
  predicate_id: string;
  properties: {
    predicate?: string;
    polarity?: string;
    approval?: string;
    [key: string]: unknown;
  };
  evidence_ids: string[];
}

export interface SubgraphEvidenceSpan {
  revision_id: string;
  start: number;
  end: number;
}

export interface SubgraphEvidence {
  evidence_id: string;
  span: SubgraphEvidenceSpan | null;
  locator?: string | null;
  quote?: string | null;
  source_instance?: string | null;
  properties: Record<string, unknown>;
}

export interface SubgraphPageMeta {
  total_matched_nodes: number;
  total_matched_edges: number;
  returned_nodes: number;
  returned_edges: number;
  truncated: boolean;
  truncation_reasons: string[];
  next_cursor: string | null;
  commit_horizon: number;
  elapsed_ms: number;
  scope: Record<string, unknown>;
}

export interface SimpleGraphPayload {
  status: string;
  classes: Array<{ id: string; name: string; definition: string }>;
  predicates: Array<{ id: string; name: string; definition: string }>;
  entities: SubgraphNode[];
  supports: SubgraphEdge[];
  evidence: SubgraphEvidence[];
  structure: {
    nodes: Array<Record<string, unknown>>;
    edges: Array<[string, string, string]>;
    mentions: Array<[string, string]>;
    mention_evidence: Record<string, string[]>;
  };
  identity_decisions: unknown[];
  sources: Array<{
    id: string;
    title: string;
    key: string;
    source_kind: string;
    replaced_by?: string | null;
  }>;
  page: SubgraphPageMeta;
}

export interface SimpleSourceDocument {
  id: string;
  title: string;
  key: string;
  text: string;
  source_kind: string;
  metadata: Record<string, unknown>;
}

export interface EntityCitationPassage {
  id: string;
  kind: string;
  title: string;
  document_title: string | null;
  pages: number[];
  source_key: string | null;
  revision_id: string | null;
  span_start: number | null;
  span_end: number | null;
  text: string;
  entities: SubgraphNode[];
}

export interface EntityCitationsResponse {
  entity_id: string;
  name: string;
  labels: string[];
  citations: SubgraphEvidence[];
  passages: EntityCitationPassage[];
}

export type ContextMode = "none" | "structural" | "graph" | "hybrid";

export interface SimpleIngestRequest {
  key: string;
  text: string;
  media_type?: "text/plain" | "text/markdown";
  metadata?: Record<string, string | number | boolean> | null;
  engine?: string;
  provider_id?: string | null;
  context_mode?: ContextMode;
  consent?: boolean;
  ontology_slice_max_classes?: number;
  ontology_slice_max_predicates?: number;
  ontology_search_mode?: "hybrid" | "lexical" | "vector";
  max_tool_steps?: number;
  max_repairs?: number;
}

export interface SimpleReplaceRequest extends SimpleIngestRequest {
  replacing: string;
}

export interface SimpleIngestResponse {
  document: SimpleDocumentRecord;
  diagnostics: string[];
  link_candidates?: unknown[];
  agent_report?: AgentLoopReportView | null;
  graph: SimpleGraphSummary;
  index: SimpleIndexStatus;
}

export interface SimplePdfIngestParams {
  file: File;
  key?: string;
  metadata?: Record<string, string | number | boolean> | null;
  doclingUrl?: string;
  engine?: string;
  providerId?: string | null;
  contextMode?: ContextMode;
  consent?: boolean;
  runId?: string;
  maxPagesPerBatch?: number;
  bypassDoclingCache?: boolean;
}

export interface DoclingCheckResponse {
  url: string;
  available: boolean;
}

export interface IngestProgressSnapshot {
  run_id: string;
  status: string;
  stage: string;
  total_batches: number;
  completed_batches: number;
  total_passages: number;
  completed_passages: number;
  cached_passages: number;
  conversion_reused: boolean;
  entities: number;
  relationships: number;
  passages: number;
  elapsed_ms: number;
  message: string;
  error: string | null;
}

export interface ExtractionConfigSummary {
  extractor?: string;
  provider?: string | null;
  model?: string | null;
  label?: string;
  context_mode?: string;
  on_schema_error?: string;
  ontology_fingerprint?: string | null;
  ontology_classes?: number;
  ontology_relations?: number;
  max_pages_per_batch?: number;
}

export interface PdfIngestRunView {
  run_id: string;
  filename: string;
  key: string;
  engine?: string;
  ontology_preset?: string;
  extraction_config?: ExtractionConfigSummary;
  status: string;
  stage: string;
  active: boolean;
  can_cancel: boolean;
  can_resume: boolean;
  started_at: string | null;
  updated_at: string | null;
  error: string | null;
  partial_conversion?: boolean;
  conversion_error_count?: number;
  conversion_errors?: string[];
  diagnostics?: string[];
  domain_entities_added?: number | null;
  domain_relations_added?: number | null;
  progress: IngestProgressSnapshot;
  document: SimpleDocumentRecord | null;
  report?: {
    run_id: string;
    batches: number;
    batches_reused: number;
    conversion_reused: boolean;
    passages_cached: number;
    passages_extracted: number;
    entities: number;
    relationships: number;
    passages: number;
    diagnostics: string[];
    rejected: string[];
  } | null;
}

export interface IngestRunsResponse {
  runs: PdfIngestRunView[];
}

export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR";

export interface LogEntry {
  seq: number;
  timestamp: string;
  level: LogLevel;
  logger: string;
  stage: string;
  message: string;
  fields: Record<string, unknown>;
}

export interface LogsResponse {
  level: LogLevel;
  entries: LogEntry[];
  next_seq: number;
}

export type RetrievalMode = "graph" | "lexical" | "vector" | "hybrid";

export interface SimpleRetrieveRequest {
  query: string;
  mode: RetrievalMode;
  filters?: Record<string, string | number | boolean> | null;
  entity_types?: string[] | null;
  reasoning: boolean;
  max_tokens: number;
  top_k: number;
  include_ontology?: boolean;
  ontology_top_k?: number;
}

export interface RetrievedCitation {
  evidence_id: string;
  version_id: string;
  quote: string | null;
  locator: string | null;
  span: SubgraphEvidenceSpan | null;
  source_instance: string;
  text_origin: string;
}

export interface RetrievedPassage {
  id: string;
  text: string;
  owner_id: string | null;
  score: number | null;
  why: string;
  status: string;
  locator: string | null;
  citation_ids: string[];
  metadata: Record<string, unknown>;
}

export interface RetrievedEntity {
  id: string;
  labels: string[];
  name: string;
  score: number | null;
  why: string;
  status: string;
  citation_ids: string[];
  properties: Record<string, unknown>;
}

export interface RetrievedRelation {
  id: string;
  source_id: string;
  predicate: string;
  target_id: string;
  score: number | null;
  hop: number;
  why: string;
  status: string;
  citation_ids: string[];
  properties: Record<string, unknown>;
}

export interface RetrievedInference {
  derivation: string;
  source_id: string;
  predicate: string;
  target_id: string;
  base_relationship_ids: string[];
  citation_ids: string[];
  why: string;
}

export interface RetrievalDiagnostics {
  mode: RetrievalMode;
  valid_time: string;
  info_horizon: string;
  token_budget: number | null;
  estimated_tokens: number;
  truncated: boolean;
  metadata_scans: number;
  hydrated_records: number;
  embed_calls: number;
  gaps: string[];
  uncited_record_ids: string[];
  generation_id: string | null;
}

export interface RetrievalContextPayload {
  query: string;
  mode: RetrievalMode;
  status: "complete" | "partial" | "empty";
  passages: RetrievedPassage[];
  entities: RetrievedEntity[];
  relations: RetrievedRelation[];
  inferences: RetrievedInference[];
  citations: RetrievedCitation[];
  diagnostics: RetrievalDiagnostics;
}

export interface SimpleRetrieveResponse {
  markdown: string;
  context: RetrievalContextPayload;
  ontology_hits?: OntologySearchHit[];
  tbox_receipt_fingerprint?: string | null;
  query_embedding_calls?: number | null;
}

export interface SimpleCypherResponse {
  columns: string[];
  rows: Record<string, unknown>[];
  count: number;
}

export interface PruneIndexesResponse {
  pruned_generations: string[];
  reclaimed_bytes: number;
  orphaned_temp_dirs: number;
  skipped_active: string[];
  index: SimpleIndexStatus;
}

export type ProviderKind = "openai" | "ollama";

export interface ProviderProfileView {
  id: string;
  name: string;
  kind: ProviderKind;
  base_url: string;
  organization?: string | null;
  chat_model: string;
  embedding_model: string;
  supports_chat: boolean;
  supports_embeddings: boolean;
  timeout: number;
  num_gpu?: number | null;
  keep_alive?: number | null;
  max_retries: number;
  check_embedding_ctx_length: boolean;
  use_env_api_key: boolean;
  has_api_key: boolean;
  api_key_source: "saved" | "environment" | null;
}

export interface ProviderProfileSavePayload {
  id: string;
  name: string;
  kind: ProviderKind;
  base_url: string;
  organization?: string | null;
  chat_model: string;
  embedding_model: string;
  supports_chat: boolean;
  supports_embeddings: boolean;
  timeout?: number;
  use_env_api_key?: boolean;
  api_key?: string | null;
  clear_api_key?: boolean;
}

export interface ProviderCatalogProbePayload {
  kind: ProviderKind;
  base_url: string;
  api_key?: string | null;
  organization?: string | null;
  provider_id?: string | null;
  timeout?: number;
}

export interface ModelCatalogItem {
  id?: string;
  name?: string;
  model?: string;
  [key: string]: unknown;
}

export interface ModelCapabilities {
  gliner: boolean;
  "gliner-relex": boolean;
  ollama: boolean;
  openai: boolean;
}

export interface ModelSettingsData {
  gliner_checkpoint: string;
  gliner_threshold: number;
  jere: {
    max_context_chars: number;
    max_observation_chars: number;
    max_tool_steps: number;
    request_timeout_seconds: number;
    inline_known_entities: number;
    enable_graph_tools: boolean;
    allow_repeated_entity_quotes: boolean;
    max_attempts: number;
  };
  [key: string]: unknown;
}

export interface ModelsStateResponse {
  settings: ModelSettingsData;
  providers: ProviderProfileView[];
  capabilities: ModelCapabilities;
}
