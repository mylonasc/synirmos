export type Kind = "" | "code" | "docs";
export type SearchRequest = { q: string; kind: Kind; path: string };
export type Snapshot = {
  repository: string;
  commit: string;
  indexed_at: string;
  counts: Record<string, number>;
  gaps: Record<string, string[]>;
  qa_enabled?: boolean;
  embeddings?: string;
  linked?: boolean;
};

export type Location = { commit: string; path: string; start_line: number; end_line: number; url: string };
export type Source = Location & { text: string; truncated: boolean };
export type Citation = { evidence_id: string; source?: Location; quote: string | null; locator: string | null };
export type Entity = { id: string; name: string; labels: string[]; citation_ids: string[]; status: string };
export type Relation = {
  id: string; source_id: string; target_id: string; predicate: string; citation_ids: string[];
  properties: { module?: string };
};
export type Passage = {
  id: string; text: string; owner_id: string | null; citation_ids: string[];
  metadata: { path?: string; kind?: string; heading?: string };
};
export type Context = {
  commit: string; status: "complete" | "partial" | "empty"; entities: Entity[];
  passages: Passage[]; relations: Relation[]; citations: Citation[];
  diagnostics: { gaps: string[] };
};

export const predicates = ["DOCUMENTS", "DEFINES", "CONTAINS", "OF_FILE", "MENTIONS_SYMBOL"] as const;
export type Predicate = "" | typeof predicates[number];

export type ToolResult = Partial<Context> & {
  subgraph?: Context; error?: string; cypher?: string; parameters?: Record<string, unknown>;
  rows?: Record<string, unknown>[]; text?: string; path?: string; url?: string;
};
export type ToolCall = { id: string; name: string; arguments: Record<string, unknown>; result: ToolResult; status: string };
export type QaResponse = { answer: string; commit: string; tool_calls: ToolCall[] };

async function responseJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const detail = await response.json().catch(() => ({})) as { error?: string };
    throw new Error(detail.error ?? `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

async function get<T>(route: string, params: Record<string, string>, signal: AbortSignal): Promise<T> {
  const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value !== ""));
  return responseJson<T>(await fetch(`/api/${route}?${query}`, { signal }));
}

export const api = {
  snapshot: (signal: AbortSignal) => get<Snapshot>("snapshot", {}, signal),
  search: (request: SearchRequest, signal: AbortSignal) => get<Context>("search", request, signal),
  related: (id: string, predicate: Predicate, hops: 1 | 2, signal: AbortSignal) =>
    get<Context>("related", { id, predicate, hops: String(hops) }, signal),
  source: (source: Location, signal: AbortSignal) => get<Source>("source", {
    path: source.path, start: String(source.start_line), end: String(Math.min(source.end_line, source.start_line + 79)),
  }, signal),
  qa: async (question: string) => responseJson<QaResponse>(await fetch("/api/qa", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question }),
  })),
};
