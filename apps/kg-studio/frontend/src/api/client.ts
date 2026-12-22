/** Typed fetch client for the KG Studio API. */

import type {
  Annotation,
  Bootstrap,
  DocumentSummary,
  ExtractorConfig,
  ExtractorTestResult,
  RunResult,
  RunSummary,
  SampleInfo,
  SourceValues,
  StudioDocument,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly hint?: string;

  constructor(message: string, status: number, hint?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.hint = hint;
  }
}

function detailMessage(detail: unknown): { message: string; hint?: string } {
  if (typeof detail === "string") return { message: detail };
  if (Array.isArray(detail)) {
    const parts = detail.map((entry) => {
      if (entry && typeof entry === "object") {
        const row = entry as { loc?: unknown[]; msg?: string; type?: string };
        const loc = Array.isArray(row.loc) ? row.loc.join(".") : "";
        return `${loc ? `${loc}: ` : ""}${row.msg ?? row.type ?? "invalid value"}`;
      }
      return String(entry);
    });
    return { message: parts.join("; ") };
  }
  if (detail && typeof detail === "object") {
    const row = detail as { message?: unknown; hint?: unknown; detail?: unknown };
    if (typeof row.message === "string") {
      return {
        message: row.message,
        hint: typeof row.hint === "string" ? row.hint : undefined,
      };
    }
    if (typeof row.detail === "string") return { message: row.detail };
    return { message: JSON.stringify(detail) };
  }
  return { message: "Unexpected response from the studio API." };
}

function parseBody(text: string): unknown {
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  form?: FormData;
  signal?: AbortSignal;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const init: RequestInit = {
    method: options.method ?? "GET",
    signal: options.signal,
  };
  if (options.form) {
    init.body = options.form;
  } else if (options.body !== undefined) {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(options.body);
  }

  let response: Response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
    throw new ApiError(
      "Cannot reach the studio API. Is the backend running on port 8765?",
      0,
    );
  }

  const text = await response.text();
  const data = parseBody(text);
  if (!response.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data
        ? (data as { detail: unknown }).detail
        : data;
    const { message, hint } = detailMessage(detail);
    throw new ApiError(message, response.status, hint);
  }
  return data as T;
}

export interface RunConfigPayload {
  ner_strategy: string;
  ner_config: Record<string, unknown>;
  resolution_strategy: string;
  resolution_config: Record<string, unknown>;
  classes: Array<{
    id: string;
    name: string;
    color: string;
    description?: string;
  }>;
  predicates: Array<{
    id: string;
    name: string;
    color: string;
    subject_classes: string[];
    object_classes: string[];
  }>;
  preset_id: string | null;
}

export const api = {
  bootstrap(signal?: AbortSignal): Promise<Bootstrap> {
    return request<Bootstrap>("/api/bootstrap", { signal });
  },

  listDocuments(signal?: AbortSignal): Promise<{ documents: DocumentSummary[] }> {
    return request("/api/documents", { signal });
  },

  getDocument(id: string, signal?: AbortSignal): Promise<StudioDocument> {
    return request(`/api/documents/${encodeURIComponent(id)}`, { signal });
  },

  deleteDocument(id: string): Promise<{ removed: boolean; document_id: string }> {
    return request(`/api/documents/${encodeURIComponent(id)}`, { method: "DELETE" });
  },

  createFromText(
    text: string,
    title: string,
    mediaType: "text/plain" | "text/markdown",
  ): Promise<StudioDocument> {
    return request("/api/documents/text", {
      method: "POST",
      body: { text, title, media_type: mediaType },
    });
  },

  upload(file: File, title?: string): Promise<StudioDocument> {
    const form = new FormData();
    form.append("file", file, file.name);
    if (title && title.trim()) form.append("title", title.trim());
    return request("/api/documents/upload", { method: "POST", form });
  },

  listSamples(): Promise<{ samples: SampleInfo[] }> {
    return request("/api/samples");
  },

  openSample(name: string): Promise<StudioDocument> {
    return request(`/api/samples/${encodeURIComponent(name)}/documents`, {
      method: "POST",
      body: {},
    });
  },

  createRun(documentId: string, config: RunConfigPayload): Promise<RunSummary> {
    return request("/api/runs", {
      method: "POST",
      body: { document_id: documentId, config },
    });
  },

  getRun(id: string): Promise<RunSummary> {
    return request(`/api/runs/${encodeURIComponent(id)}`);
  },

  getRunResult(id: string): Promise<RunResult> {
    return request(`/api/runs/${encodeURIComponent(id)}/result`);
  },

  documentRuns(id: string): Promise<{ runs: RunSummary[] }> {
    return request(`/api/documents/${encodeURIComponent(id)}/runs`);
  },

  addMention(
    documentId: string,
    payload: { name: string; class_id: string; start: number; end: number },
  ): Promise<{ document_id: string; annotations: Annotation[]; annotation: Annotation }> {
    return request(`/api/documents/${encodeURIComponent(documentId)}/annotations`, {
      method: "POST",
      body: { action: "add_mention", ...payload },
    });
  },

  addRelation(
    documentId: string,
    payload: {
      subject_id: string;
      object_id: string;
      predicate_id: string;
      quote?: string;
    },
  ): Promise<{ document_id: string; annotations: Annotation[]; annotation: Annotation }> {
    return request(`/api/documents/${encodeURIComponent(documentId)}/annotations`, {
      method: "POST",
      body: { action: "add_relation", ...payload },
    });
  },

  removeAnnotation(
    documentId: string,
    annotationId: string,
  ): Promise<{ document_id: string; annotations: Annotation[] }> {
    return request(
      `/api/documents/${encodeURIComponent(documentId)}/annotations/${encodeURIComponent(annotationId)}`,
      { method: "DELETE" },
    );
  },

  models(baseUrl?: string): Promise<SourceValues & { source: string }> {
    const query = baseUrl ? `?base_url=${encodeURIComponent(baseUrl)}` : "";
    return request(`/api/models${query}`);
  },

  listExtractorConfigs(): Promise<{ configs: ExtractorConfig[] }> {
    return request("/api/extractor-configs");
  },

  createExtractorConfig(payload: {
    name: string;
    strategy: string;
    config: Record<string, unknown>;
  }): Promise<ExtractorConfig> {
    return request("/api/extractor-configs", { method: "POST", body: payload });
  },

  updateExtractorConfig(
    id: string,
    payload: { name?: string; strategy?: string; config?: Record<string, unknown> },
  ): Promise<ExtractorConfig> {
    return request(`/api/extractor-configs/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: payload,
    });
  },

  deleteExtractorConfig(id: string): Promise<unknown> {
    return request(`/api/extractor-configs/${encodeURIComponent(id)}`, { method: "DELETE" });
  },

  resetExtractorConfig(id: string): Promise<ExtractorConfig> {
    return request(`/api/extractor-configs/${encodeURIComponent(id)}/reset`, {
      method: "POST",
      body: {},
    });
  },

  testExtractorConfig(id: string): Promise<ExtractorTestResult> {
    return request(`/api/extractor-configs/${encodeURIComponent(id)}/test`, {
      method: "POST",
      body: {},
    });
  },

  exportUrl(runId: string, format: "json" | "markdown" | "csv"): string {
    return `/api/runs/${encodeURIComponent(runId)}/export?format=${format}`;
  },
};
