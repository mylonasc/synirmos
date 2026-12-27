import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SimpleRetrieveResponse, SimpleState } from "../../api/types";
import { simpleApi } from "../../api/client";
import { buildCsvContent } from "./CypherConsole";
import { RetrieveAndCypherPage } from "./RetrieveAndCypherPage";

const BASE_STATE: SimpleState = {
  preset: "architecture",
  ontology: {
    entities: { Component: {}, Service: { parents: ["Component"] } },
    relations: {
      REQUIRES: { domain: "Component", range: "Component", inverse_of: "SUPPORTS" },
      SUPPORTS: { domain: "Component", range: "Component" },
    },
  },
  presets: {},
  samples: [],
  cypher_presets: [
    {
      label: "All Entities",
      query: "MATCH (n) RETURN n.name AS name, labels(n) AS labels LIMIT 25",
    },
  ],
  documents: [],
  graph: {
    entity_count: 2,
    relation_count: 1,
    structural_count: 1,
    entities: [],
    relations: [],
  },
  index: {
    rag_available: true,
    ready: true,
    stale: false,
    needs_rebuild: false,
    reason: "ready",
    generation_id: "gen-abc1234567890",
    indexed_commit: 4,
    graph_commit: 4,
  },
  engines: [{ id: "demo", label: "Built-in pattern extractor", needs_consent: false }],
  default_docling_url: "http://127.0.0.1:5001",
};

const SAMPLE_RETRIEVE: SimpleRetrieveResponse = {
  markdown: "# Context (hybrid, status: complete)\n- Gateway -[REQUIRES]-> Keycloak [1]",
  context: {
    query: "What supports Gateway?",
    mode: "hybrid",
    status: "complete",
    passages: [
      {
        id: "chunk:1",
        text: "Gateway depends on Keycloak for OIDC token validation.",
        owner_id: "sec:1",
        score: 0.912,
        why: "hybrid-match",
        status: "proposed",
        locator: "#/texts/1@page:1",
        citation_ids: ["ev:1"],
        metadata: { project: "Apollo" },
      },
    ],
    entities: [
      {
        id: "ent:gateway",
        labels: ["Service"],
        name: "Gateway",
        score: 0.94,
        why: "seed",
        status: "proposed",
        citation_ids: ["ev:1"],
        properties: {},
      },
      {
        id: "ent:keycloak",
        labels: ["Component"],
        name: "Keycloak",
        score: 0.87,
        why: "neighbor",
        status: "proposed",
        citation_ids: ["ev:1"],
        properties: {},
      },
    ],
    relations: [
      {
        id: "rel:1",
        source_id: "ent:gateway",
        predicate: "REQUIRES",
        target_id: "ent:keycloak",
        score: 0.9,
        hop: 1,
        why: "asserted",
        status: "proposed",
        citation_ids: ["ev:1"],
        properties: {},
      },
    ],
    inferences: [
      {
        derivation: "inverse",
        source_id: "ent:keycloak",
        predicate: "SUPPORTS",
        target_id: "ent:gateway",
        base_relationship_ids: ["rel:1"],
        citation_ids: ["ev:1"],
        why: "Inverse of REQUIRES",
      },
    ],
    citations: [
      {
        evidence_id: "ev:1",
        version_id: "v:1",
        quote: "Gateway depends on Keycloak",
        locator: "#/texts/1@page:1",
        span: null,
        source_instance: "simple:pdf",
        text_origin: "docling",
      },
    ],
    diagnostics: {
      mode: "hybrid",
      valid_time: "2026-12-26T12:00:00Z",
      info_horizon: "2026-12-26T12:00:00Z",
      token_budget: 1200,
      estimated_tokens: 320,
      truncated: false,
      metadata_scans: 1,
      hydrated_records: 3,
      embed_calls: 1,
      gaps: [],
      uncited_record_ids: [],
      generation_id: "gen-abc1234567890",
    },
  },
};

function renderWorkbench(onJumpToGraph?: (target: unknown) => void) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <RetrieveAndCypherPage state={BASE_STATE} onJumpToGraph={onJumpToGraph} />
    </QueryClientProvider>,
  );
}

