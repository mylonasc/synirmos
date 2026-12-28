import type {
  DoclingCheckResponse,
  EntityCitationsResponse,
  IngestRunsResponse,
  LogLevel,
  LogsResponse,
  ModelCatalogItem,
  ModelSettingsData,
  ModelsStateResponse,
  OntologyDict,
  OntologySearchRequest,
  OntologySearchResponse,
  OntologyTermCard,
  PdfIngestRunView,
  ProviderCatalogProbePayload,
  ProviderProfileSavePayload,
  ProviderProfileView,
  PruneIndexesResponse,
  SaveOntologyResponse,
  SimpleCypherResponse,
  SimpleGraphPayload,
  SimpleIngestRequest,
  SimpleIngestResponse,
  SimplePdfIngestParams,
  SimpleReplaceRequest,
  SimpleRetrieveRequest,
  SimpleRetrieveResponse,
  SimpleSourceDocument,
  SimpleState,
  SyncIndexResponse,
  SyncOntologyIndexRequest,
  SyncOntologyIndexResponse,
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

  importOntologyPreset: (presetKey: string) =>
    postJson<SaveOntologyResponse>("/api/simple/ontology/import", {
      preset_key: presetKey,
    }),

  uploadOntologyFile: async (file: File): Promise<SaveOntologyResponse> => {
    const form = new FormData();
    form.append("file", file, file.name);
    const res = await fetch("/api/simple/ontology/upload", {
      method: "POST",
      headers: { Accept: "application/json" },
      body: form,
    });
    return parseResponse<SaveOntologyResponse>(res);
  },

  syncOntologyIndex: (options?: SyncOntologyIndexRequest) =>
    postJson<SyncOntologyIndexResponse>("/api/simple/ontology/sync-index", options ?? {}),

  searchOntology: (payload: OntologySearchRequest) =>
    postJson<OntologySearchResponse>("/api/simple/ontology/search", payload),

  getOntologyTerm: (termId: string, signal?: AbortSignal) =>
    getJson<OntologyTermCard>(
      `/api/simple/ontology/terms/${encodeURIComponent(termId)}`,
      signal,
    ),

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

  getEntityCitations: (entityId: string, signal?: AbortSignal) =>
    getJson<EntityCitationsResponse>(
      `/api/simple/entities/${encodeURIComponent(entityId)}/citations`,
      signal,
    ),

  ingestText: (payload: SimpleIngestRequest) =>
    postJson<SimpleIngestResponse>("/api/simple/ingest", payload),

  replaceText: (payload: SimpleReplaceRequest) =>
    postJson<SimpleIngestResponse>("/api/simple/replace", payload),

  checkDocling: (doclingUrl: string) =>
    postJson<DoclingCheckResponse>("/api/simple/docling-check", { docling_url: doclingUrl }),

  startPdfIngestAsync: async (params: SimplePdfIngestParams): Promise<PdfIngestRunView> => {
    const form = new FormData();
    form.append("file", params.file, params.file.name);
    if (params.key) form.append("key", params.key);
    if (params.doclingUrl) form.append("docling_url", params.doclingUrl);
    if (params.engine) form.append("engine", params.engine);
    if (params.providerId) form.append("provider_id", params.providerId);
    if (params.contextMode) form.append("context_mode", params.contextMode);
    if (params.consent) form.append("consent", "true");
    if (params.runId) form.append("run_id", params.runId);
    if (params.maxPagesPerBatch) {
      form.append("max_pages_per_batch", String(params.maxPagesPerBatch));
    }
    if (params.bypassDoclingCache) {
      form.append("bypass_docling_cache", "true");
    }
    if (params.metadata && Object.keys(params.metadata).length > 0) {
      form.append("metadata", JSON.stringify(params.metadata));
    }
    const res = await fetch("/api/simple/ingest-pdf-async", {
      method: "POST",
      headers: { Accept: "application/json" },
      body: form,
    });
    if (res.status === 415 || res.status === 404) {
      throw new ApiError(
        res.status,
        "Studio backend does not recognize /api/simple/ingest-pdf-async yet (HTTP " +
          res.status +
          "). Restart kg-onto-studio-full to load the updated backend routes.",
      );
    }
    return parseResponse<PdfIngestRunView>(res);
  },

  listIngestRuns: (signal?: AbortSignal) =>
    getJson<IngestRunsResponse>("/api/simple/ingest-runs", signal),

  cancelIngestRun: (runId: string) =>
    postJson<PdfIngestRunView>(`/api/simple/ingest-runs/${encodeURIComponent(runId)}/cancel`, {}),

  syncIndex: (options?: {
    force_rebuild?: boolean;
    retire_previous?: boolean;
    embedding_provider_id?: string | null;
    embedding_dimension?: number | null;
    consent?: boolean;
  }) => postJson<SyncIndexResponse>("/api/simple/sync-index", options ?? {}),

  pruneIndexes: () => postJson<PruneIndexesResponse>("/api/simple/prune-indexes", {}),

  retrieve: (payload: SimpleRetrieveRequest) =>
    postJson<SimpleRetrieveResponse>("/api/simple/retrieve", payload),

  runCypher: (query: string) =>
    postJson<SimpleCypherResponse>("/api/simple/cypher", { query }),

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

export const modelsApi = {
  getState: (signal?: AbortSignal) => getJson<ModelsStateResponse>("/api/models/state", signal),

  saveSettings: (settings: ModelSettingsData) =>
    postJson<ModelSettingsData>("/api/models", settings),

  saveProvider: (payload: ProviderProfileSavePayload) =>
    postJson<ProviderProfileView>("/api/models/providers", payload),

  deleteProvider: (providerId: string) =>
    postJson<{ deleted: string }>(
      `/api/models/providers/${encodeURIComponent(providerId)}/delete`,
      {},
    ),

  probeCatalog: (payload: ProviderCatalogProbePayload) =>
    postJson<{ models: ModelCatalogItem[] }>("/api/models/providers/catalog", payload),

  discoverCatalog: (providerId: string) =>
    postJson<{ models: ModelCatalogItem[] }>(
      `/api/models/providers/${encodeURIComponent(providerId)}/catalog`,
      {},
    ),
};
