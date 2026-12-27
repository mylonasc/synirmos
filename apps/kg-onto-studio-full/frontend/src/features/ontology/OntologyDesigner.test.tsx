import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { SimpleState } from "../../api/types";
import { simpleApi } from "../../api/client";
import { OntologyDesigner } from "./OntologyDesigner";
import { validateOntologyDraft } from "./schemaUtils";

const LARGE_PRESET_ONTOLOGY = {
  entities: {
    DramaEntity: { definition: "Top-level narrative element" },
    DramaEndurant: { parents: ["DramaEntity"] },
    Agent: { parents: ["DramaEndurant"] },
    Investigator: { parents: ["Agent"] },
    Suspect: { parents: ["Agent"] },
    Victim: { parents: ["Agent"] },
    DramaPerdurant: { parents: ["DramaEntity"] },
    Action: { parents: ["DramaPerdurant"] },
    Plan: { parents: ["DramaPerdurant"] },
    Conflict: { parents: ["DramaPerdurant"] },
  },
  relations: {
    PERFORMS: { domain: "Agent", range: "Action" },
    HAS_PLAN: { domain: "Agent", range: "Plan" },
    IN_CONFLICT_WITH: {
      domain: ["Agent", "Conflict"],
      range: ["Agent", "Conflict"],
      symmetric: true,
    },
    PRECEDES: { domain: "Action", range: "Action", transitive: true },
    TARGETS_AGENT: { domain: "Plan", range: "Agent" },
    EXECUTES: { domain: "Action", range: "Plan" },
  },
};

const SAMPLE_STATE: SimpleState = {
  preset: "architecture",
  ontology: {
    entities: {
      Component: {},
      Service: { parents: ["Component"] },
    },
    relations: {
      REQUIRES: { domain: "Component", range: "Component", inverse_of: "SUPPORTS" },
      SUPPORTS: { domain: "Component", range: "Component" },
    },
  },
  presets: {
    architecture: {
      label: "Service architecture",
      description: "Component / Service hierarchy",
      ontology: {
        entities: {
          Component: {},
          Service: { parents: ["Component"] },
        },
        relations: {
          REQUIRES: { domain: "Component", range: "Component", inverse_of: "SUPPORTS" },
          SUPPORTS: { domain: "Component", range: "Component" },
        },
      },
      suggested_queries: [],
    },
    research: {
      label: "Observatory & research",
      description: "People, organizations, methods, datasets",
      ontology: {
        entities: { Person: {}, Organization: {} },
        relations: { WORKS_FOR: { domain: "Person", range: "Organization" } },
      },
      suggested_queries: [],
    },
    drammar: {
      label: "Drammar narrative (10C · 6R sample)",
      description: "Multi-level narrative schema with multi-domain/range relations",
      ontology: LARGE_PRESET_ONTOLOGY,
      suggested_queries: [],
    },
  },
  samples: [],
  cypher_presets: [],
  documents: [],
  graph: {
    entity_count: 0,
    relation_count: 0,
    structural_count: 0,
    entities: [],
    relations: [],
  },
  index: {
    rag_available: true,
    ready: false,
    stale: false,
    needs_rebuild: false,
    reason: "no-workspace",
    generation_id: null,
    indexed_commit: null,
    graph_commit: null,
  },
  engines: [{ id: "demo", label: "Built-in pattern extractor", needs_consent: false }],
  default_docling_url: "http://127.0.0.1:5001",
};

function renderDesigner(state = SAMPLE_STATE) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <OntologyDesigner state={state} />
    </QueryClientProvider>,
  );
}

