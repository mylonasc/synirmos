import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SimpleGraphPayload, SimpleState } from "../../api/types";
import { simpleApi } from "../../api/client";
import { GraphExplorer } from "./GraphExplorer";
import { buildAnnotatedPassageSegments } from "./SourcePassageView";
import { buildUtf8HighlightedSegments } from "./SourceSpanReader";
import type { GraphCanvasProps } from "./types";

const BASE_STATE: SimpleState = {
  preset: "architecture",
  ontology: {
    entities: { Component: {}, Service: { parents: ["Component"] } },
    relations: { REQUIRES: { domain: "Component", range: "Component" } },
  },
  presets: {},
  samples: [],
  cypher_presets: [],
  documents: [
    {
      key: "guide",
      revision_id: "revision:rev1",
      document_id: "doc:1",
      source_kind: "text",
      chunks: 1,
      sections: 0,
      metadata: { project: "Apollo" },
      engine: "demo",
      context: "none",
      preview: "Café — Gateway depends on Keycloak.",
      ingested_at: "2026-12-26T12:00:00Z",
      replaced_by: null,
    },
  ],
  graph: {
    entity_count: 3,
    relation_count: 2,
    structural_count: 2,
    entities: [],
    relations: [],
  },
  index: {
    rag_available: true,
    ready: true,
    stale: false,
    needs_rebuild: false,
    reason: "ready",
    generation_id: "gen-1",
    indexed_commit: 3,
    graph_commit: 3,
  },
  engines: [{ id: "demo", label: "Built-in pattern extractor", needs_consent: false }],
  default_docling_url: "http://127.0.0.1:5001",
};

const SOURCE_TEXT = "Café — Gateway depends on Keycloak.";
// UTF-8 byte offsets for "Gateway" inside "Café — Gateway depends on Keycloak.":
// "Café — " -> C(1) a(1) f(1) é(2) space(1) —(3) space(1) = 10 bytes; "Gateway" = bytes 10..17
const PAGE_1: SimpleGraphPayload = {
  status: "proposed",
  classes: [
    { id: "Service", name: "Service", definition: "" },
    { id: "Component", name: "Component", definition: "" },
  ],
  predicates: [{ id: "REQUIRES", name: "REQUIRES", definition: "" }],
  entities: [
    {
      entity_id: "ent:gateway",
      labels: ["Service"],
      properties: { name: "Gateway", class_id: "onto:service", approval: "proposed" },
      evidence_ids: ["ev:1"],
      degree: 2,
      is_seed: false,
    },
    {
      entity_id: "ent:keycloak",
      labels: ["Component"],
      properties: { name: "Keycloak", class_id: "onto:component", approval: "proposed" },
      evidence_ids: [],
      degree: 1,
      is_seed: false,
    },
  ],
  supports: [
    {
      relationship_id: "rel:1",
      source_id: "ent:gateway",
      target_id: "ent:keycloak",
      predicate_id: "REQUIRES",
      properties: { predicate: "REQUIRES", polarity: "positive", approval: "proposed" },
      evidence_ids: ["ev:1"],
    },
  ],
  evidence: [
    {
      evidence_id: "ev:1",
      span: { revision_id: "revision:rev1", start: 10, end: 17 },
      properties: { quote: "Gateway" },
    },
  ],
  structure: { nodes: [], edges: [], mentions: [], mention_evidence: {} },
  identity_decisions: [],
  sources: [{ id: "revision:rev1", title: "guide", key: "guide", source_kind: "text" }],
  page: {
    total_matched_nodes: 3,
    total_matched_edges: 2,
    returned_nodes: 2,
    returned_edges: 1,
    truncated: true,
    truncation_reasons: ["node-page-limit"],
    next_cursor: "cursor-page-2",
    commit_horizon: 3,
    elapsed_ms: 4.2,
    scope: {},
  },
};

const PAGE_2: SimpleGraphPayload = {
  ...PAGE_1,
  entities: [
    {
      entity_id: "ent:vault",
      labels: ["Component"],
      properties: { name: "Vault", class_id: "onto:component", approval: "proposed" },
      evidence_ids: [],
      degree: 1,
      is_seed: false,
    },
  ],
  supports: [
    {
      relationship_id: "rel:2",
      source_id: "ent:gateway",
      target_id: "ent:vault",
      predicate_id: "REQUIRES",
      properties: { predicate: "REQUIRES", polarity: "positive", approval: "proposed" },
      evidence_ids: [],
    },
  ],
  page: {
    ...PAGE_1.page,
    returned_nodes: 1,
    returned_edges: 1,
    truncated: false,
    truncation_reasons: [],
    next_cursor: null,
  },
};

function renderExplorer(renderer?: React.ComponentType<GraphCanvasProps>) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <GraphExplorer state={BASE_STATE} renderer={renderer} />
    </QueryClientProvider>,
  );
}

