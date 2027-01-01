export type Summary = {
  snapshot_id: string;
  repository: string;
  kind: "git" | "directory";
  github_url: string | null;
  commit: string | null;
  ref: string | null;
  built_at: string;
  embeddings: string | null;
  index_ready: boolean;
  commits_ingested: number;
  counts: Record<string, number>;
  gaps: Record<string, string[]>;
  graph: {
    nodes: number;
    edges: number;
    labels: { label: string; count: number }[];
    predicates: { predicate: string; count: number }[];
  };
};

export type VocabTerm = {
  name: string;
  definition: string;
  domains: string[];
  ranges: string[];
  compatible?: { domains: string[]; ranges: string[] };
  count: number;
};

export type Schema = { labels: VocabTerm[]; predicates: VocabTerm[] };

export type Example = { group: string; title: string; tooltip: string; query: string; params?: Record<string, unknown> };
export type CypherHelp = {
  dialect: string;
  conventions: { title: string; detail: string }[];
  safety: string;
};

export type SourceLocation = {
  path: string;
  commit: string | null;
  start_line: number;
  end_line: number;
  url: string | null;
};

export type Citation = {
  evidence_id: string;
  quote: string | null;
  locator: string | null;
  source?: SourceLocation;
};

export type RetrievedEntity = {
  id: string;
  labels: string[];
  name: string;
  score: number | null;
  why: string;
  citation_ids: string[];
};

export type RetrievedPassage = {
  id: string;
  text: string;
  owner_id: string | null;
  score: number | null;
  why: string;
  citation_ids: string[];
  metadata: Record<string, unknown> & { kind?: string; path?: string };
};

export type SearchResponse = {
  mode: string;
  status: string;
  entities: RetrievedEntity[];
  passages: RetrievedPassage[];
  relations: { id: string; source_id: string; target_id: string; predicate: string }[];
  citations: Citation[];
  diagnostics?: { gaps?: string[] };
};

export type GraphNode = {
  id: string;
  labels: string[];
  name: string;
  class_id?: string;
  status?: string;
  degree?: number;
  is_seed?: boolean;
  properties?: Record<string, unknown>;
};

export type GraphEdge = {
  id: string;
  source_id: string;
  target_id: string;
  predicate: string;
  evidence_count?: number;
};

export type GraphPage = {
  nodes: GraphNode[];
  edges: GraphEdge[];
  page: { next_cursor: string | null; total_matched_nodes?: number; truncation_reasons?: string[] };
};

export type CypherResponse = {
  columns: string[];
  record_count: number;
  truncated: boolean;
  took_ms: number;
  records: Record<string, unknown>[];
  graph: { nodes: GraphNode[]; edges: GraphEdge[] };
};

export type NodeDetail = {
  id: string;
  labels: string[];
  properties: Record<string, unknown>;
  source_preview?: SourceLocation | null;
  outgoing: { predicate: string; id: string; labels: string[]; name: string | null }[];
  incoming: { predicate: string; id: string; labels: string[]; name: string | null }[];
};

export type SourceRead = SourceLocation & { text: string; truncated: boolean };

export type SearchParams = {
  q: string;
  mode?: string;
  label?: string;
  path_prefix?: string;
  source_kind?: string;
  top_k?: number;
};

export const graphParams = (search: string) => {
  const params = new URLSearchParams(search);
  return {
    seeds: params.getAll("seed"),
    labels: params.getAll("label"),
    predicates: params.getAll("predicate"),
    hops: Number(params.get("hops") ?? "1"),
    fanout: Number(params.get("fanout") ?? "12"),
    limit: Number(params.get("limit") ?? "40"),
    cursor: params.get("cursor") ?? undefined,
  };
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { accept: "application/json", ...init?.headers },
  });
  const body = await response.json().catch(() => ({ error: `HTTP ${response.status}` }));
  if (!response.ok) throw new Error(body.error ?? `HTTP ${response.status}`);
  return body as T;
}

export const api = {
  summary: (signal?: AbortSignal) => request<Summary>("/api/summary", { signal }),
  schema: (signal?: AbortSignal) => request<Schema>("/api/schema", { signal }),
  examples: (signal?: AbortSignal) =>
    request<{ examples: Example[]; help: CypherHelp }>("/api/examples", { signal }),
  search: (params: SearchParams, signal?: AbortSignal) => {
    const query = new URLSearchParams({ q: params.q });
    for (const key of ["mode", "label", "path_prefix", "source_kind"] as const) {
      if (params[key]) query.set(key, params[key] as string);
    }
    if (params.top_k) query.set("top_k", String(params.top_k));
    return request<SearchResponse>(`/api/search?${query}`, { signal });
  },
  subgraph: (search: string, signal?: AbortSignal) =>
    request<GraphPage>(`/api/subgraph?${search}`, { signal }),
  neighborhood: (search: string, signal?: AbortSignal) =>
    request<GraphPage>(`/api/neighborhood?${search}`, { signal }),
  cypher: (query: string, params: Record<string, unknown> | undefined, signal?: AbortSignal) =>
    request<CypherResponse>("/api/cypher", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ query, params }),
      signal,
    }),
  node: (id: string, signal?: AbortSignal) =>
    request<NodeDetail>(`/api/node?id=${encodeURIComponent(id)}`, { signal }),
  source: (path: string, start: number, end: number, preview: boolean, signal?: AbortSignal) =>
    request<SourceRead>(
      `/api/source?path=${encodeURIComponent(path)}&start=${start}&end=${end}${preview ? "&preview=1" : ""}`,
      { signal },
    ),
};