describe("OntologyDesigner", () => {
  it("renders existing entity classes, relations, and schema diagram", () => {
    renderDesigner();
    expect(screen.getByText("Ontology Designer")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Ontology schema diagram" })).toBeInTheDocument();
    expect(screen.getByText("Entity Classes (2)")).toBeInTheDocument();
    expect(screen.getByText("Relations (2)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Apply Ontology/i })).toBeDisabled();
  });

  it("allows adding a class and relation, then saving via simpleApi.saveOntology", async () => {
    const user = userEvent.setup();
    const spy = vi.spyOn(simpleApi, "saveOntology").mockResolvedValue({
      preset: "custom",
      ontology: {
        entities: {
          Component: {},
          Service: { parents: ["Component"] },
          Database: { parents: ["Component"] },
        },
        relations: {
          REQUIRES: { domain: "Component", range: "Component", inverse_of: "SUPPORTS" },
          SUPPORTS: { domain: "Component", range: "Component" },
          STORES_IN: { domain: "Service", range: "Database" },
        },
      },
      entity_types: ["Component", "Database", "Service"],
      relation_types: ["REQUIRES", "STORES_IN", "SUPPORTS"],
    });

    renderDesigner();

    await user.type(screen.getByLabelText("New class name"), "Database");
    await user.selectOptions(screen.getByLabelText("Parent class"), "Component");
    await user.click(screen.getByRole("button", { name: /Add Class/i }));

    expect(screen.getByText("Entity Classes (3)")).toBeInTheDocument();

    await user.type(screen.getByLabelText("New relation name"), "stores_in");
    await user.selectOptions(screen.getByLabelText("New relation domain"), "Service");
    await user.selectOptions(screen.getByLabelText("New relation range"), "Database");
    await user.click(screen.getByRole("button", { name: /Add Relation/i }));

    expect(screen.getByText("Relations (3)")).toBeInTheDocument();

    const saveBtn = screen.getAllByRole("button", { name: /Apply Ontology/i })[0];
    expect(saveBtn).toBeEnabled();
    await user.click(saveBtn);

    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
    expect(spy).toHaveBeenCalledWith(
      expect.objectContaining({
        entities: expect.objectContaining({
          Database: { parents: ["Component"] },
        }),
        relations: expect.objectContaining({
          STORES_IN: { domain: "Service", range: "Database" },
        }),
      }),
      "custom",
    );
    expect(
      await screen.findByText(/Saved ontology \(3 classes, 3 relations\)/i),
    ).toBeInTheDocument();
    spy.mockRestore();
  });

  it("handles large ontologies (Drammar) with search filtering and multi-domain/range unions", async () => {
    const user = userEvent.setup();
    renderDesigner();

    await user.click(screen.getByRole("button", { name: /Drammar narrative/i }));
    expect(screen.getByText("Entity Classes (10)")).toBeInTheDocument();
    expect(screen.getByText("Relations (6)")).toBeInTheDocument();
    expect(screen.getByText(/Agent \| Conflict → Agent \| Conflict/i)).toBeInTheDocument();

    // Filter classes by search term
    const classFilter = screen.getByLabelText("Filter entity classes");
    await user.type(classFilter, "Investigator");
    expect(screen.getByText("Showing 1")).toBeInTheDocument();

    // Filter relations by search term
    const relFilter = screen.getByLabelText("Filter relations");
    await user.type(relFilter, "PRECEDES");
    expect(screen.getAllByText("Showing 1").length).toBeGreaterThanOrEqual(2);
  });

  it("detects inheritance cycles, unknown multi-range targets, and unknown inverses", () => {
    const issues = validateOntologyDraft({
      entities: {
        A: { parents: ["B"] },
        B: { parents: ["A"] },
      },
      relations: {
        LINKS: { domain: ["A", "MissingDomain"], range: "UnknownClass", inverse_of: "MISSING" },
      },
    });
    expect(issues.some((i) => i.message.includes("cycle"))).toBe(true);
    expect(issues.some((i) => i.message.includes("unknown domain"))).toBe(true);
    expect(issues.some((i) => i.message.includes("unknown range"))).toBe(true);
    expect(issues.some((i) => i.message.includes("unknown inverse"))).toBe(true);
  });

  it("renders LargeOntologyPanel for OBO ontologies with TBox index build, search & slice preview", async () => {
    const user = userEvent.setup();
    const LARGE_OBO_STATE: SimpleState = {
      ...SAMPLE_STATE,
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
        fingerprint: "sha256:po1659abcdef",
        top_roots: [
          {
            id: "onto:po_0025131",
            external_id: "PO:0025131",
            name: "plant anatomical entity",
            descendant_count: 1350,
          },
        ],
        full_po_available: true,
        slice_po_available: true,
      },
      ontology_index: {
        rag_available: true,
        ready: false,
        generation_id: null,
        total_terms: 0,
        class_count: 1659,
        property_count: 13,
        vector_search: null,
        embedding_label: "Offline Hash (32D)",
        embedding_provider_id: "hash",
        embedding_dimension: 32,
      },
      embedding_providers: [
        {
          id: "hash",
          label: "Offline Hash Embeddings (32D)",
          kind: "hash",
          model: "hash-32d",
          needs_consent: false,
          default_dimension: 32,
        },
      ],
    };

    const syncSpy = vi.spyOn(simpleApi, "syncOntologyIndex").mockResolvedValue({
      generation_id: "gen-tbox-1234567890",
      ontology_fingerprint: "sha256:po1659abcdef",
      reused: false,
      total_terms: 1672,
      class_count: 1659,
      property_count: 13,
      vector_search: "exact",
      elapsed_ms: 420,
      embedding_config: {
        mode: "hash",
        provider_id: "hash",
        dimension: 32,
        label: "Offline Hash (32D)",
      },
      ontology_index: {
        ...LARGE_OBO_STATE.ontology_index!,
        ready: true,
        total_terms: 1672,
        generation_id: "gen-tbox-1234567890",
        vector_search: "exact",
      },
    });
    const searchSpy = vi.spyOn(simpleApi, "searchOntology").mockResolvedValue({
      query: "petal",
      mode: "lexical-fallback",
      indexed: false,
      elapsed_ms: 4.2,
      receipt_fingerprint: null,
      hits: [
        {
          term_id: "onto:po_0009032",
          term_kind: "ontology_class",
          name: "petal",
          external_id: "PO:0009032",
          definition: "A phyllome that is part of the corolla.",
          score: 1.0,
          lexical_rank: 1,
          vector_rank: null,
          parents: ["onto:po_0006001"],
          namespace: "plant_anatomy",
          subsets: [],
          status: "active",
          synonyms: ["petalo"],
          relations: [],
        },
      ],
      slice: {
        slice_fingerprint: "sha256:slice123",
        parent_schema_fingerprint: "sha256:po1659abcdef",
        class_count: 8,
        predicate_count: 2,
        classes: [
          {
            class_id: "onto:po_0009032",
            external_id: "PO:0009032",
            name: "petal",
            definition: "A phyllome that is part of the corolla.",
          },
        ],
        predicates: [{ property_id: "onto:develops_from", name: "develops_from" }],
      },
    });
    const termSpy = vi.spyOn(simpleApi, "getOntologyTerm").mockResolvedValue({
      term_id: "onto:po_0009032",
      term_kind: "ontology_class",
      name: "petal",
      external_id: "PO:0009032",
      definition: "A phyllome that is part of the corolla.",
      status: "active",
      namespace: "plant_anatomy",
      subsets: [],
      synonyms: ["petalo"],
      parents: [{ id: "onto:po_0006001", name: "phyllome", external_id: "PO:0006001" }],
      children: [],
      total_children: 0,
      descendant_count: 0,
      relations_out: [],
      domains: [],
      ranges: [],
    });

    renderDesigner(LARGE_OBO_STATE);

    expect(screen.getByText("po.obo")).toBeInTheDocument();
    expect(screen.getByText("1,659")).toBeInTheDocument();

    // Build TBox index
    await user.click(screen.getByRole("button", { name: /Build Ontology Index/i }));
    await waitFor(() => expect(syncSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/Indexed 1,672 ontology terms/i)).toBeInTheDocument();

    // Search ontology + inspect slice preview
    const searchInput = screen.getByLabelText("Search large ontology");
    await user.clear(searchInput);
    await user.type(searchInput, "petal");
    await user.click(screen.getByRole("button", { name: /Search TBox/i }));

    await waitFor(() => expect(searchSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/Extraction OntologySlice \(8 classes/i)).toBeInTheDocument();
    expect(
      (await screen.findAllByText(/A phyllome that is part of the corolla/i)).length,
    ).toBeGreaterThanOrEqual(1);
    expect(await screen.findByText("phyllome")).toBeInTheDocument();

    syncSpy.mockRestore();
    searchSpy.mockRestore();
    termSpy.mockRestore();
  });
});