describe("GraphExplorer", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders scoped subgraph, supports Load Next Page cursor pagination, and highlights UTF-8 spans", async () => {
    const user = userEvent.setup();
    const graphSpy = vi.spyOn(simpleApi, "getGraph").mockImplementation(async (params) => {
      if (params?.cursor === "cursor-page-2") return PAGE_2;
      return PAGE_1;
    });
    vi.spyOn(simpleApi, "getSource").mockResolvedValue({
      id: "revision:rev1",
      title: "guide",
      key: "guide",
      text: SOURCE_TEXT,
      source_kind: "text",
      metadata: { project: "Apollo" },
    });

    renderExplorer();

    expect(await screen.findByText(/node-page-limit/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Service \(1\)/i })).toBeInTheDocument();

    // Load next cursor page -> merges Vault into current view
    await user.click(screen.getByRole("button", { name: /Load Next Page/i }));
    await waitFor(() =>
      expect(graphSpy).toHaveBeenCalledWith(expect.objectContaining({ cursor: "cursor-page-2" })),
    );
    expect(await screen.findByRole("button", { name: /Component \(2\)/i })).toBeInTheDocument();

    // Click Gateway in Top Nodes -> opens Evidence Inspector & synchronized UTF-8 Source Reader
    const gatewayBtn = screen.getAllByRole("button", { name: /Gateway/i })[0];
    await user.click(gatewayBtn);

    expect(await screen.findByText(/Evidence Provenance \(1\)/i)).toBeInTheDocument();
    const mark = await screen.findByText("Gateway", { selector: "mark" });
    expect(mark).toBeInTheDocument();

    // Click Focus Ego -> re-queries /api/simple/graph with seed_entity_id
    await user.click(screen.getByRole("button", { name: /Focus Ego/i }));
    await waitFor(() =>
      expect(graphSpy).toHaveBeenCalledWith(
        expect.objectContaining({ seed_entity_id: "ent:gateway", hops: 1 }),
        expect.anything(),
      ),
    );
  });

  it("supports swapping in a custom pluggable GraphCanvas renderer component", async () => {
    vi.spyOn(simpleApi, "getGraph").mockResolvedValue(PAGE_1);

    function CustomRenderer({ nodes, edges, onSelectNode }: GraphCanvasProps) {
      return (
        <div data-testid="custom-renderer">
          <span>
            custom:{nodes.length}n/{edges.length}e
          </span>
          {nodes.map((n) => (
            <button key={n.id} type="button" onClick={() => onSelectNode(n.id)}>
              custom-{n.label}
            </button>
          ))}
        </div>
      );
    }

    renderExplorer(CustomRenderer);
    expect(await screen.findByTestId("custom-renderer")).toBeInTheDocument();
    expect(screen.getByText("custom:2n/1e")).toBeInTheDocument();
  });

  it("aligns UTF-8 byte spans accurately across multi-byte characters", () => {
    const segments = buildUtf8HighlightedSegments(
      SOURCE_TEXT,
      [
        {
          evidence_id: "ev:1",
          span: { revision_id: "revision:rev1", start: 10, end: 17 },
          properties: {},
        },
      ],
      "ev:1",
    );
    const highlighted = segments.find((s) => s.evidenceId === "ev:1");
    expect(highlighted?.text).toBe("Gateway");
    expect(highlighted?.isActive).toBe(true);
  });

  it("renders annotated Docling PDF source passages with inline entities and relations marked", async () => {
    const user = userEvent.setup();
    const doclingPage: SimpleGraphPayload = {
      ...PAGE_1,
      entities: [
        {
          entity_id: "ent:titans",
          labels: ["Method"],
          properties: { name: "Titans", class_id: "onto:method", approval: "proposed" },
          evidence_ids: ["ev:pdf1"],
          degree: 1,
          is_seed: false,
        },
        {
          entity_id: "ent:babilong",
          labels: ["Dataset"],
          properties: { name: "BABILong", class_id: "onto:dataset", approval: "proposed" },
          evidence_ids: ["ev:pdf1"],
          degree: 1,
          is_seed: false,
        },
      ],
      supports: [
        {
          relationship_id: "rel:eval",
          source_id: "ent:titans",
          target_id: "ent:babilong",
          predicate_id: "EVALUATED_ON",
          properties: { predicate: "EVALUATED_ON", polarity: "positive", approval: "proposed" },
          evidence_ids: ["ev:pdf1"],
        },
      ],
      evidence: [
        {
          evidence_id: "ev:pdf1",
          span: null,
          locator: "#/texts/14@page:2:bbox:72.0,593.2,183.0,583.3",
          source_instance: "simple:pdf",
          properties: { locator: "#/texts/14@page:2:bbox:72.0,593.2,183.0,583.3" },
        },
      ],
      structure: {
        nodes: [
          {
            id: "sec:1",
            kind: "Section",
            heading: "5.4 BABILong Benchmark",
            title: "5.4 BABILong Benchmark",
            pages: [14],
            source_key: "document:abc:#/texts/14",
            document_title: "titans.pdf",
            text: "We evaluate Titans on the BABILong benchmark for long-context reasoning.",
          },
        ],
        edges: [],
        mentions: [
          ["sec:1", "ent:titans"],
          ["sec:1", "ent:babilong"],
        ],
        mention_evidence: {},
      },
      page: { ...PAGE_1.page, truncated: false, next_cursor: null },
    };

    vi.spyOn(simpleApi, "getGraph").mockResolvedValue(doclingPage);
    renderExplorer();

    // Source View renders immediately with annotated entity marks & relation pill
    expect(await screen.findByText(/Extracted Entities \(2\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Extracted Relations \(1\)/i)).toBeInTheDocument();
    expect(screen.getAllByText("EVALUATED_ON").length).toBeGreaterThanOrEqual(2);

    // Inline <mark> tags highlight both entities in the passage text
    const segs = buildAnnotatedPassageSegments(
      "We evaluate Titans on the BABILong benchmark.",
      doclingPage.entities,
      { selectedNodeId: "ent:titans", selectedEdge: doclingPage.supports[0] },
    );
    expect(segs.some((s) => s.entity?.entity_id === "ent:titans" && s.isActive)).toBe(true);
    expect(segs.some((s) => s.entity?.entity_id === "ent:babilong" && s.isRelationEndpoint)).toBe(
      true,
    );

    // Clicking the relation selects it in the inspector without crashing on span: null
    await user.click(screen.getByRole("button", { name: /Titans.*EVALUATED_ON.*BABILong/i }));
    expect(await screen.findByText(/Edge Evidence \(1\)/i)).toBeInTheDocument();
    expect(screen.getByText(/page 2 · #\/texts\/14/i)).toBeInTheDocument();

    // Native non-passive wheel listener locks outer page scroll while zooming
    const svg = screen.getByRole("img", { name: /Interactive knowledge graph canvas/i });
    const wheelEvt = new WheelEvent("wheel", { deltaY: -100, cancelable: true, bubbles: true });
    fireEvent(svg, wheelEvt);
    expect(wheelEvt.defaultPrevented).toBe(true);

    // Clicking Titans selects it and highlights its immediate 1-hop neighbor (BABILong)
    const titansNode = svg.querySelector('[data-node-id="ent:titans"]');
    expect(titansNode).not.toBeNull();
    fireEvent.click(titansNode!);
    await waitFor(() =>
      expect(svg.querySelector('[data-node-id="ent:titans"]')?.getAttribute("data-selected")).toBe(
        "true",
      ),
    );
    expect(
      svg.querySelector('[data-node-id="ent:babilong"]')?.getAttribute("data-neighbor"),
    ).toBe("true");
  });

  it("loads citations and grounding passages directly from GestaltDB when clicking a node missing local structure", async () => {
    const user = userEvent.setup();
    const ungroundedPage: SimpleGraphPayload = {
      ...PAGE_1,
      entities: [
        {
          entity_id: "ent:remote",
          labels: ["Method"],
          properties: { name: "Neural Memory", class_id: "onto:method", approval: "proposed" },
          evidence_ids: [],
          degree: 1,
          is_seed: false,
        },
      ],
      supports: [],
      evidence: [],
      structure: { nodes: [], edges: [], mentions: [], mention_evidence: {} },
      page: { ...PAGE_1.page, truncated: false, next_cursor: null },
    };
    vi.spyOn(simpleApi, "getGraph").mockResolvedValue(ungroundedPage);
    const citeSpy = vi.spyOn(simpleApi, "getEntityCitations").mockResolvedValue({
      entity_id: "ent:remote",
      name: "Neural Memory",
      labels: ["Method"],
      citations: [
        {
          evidence_id: "ev:db-1",
          span: null,
          locator: "#/texts/99@page:9:bbox:1,2,3,4",
          source_instance: "simple:pdf",
          properties: { locator: "#/texts/99@page:9:bbox:1,2,3,4" },
        },
      ],
      passages: [
        {
          id: "sec:99",
          kind: "Section",
          title: "3.1 Neural Long-Term Memory",
          document_title: "titans.pdf",
          pages: [9],
          source_key: "document:abc:#/texts/99",
          revision_id: null,
          span_start: null,
          span_end: null,
          text: "Our Neural Memory module learns to memorize surprising tokens at test time.",
          entities: ungroundedPage.entities,
        },
      ],
    });

    renderExplorer();

    // Click node in Top Nodes (or SVG) -> triggers direct GestaltDB citation fetch
    const btn = await screen.findByRole("button", { name: /Neural Memory/i });
    await user.click(btn);

    await waitFor(() => expect(citeSpy).toHaveBeenCalledWith("ent:remote", expect.anything()));
    expect(await screen.findByText(/1 citing Neural Memory/i)).toBeInTheDocument();
    expect(await screen.findByText(/page 9 · #\/texts\/99/i)).toBeInTheDocument();
    expect(screen.getByText(/learns to memorize surprising tokens/i)).toBeInTheDocument();
  });
});
