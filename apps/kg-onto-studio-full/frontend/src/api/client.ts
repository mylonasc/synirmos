import type {
  LogLevel,
  LogsResponse,
  OntologyDict,
  SaveOntologyResponse,
  SimpleGraphPayload,
  SimpleSourceDocument,
  SimpleState,
  SyncIndexResponse,
} from "./types";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function parseResponse<T>(res: Response): Promise<T> {
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!res.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data
        ? String((data as { detail: unknown }).detail)
        : `HTTP ${res.status} ${res.statusText}`;
    throw new ApiError(res.status, detail);
  }
  return data as T;
}

async function getJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const res = await fetch(url, {
    method: "GET",
    headers: { Accept: "application/json" },
    signal,
  });
  return parseResponse<T>(res);
}

async function postJson<T>(url: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const res = await fetch(url, {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
    signal,
  });
  return parseResponse<T>(res);
}

export interface GraphQueryParams {
  document_id?: string;
  revision_id?: string;
  seed_entity_id?: string;
  query?: string;
  query_mode?: "graph" | "lexical" | "vector" | "hybrid";
  project?: string;
  entity_type?: string;
  hops?: number;
  fanout?: number;
  limit?: number;
  max_edges?: number;
  cursor?: string;
}

export const simpleApi = {
  getState: (signal?: AbortSignal) => getJson<SimpleState>("/api/simple/state", signal),

  saveOntology: (ontology: OntologyDict, preset?: string | null) =>
    postJson<SaveOntologyResponse>("/api/simple/ontology", {
      ontology,
      preset: preset ?? null,
    }),

  getGraph: (params: GraphQueryParams = {}, signal?: AbortSignal) => {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null && v !== "") {
        qs.set(k, String(v));
      }
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return getJson<SimpleGraphPayload>(`/api/simple/graph${suffix}`, signal);
  },

  getSource: (revisionId: string, signal?: AbortSignal) =>
    getJson<SimpleSourceDocument>(
      `/api/simple/sources/${encodeURIComponent(revisionId)}`,
      signal,
    ),

  syncIndex: () => postJson<SyncIndexResponse>("/api/simple/sync-index", {}),

  reset: () => postJson<{ reset: boolean }>("/api/simple/reset", {}),
};

export const logsApi = {
  list: (
    params: { limit?: number; level?: LogLevel; stage?: string; since?: number } = {},
    signal?: AbortSignal,
  ) => {
    const qs = new URLSearchParams();
    if (params.limit) qs.set("limit", String(params.limit));
    if (params.level) qs.set("level", params.level);
    if (params.stage) qs.set("stage", params.stage);
    if (params.since !== undefined) qs.set("since", String(params.since));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return getJson<LogsResponse>(`/api/logs${suffix}`, signal);
  },

  setLevel: (level: LogLevel) => postJson<{ level: LogLevel }>("/api/logs/level", { level }),

  clear: () => postJson<{ cleared: number; level: LogLevel }>("/api/logs/clear", {}),
};
