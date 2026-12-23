/** Shared types mirroring the studio's HTTP payloads. */

export type MediaType = "text/plain" | "text/markdown";
export type StrategyKind = "ner" | "resolution";
export type FieldType =
  | "text"
  | "textarea"
  | "number"
  | "slider"
  | "boolean"
  | "select";

export interface FieldOption {
  value: string;
  label: string;
}

export interface FieldDescriptor {
  key: string;
  label: string;
  type: FieldType;
  default: unknown;
  advanced?: boolean;
  help?: string;
  min?: number;
  max?: number;
  step?: number;
  integer?: boolean;
  options?: FieldOption[];
  options_source?: string;
  placeholder?: string;
  visible_when?: Record<string, unknown>;
}

export interface StrategyDescriptor {
  id: string;
  name: string;
  kind: StrategyKind;
  status: "ready" | "unavailable";
  summary: string;
  details: string[];
  fields: FieldDescriptor[];
  capabilities: Record<string, boolean>;
  tag?: string;
  install_hint?: string;
}

export interface SourceValues {
  values: string[];
  error?: string | null;
}

export interface ExtractorConfig {
  id: string;
  name: string;
  strategy: string;
  config: Record<string, unknown>;
  builtin: boolean;
  edited: boolean;
  created_at: string;
  updated_at: string;
}

export interface ExtractorProbe {
  chunks: number;
  entities: number;
  relations: number;
  backend_calls: number;
  duration_ms: number;
  warnings: string[];
}

export interface ExtractorTestCheck {
  name: string;
  ok: boolean;
  detail?: string;
  probe?: ExtractorProbe;
}

export interface ExtractorTestResult {
  ok: boolean;
  strategy: string;
  checks: ExtractorTestCheck[];
  models?: string[];
  error?: string | null;
}

export interface Catalog {
  strategies: StrategyDescriptor[];
  resolutions: StrategyDescriptor[];
  defaults: { ner_strategy: string; resolution_strategy: string };
  sources?: Record<string, SourceValues>;
}

export interface AppInfo {
  name: string;
  version: string;
  analysis: string;
  disclaimer: string;
}

export interface StudioLimits {
  max_text_chars: number;
  max_upload_bytes: number;
  max_chunks: number;
  supported_media_types: string[];
}

export interface SampleInfo {
  name: string;
  title: string;
  description: string;
  preset_id?: string | null;
}

export interface ClassSpec {
  id: string;
  name: string;
  color: string;
  description?: string;
}

export interface PredicateSpec {
  id: string;
  name: string;
  color: string;
  description?: string;
  subject_classes: string[];
  object_classes: string[];
}

export interface Preset {
  id: string;
  name: string;
  description: string;
  classes: ClassSpec[];
  predicates: PredicateSpec[];
}

export interface Bootstrap {
  app: AppInfo;
  limits: StudioLimits;
  catalog: Catalog;
  presets: Preset[];
  default_preset: string;
  samples: SampleInfo[];
}

export interface DocumentChunk {
  id: string;
  index: number;
  char_start: number;
  char_end: number;
  byte_start: number;
  byte_end: number;
  heading: string | null;
  slug: string | null;
  text: string;
}

export interface DocumentSection {
  ordinal: number;
  heading: string | null;
  level: number;
  slug: string | null;
  char_start: number;
  char_end: number;
}

export interface MentionAnnotation {
  id: string;
  action: "add_mention";
  created_at: string;
  name: string;
  class_id: string;
  char_start: number;
  char_end: number;
  quote: string;
  source: string;
}

export interface RelationAnnotation {
  id: string;
  action: "add_relation";
  created_at: string;
  subject_id: string;
  object_id: string;
  predicate_id: string;
  quote: string;
  source: string;
}

export type Annotation = MentionAnnotation | RelationAnnotation;

export interface DocumentSummary {
  id: string;
  title: string;
  media_type: MediaType;
  char_count: number;
  byte_count: number;
  chunk_count: number;
  revision_id: string;
  content_digest: string;
  created_at: string;
  annotations: Annotation[];
}

export interface StudioDocument extends DocumentSummary {
  text: string;
  chunks: DocumentChunk[];
  sections: DocumentSection[];
  parser: {
    implementation: string;
    version: string;
    fingerprint: string;
  };
}

export interface Mention {
  id: string;
  name: string;
  quote: string;
  class_id: string;
  char_start: number;
  char_end: number;
  confidence: number;
  source: string;
  chunk_ids: string[];
  entity_id: string;
  annotation_ids: string[];
}

