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
});
