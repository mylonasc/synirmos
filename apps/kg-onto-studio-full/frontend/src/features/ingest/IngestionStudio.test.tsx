import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { SimpleState } from "../../api/types";
import { simpleApi } from "../../api/client";
import { IngestionStudio } from "./IngestionStudio";

const BASE_STATE: SimpleState = {
  preset: "architecture",
  ontology: {
    entities: { Component: {}, Service: { parents: ["Component"] } },
    relations: { REQUIRES: { domain: "Component", range: "Component" } },
  },
  presets: {
    architecture: {
      label: "Service architecture",
      description: "Component / Service",
      ontology: {
        entities: { Component: {}, Service: { parents: ["Component"] } },
        relations: { REQUIRES: { domain: "Component", range: "Component" } },
      },
      suggested_queries: [],
    },
  },
  samples: [
    {
      id: "gateway-auth",
      title: "Gateway auth note",
      preset: "architecture",
      key: "guide",
      media_type: "text/plain",
      metadata: { project: "Apollo" },
      text: "Gateway depends on Keycloak for OIDC.",
    },
  ],
  cypher_presets: [],
  documents: [
    {
      key: "guide",
      revision_id: "revision:abc123",
      document_id: "doc:1",
      source_kind: "text",
      chunks: 1,
      sections: 0,
      metadata: { project: "Apollo" },
      engine: "demo",
      context: "none",
      preview: "Gateway depends on Keycloak for OIDC.",
      ingested_at: "2026-12-26T12:00:00+00:00",
      replaced_by: null,
    },
  ],
  graph: {
    entity_count: 2,
    relation_count: 1,
    structural_count: 2,
    entities: [],
    relations: [],
  },
  index: {
    rag_available: true,
    ready: false,
    stale: false,
    needs_rebuild: false,
    reason: "stale",
    generation_id: null,
    indexed_commit: null,
    graph_commit: 1,
  },
  engines: [
    { id: "demo", label: "Built-in pattern extractor", needs_consent: false },
    { id: "llm:openai", label: "JERE · OpenAI", needs_consent: true, provider_id: "openai" },
  ],
  default_docling_url: "http://127.0.0.1:5001",
};

function renderStudio(state = BASE_STATE) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <IngestionStudio state={state} />
    </QueryClientProvider>,
  );
}