describe("RetrieveAndCypherPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("runs grounded retrieval with reasoning badges, token budget diagnostics, index controls, and Graph jump-link", async () => {
    const user = userEvent.setup();
    const onJump = vi.fn();
    const retrieveSpy = vi.spyOn(simpleApi, "retrieve").mockResolvedValue(SAMPLE_RETRIEVE);
    const pruneSpy = vi.spyOn(simpleApi, "pruneIndexes").mockResolvedValue({
      pruned_generations: ["gen-old-1"],
      reclaimed_bytes: 2048,
      orphaned_temp_dirs: 0,
      skipped_active: [],
      index: BASE_STATE.index,
    });

    renderWorkbench(onJump);

    // Prune Retired control
    await user.click(screen.getByRole("button", { name: /Prune Retired/i }));
    await waitFor(() => expect(pruneSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/1 retired generation\(s\) removed/i)).toBeInTheDocument();

    // Run a grounded query
    await user.type(screen.getByLabelText(/Retrieval query/i), "What supports Gateway?");
    await user.click(screen.getByRole("button", { name: /Retrieve Context/i }));

    await waitFor(() =>
      expect(retrieveSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          query: "What supports Gateway?",
          mode: "hybrid",
          reasoning: true,
        }),
      ),
    );

    // Token diagnostics + Explicit vs. Inferred reasoning badges
    expect(await screen.findByText(/Inferred · inverse/i)).toBeInTheDocument();
    expect(screen.getByText("Explicit")).toBeInTheDocument();
    expect(screen.getByText(/320/)).toBeInTheDocument();

    // Jump-link to Graph Explorer
    await user.click(screen.getAllByRole("button", { name: /Open in Graph/i })[0]);
    expect(onJump).toHaveBeenCalledWith({ entityId: "ent:gateway", label: "Gateway" });

    // Switch to Citations and Agent Markdown tabs
    await user.click(screen.getByRole("button", { name: /Citations \(1\)/i }));
    expect(await screen.findByText(/page 1 · #\/texts\/1/i)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Agent Markdown/i }));
    expect(await screen.findByText(/# Context \(hybrid/i)).toBeInTheDocument();
  });

  it("executes Cypher presets, sorts/filters results, and builds valid CSV", async () => {
    const user = userEvent.setup();
    const cypherSpy = vi.spyOn(simpleApi, "runCypher").mockResolvedValue({
      columns: ["name", "labels"],
      rows: [
        { name: "Keycloak", labels: ["Component"] },
        { name: "Gateway", labels: ["Service"] },
      ],
      count: 2,
    });

    renderWorkbench();

    await user.click(screen.getByRole("tab", { name: /Cypher Console/i }));
    await user.click(screen.getByRole("button", { name: "All Entities" }));

    await waitFor(() => expect(cypherSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("Keycloak")).toBeInTheDocument();
    expect(screen.getByText("Gateway")).toBeInTheDocument();

    // Filter rows client-side
    await user.type(screen.getByLabelText(/Filter Cypher result rows/i), "Gate");
    expect(screen.getByText("Gateway")).toBeInTheDocument();
    expect(screen.queryByText("Keycloak")).not.toBeInTheDocument();

    // CSV serializer escapes quotes & commas properly
    const csv = buildCsvContent(
      ["name", "note"],
      [{ name: "Gateway", note: 'Auth, "OIDC"' }],
    );
    expect(csv).toBe('name,note\nGateway,"Auth, ""OIDC"""');
  });

  it("supports unified TBox + ABox retrieval and OBO CURIE filters for large ontologies", async () => {
    const user = userEvent.setup();
    const LARGE_STATE: SimpleState = {
      ...BASE_STATE,
      preset: "plant_ontology",
      ontology: { entities: {}, relations: {} },
      ontology_summary: {
        mode: "large",
        source_kind: "file",
        source_name: "po.obo",
        format: "obo",
        class_count: 1659,
        property_count: 13,
        tbox_relation_count: 1006,
        top_roots: [],
        full_po_available: true,
        slice_po_available: true,
      },
      ontology_index: {
        rag_available: true,
        ready: true,
        generation_id: "gen-tbox-1",
        total_terms: 1672,
        class_count: 1659,
        property_count: 13,
        vector_search: "exact",
        embedding_label: "Offline Hash (32D)",
        embedding_provider_id: "hash",
        embedding_dimension: 32,
      },
    };
    const retrieveSpy = vi.spyOn(simpleApi, "retrieve").mockResolvedValue({
      ...SAMPLE_RETRIEVE,
      query_embedding_calls: 1,
      tbox_receipt_fingerprint: "sha256:tboxreceipt1234",
      ontology_hits: [
        {
          term_id: "onto:po_0000229",
          term_kind: "ontology_class",
          name: "flower meristem",
          external_id: "PO:0000229",
          definition: "A portion of meristem tissue that gives rise to a flower.",
          score: 0.95,
          lexical_rank: 1,
          vector_rank: 1,
          parents: [],
          namespace: "plant_anatomy",
          subsets: [],
          status: "active",
          synonyms: [],
          relations: [],
        },
      ],
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <RetrieveAndCypherPage state={LARGE_STATE} />
      </QueryClientProvider>,
    );

    // Add an OBO CURIE filter
    await user.type(screen.getByLabelText(/Entity class or CURIE filter/i), "PO:0009013");
    await user.click(screen.getByRole("button", { name: /Add class filter/i }));

    await user.type(screen.getByLabelText(/Retrieval query/i), "meristem");
    await user.click(screen.getByRole("button", { name: /Retrieve Context/i }));

    await waitFor(() =>
      expect(retrieveSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          query: "meristem",
          entity_types: ["PO:0009013"],
          include_ontology: true,
        }),
      ),
    );
    expect(await screen.findByText(/Matched Ontology Terms \(TBox · 1\)/i)).toBeInTheDocument();
    expect(screen.getByText(/shared query embeds: 1/i)).toBeInTheDocument();
    expect(screen.getByText("flower meristem")).toBeInTheDocument();
  });
});
