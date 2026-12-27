import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ModelsStateResponse, SimpleState } from "../../api/types";
import { modelsApi } from "../../api/client";
import { SettingsPage } from "./SettingsPage";

const BASE_STATE: SimpleState = {
  preset: "architecture",
  ontology: { entities: {}, relations: {} },
  presets: {},
  samples: [],
  cypher_presets: [],
  documents: [],
  graph: { entity_count: 0, relation_count: 0, structural_count: 0, entities: [], relations: [] },
  index: {
    rag_available: true,
    ready: false,
    stale: false,
    needs_rebuild: false,
    reason: "empty",
    generation_id: null,
    indexed_commit: null,
    graph_commit: 0,
  },
  engines: [{ id: "demo", label: "Built-in pattern extractor", needs_consent: false }],
  default_docling_url: "http://127.0.0.1:5001",
};

const MODELS_STATE: ModelsStateResponse = {
  capabilities: {
    openai: true,
    ollama: true,
    gliner: false,
    "gliner-relex": false,
  },
  providers: [
    {
      id: "openai",
      name: "OpenAI",
      kind: "openai",
      base_url: "https://api.openai.com/v1",
      chat_model: "gpt-4.1-mini",
      embedding_model: "text-embedding-3-small",
      supports_chat: true,
      supports_embeddings: true,
      timeout: 90,
      max_retries: 0,
      check_embedding_ctx_length: false,
      use_env_api_key: true,
      has_api_key: true,
      api_key_source: "environment",
    },
  ],
  settings: {
    gliner_checkpoint: "fastino/gliner2.5-small-v1",
    gliner_threshold: 0.3,
    jere: {
      max_context_chars: 4000,
      max_observation_chars: 2000,
      max_tool_steps: 10,
      request_timeout_seconds: 30,
      inline_known_entities: 32,
      enable_graph_tools: true,
      allow_repeated_entity_quotes: true,
      max_attempts: 2,
    },
  },
};

function renderSettings() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <SettingsPage state={BASE_STATE} />
    </QueryClientProvider>,
  );
}

describe("SettingsPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("displays installed capabilities, probes provider catalog, and saves a provider profile", async () => {
    const user = userEvent.setup();
    vi.spyOn(modelsApi, "getState").mockResolvedValue(MODELS_STATE);
    const probeSpy = vi.spyOn(modelsApi, "probeCatalog").mockResolvedValue({
      models: [{ id: "gpt-4.1" }, { id: "gpt-4.1-mini" }],
    });
    const saveSpy = vi.spyOn(modelsApi, "saveProvider").mockResolvedValue({
      ...MODELS_STATE.providers[0],
      id: "local-ollama",
      name: "Local Ollama",
      kind: "ollama",
      base_url: "http://127.0.0.1:11434",
      chat_model: "gpt-4.1",
      has_api_key: false,
      api_key_source: null,
    });

    renderSettings();

    expect(await screen.findByText("OpenAI")).toBeInTheDocument();
    expect(screen.getByText("OpenAI SDK")).toBeInTheDocument();
    expect(screen.getByText("GLiNER2.5 (CPU)")).toBeInTheDocument();

    // Probe live catalog -> select discovered model -> save
    await user.click(screen.getByRole("button", { name: /Probe Live Catalog/i }));
    await waitFor(() => expect(probeSpy).toHaveBeenCalledTimes(1));
    await user.click(await screen.findByRole("button", { name: "gpt-4.1" }));

    await user.click(screen.getByRole("button", { name: /Save Provider/i }));
    await waitFor(() =>
      expect(saveSpy).toHaveBeenCalledWith(
        expect.objectContaining({ chat_model: "gpt-4.1" }),
      ),
    );
    expect(await screen.findByText(/Saved provider "Local Ollama"/i)).toBeInTheDocument();
  });
});