describe("IngestionStudio", () => {
  beforeEach(() => {
    vi.spyOn(simpleApi, "listIngestRuns").mockResolvedValue({ runs: [] });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("checks Docling health and starts an async resumable PDF run", async () => {
    const user = userEvent.setup();
    vi.spyOn(simpleApi, "checkDocling").mockResolvedValue({
      url: "http://127.0.0.1:5001",
      available: true,
    });
    const startSpy = vi.spyOn(simpleApi, "startPdfIngestAsync").mockResolvedValue({
      run_id: "pdf-run-42",
      filename: "spec.pdf",
      key: "spec",
      status: "converting",
      stage: "converting",
      active: true,
      can_cancel: true,
      can_resume: false,
      started_at: "2026-12-26T12:00:00Z",
      updated_at: "2026-12-26T12:00:01Z",
      error: null,
      progress: {
        run_id: "pdf-run-42",
        status: "converting",
        stage: "converting",
        total_batches: 4,
        completed_batches: 1,
        total_passages: 12,
        completed_passages: 3,
        cached_passages: 0,
        conversion_reused: false,
        entities: 5,
        relationships: 4,
        passages: 3,
        elapsed_ms: 420,
        message: "Converting",
        error: null,
      },
      document: null,
    });

    renderStudio();

    await user.click(screen.getByRole("button", { name: /Check Docling/i }));
    expect(await screen.findByText("Docling online")).toBeInTheDocument();

    const file = new File([new Uint8Array([37, 80, 68, 70])], "spec.pdf", {
      type: "application/pdf",
    });
    const input = screen.getByLabelText("Select PDF file");
    await user.upload(input, file);

    await user.click(screen.getByRole("button", { name: /Start Resumable PDF Ingest/i }));
    await waitFor(() => expect(startSpy).toHaveBeenCalledTimes(1));
    expect(startSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        file,
        key: "spec",
        engine: "demo",
        maxPagesPerBatch: 10,
      }),
    );
    expect(await screen.findByText(/Started resumable PDF ingest run "pdf-run-42"/i)).toBeInTheDocument();
  });

  it("ingests a text document with metadata tags", async () => {
    const user = userEvent.setup();
    const ingestSpy = vi.spyOn(simpleApi, "ingestText").mockResolvedValue({
      document: {
        key: "billing",
        revision_id: "revision:new1",
        document_id: "doc:2",
        source_kind: "text",
        chunks: 1,
        sections: 0,
        metadata: { project: "Apollo" },
        engine: "demo",
        context: "none",
        preview: "BillingService depends on Gateway.",
        ingested_at: "2026-12-26T12:01:00Z",
        replaced_by: null,
      },
      diagnostics: [],
      graph: {
        entity_count: 3,
        relation_count: 2,
        structural_count: 4,
        entities: [],
        relations: [],
      },
      index: BASE_STATE.index,
    });

    renderStudio();

    // Add metadata tag project=Apollo
    await user.type(screen.getByLabelText("Metadata key"), "project");
    await user.type(screen.getByLabelText("Metadata value"), "Apollo");
    await user.click(screen.getByLabelText("Add metadata tag"));
    expect(screen.getByText("project=Apollo")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Text & Markdown/i }));
    await user.type(screen.getByLabelText("Text document key"), "billing");
    await user.type(screen.getByLabelText("Document Content"), "BillingService depends on Gateway.");
    await user.click(screen.getByRole("button", { name: /Ingest Document/i }));

    await waitFor(() => expect(ingestSpy).toHaveBeenCalledTimes(1));
    expect(ingestSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        key: "billing",
        metadata: { project: "Apollo" },
        engine: "demo",
      }),
    );
    expect(await screen.findByText(/Ingested "billing"/i)).toBeInTheDocument();
  });

  it("loads a sample note and triggers revision replacement from the Documents Library", async () => {
    const user = userEvent.setup();
    const replaceSpy = vi.spyOn(simpleApi, "replaceText").mockResolvedValue({
      document: {
        key: "guide",
        revision_id: "revision:v2",
        document_id: "doc:1",
        source_kind: "text",
        chunks: 1,
        sections: 0,
        metadata: { project: "Apollo" },
        engine: "demo",
        context: "none",
        preview: "Gateway depends on Vault.",
        ingested_at: "2026-12-26T12:05:00Z",
        replaced_by: null,
        supersedes: "revision:abc123",
      },
      diagnostics: [],
      graph: {
        entity_count: 2,
        relation_count: 1,
        structural_count: 3,
        entities: [],
        relations: [],
      },
      index: BASE_STATE.index,
    });

    renderStudio();

    // Click Replace in the Documents Library
    await user.click(screen.getByRole("button", { name: /^Replace$/i }));
    await user.type(screen.getByLabelText("Document Content"), "Gateway depends on Vault.");
    await user.click(screen.getByRole("button", { name: /Replace Revision/i }));

    await waitFor(() => expect(replaceSpy).toHaveBeenCalledTimes(1));
    expect(replaceSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        key: "guide",
        replacing: "revision:abc123",
      }),
    );
  });

  it("surfaces Partial Conversion badge and Docling errors when a PDF run partially fails", async () => {
    vi.spyOn(simpleApi, "listIngestRuns").mockResolvedValue({
      runs: [
        {
          run_id: "pdf-partial-1",
          filename: "paper.pdf",
          key: "paper",
          status: "completed",
          stage: "completed",
          active: false,
          can_cancel: false,
          can_resume: false,
          started_at: "2026-12-26T16:22:24Z",
          updated_at: "2026-12-26T16:22:35Z",
          error: null,
          partial_conversion: true,
          conversion_error_count: 26,
          conversion_errors: ["CUDA out of memory. Tried to allocate 100.00 MiB."],
          diagnostics: ["docling-partial-conversion"],
          progress: {
            run_id: "pdf-partial-1",
            status: "completed",
            stage: "completed",
            total_batches: 1,
            completed_batches: 1,
            total_passages: 2,
            completed_passages: 2,
            cached_passages: 0,
            conversion_reused: false,
            entities: 4,
            relationships: 3,
            passages: 2,
            elapsed_ms: 7400,
            message: "",
            error: null,
          },
          document: null,
        },
      ],
    });

    renderStudio();
    expect(await screen.findByText("Partial Conversion")).toBeInTheDocument();
    expect(screen.getByText(/Docling reported a partial conversion \(26 errors\)/i)).toBeInTheDocument();
    expect(screen.getByText(/CUDA out of memory/i)).toBeInTheDocument();
  });
});