export interface ExtractionEntity {
  id: string;
  name: string;
  class_id: string;
  confidence: number;
  aliases: string[];
  mentions: Mention[];
  mention_count: number;
  chunk_ids: string[];
}

export interface ResolvedEntity {
  id: string;
  name: string;
  class_id: string;
  class_name: string;
  aliases: string[];
  member_ids: string[];
  mention_ids: string[];
  mentions: Mention[];
  mention_count: number;
  first_char: number;
  confidence: number;
  strategy: string;
  merge_reasons: string[];
  source: string;
}

export interface EvidenceSpan {
  char_start: number;
  char_end: number;
  quote: string;
  chunk_ids: string[];
}

export interface Relation {
  id: string;
  subject_id: string;
  object_id: string;
  resolved_subject_id: string;
  resolved_object_id: string;
  subject_name: string;
  object_name: string;
  subject_class_id: string;
  object_class_id: string;
  predicate_id: string;
  predicate_name: string;
  confidence: number;
  source: string;
  evidence: EvidenceSpan[];
  annotation_ids: string[];
  evidence_count: number;
}

export interface GraphNode {
  id: string;
  name: string;
  class_id: string;
  class_name: string;
  mention_count: number;
  confidence: number;
  source: string;
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  predicate_id: string;
  predicate_name: string;
  source_name: string;
  target_name: string;
  relation_ids: string[];
  evidence_count: number;
  confidence: number;
}

export interface ChunkSummary {
  id: string;
  index: number;
  char_start: number;
  char_end: number;
  heading: string | null;
  slug: string | null;
  entity_count: number;
  relation_count: number;
}

export interface ChunkReport {
  chunk_id: string;
  index: number;
  char_start: number;
  char_end: number;
  entities: number;
  relations: number;
  coverage_gaps: number;
  warnings: string[];
  diagnostics: Record<string, unknown>;
}

export interface RunDiagnostics {
  strategy: string;
  resolution_strategy: string;
  duration_ms: number;
  chunk_count: number;
  mention_count: number;
  manual_mention_count: number;
  extraction_entity_count: number;
  entity_count: number;
  relation_count: number;
  self_relations_dropped: number;
  coverage_gap_count: number;
  coverage_gaps: Array<Record<string, unknown>>;
  chunk_reports: ChunkReport[];
  resolution: Record<string, unknown> & {
    strategy?: string;
    input_entities?: number;
    output_entities?: number;
    merged_entities?: number;
    multi_member_clusters?: number;
  };
  limits: Record<string, number>;
  schema_fingerprint: string;
  app_version: string;
}

export interface RunChunking {
  chunk_characters: number;
  overlap_characters: number;
  max_chunks: number;
}

export interface RunResult {
  run_id: string;
  document_id: string;
  created_at: string;
  duration_ms: number;
  analysis: string;
  disclaimer: string;
  config: {
    ner_strategy: string;
    ner_config: Record<string, unknown>;
    resolution_strategy: string;
    resolution_config: Record<string, unknown>;
    resolution_fields: FieldDescriptor[];
    chunking: RunChunking;
    preset_id: string | null;
  };
  schema: {
    fingerprint: string;
    release: string;
    classes: ClassSpec[];
    predicates: PredicateSpec[];
  };
  entities: ResolvedEntity[];
  extraction_entities: ExtractionEntity[];
  mentions: Mention[];
  relations: Relation[];
  graph: { nodes: GraphNode[]; edges: GraphEdge[] };
  chunks: ChunkSummary[];
  annotations: Annotation[];
  diagnostics: RunDiagnostics;
  warnings: string[];
  coverage: Array<Record<string, unknown>>;
}

export interface RunSummary {
  id: string;
  document_id: string;
  document_title: string;
  status: "queued" | "running" | "succeeded" | "failed";
  created_at: string;
  updated_at: string;
  ner_strategy: string;
  resolution_strategy: string;
  error: string | null;
  hint: string | null;
}

export type Selection =
  | { kind: "entity"; id: string }
  | { kind: "edge"; id: string }
  | { kind: "relation"; id: string }
  | { kind: "chunk"; id: string }
  | null;

export interface SelectionRange {
  start: number;
  end: number;
  text: string;
}

export interface FocusRequest {
  start: number;
  end: number;
  token: number;
}
