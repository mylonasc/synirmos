import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";

const commit = "abcdef0123456789abcdef0123456789abcdef01";
const summary = {
  snapshot_id: "a".repeat(64),
  repository: "/fixture/demo",
  kind: "git",
  github_url: null,
  commit,
  ref: "HEAD",
  built_at: "2026-01-01T00:00:00+00:00",
  embeddings: "offline-hash-32",
  index_ready: true,
  commits_ingested: 2,
  counts: { listed: 3 },
  gaps: {},
  graph: { nodes: 2, edges: 1, labels: [{ label: "File", count: 1 }], predicates: [] },
};
const schema = {
  labels: [{ name: "Class", definition: "A Python class.", domains: [], ranges: [], count: 1 }],
  predicates: [{ name: "DEFINES", definition: "File version defines a symbol.", domains: ["FileVersion"], ranges: ["Class"], count: 1 }],
};
const examples = {
  examples: [{ group: "code", title: "Classes and methods", tooltip: "Shows DEFINES edges.", query: "MATCH (c:Class) RETURN c" }],
  help: { dialect: "GestaltDB Cypher subset.", conventions: [], safety: "Writes are blocked." },
};
const browse = {
  nodes: [{ id: "file1", labels: ["File"], name: "src/pkg/core.py" }],
  edges: [{ id: "edge1", source_id: "file1", target_id: "class1", predicate: "CONTAINS" }],
  page: { next_cursor: null, total_matched_nodes: 1 },
};
const source = { path: "src/pkg/core.py", commit, start_line: 5, end_line: 5, url: null };
const search = {
  mode: "hybrid",
  status: "complete",
  entities: [{ id: "class1", labels: ["Class"], name: "Engine", score: 0.42, why: "hybrid entity hit", citation_ids: [] }],
  passages: [
    { id: "chunk1", text: '"""Runs the pipeline."""', owner_id: "class1", score: 0.4, why: "hybrid passage hit", citation_ids: ["ev1"], metadata: { kind: "docstring", path: "src/pkg/core.py" } },
  ],
  relations: [],
  citations: [{ evidence_id: "ev1", quote: "Runs the pipeline", locator: "span:1", source }],
};
const nodeDetail = { id: "class1", labels: ["Class"], properties: { name: "Engine", path: "src/pkg/core.py", line: 5 }, outgoing: [], incoming: [] };

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}>
      <App />
    </QueryClientProvider>,
  );
}

function stubRoutes(citationEnd = source.end_line) {
  vi.stubGlobal("fetch", async (url: string) => {
    const request = new URL(url, "http://localhost");
    if (request.pathname === "/api/summary") return Response.json(summary);
    if (request.pathname === "/api/schema") return Response.json(schema);
    if (request.pathname === "/api/examples") return Response.json(examples);
    if (request.pathname === "/api/subgraph") return Response.json(browse);
    if (request.pathname === "/api/search") return Response.json({
      ...search,
      citations: search.citations.map((citation) => ({ ...citation, source: { ...source, end_line: citationEnd } })),
    });
    if (request.pathname === "/api/node") return Response.json(nodeDetail);
    if (request.pathname === "/api/source") {
      const start = Number(request.searchParams.get("start"));
      const end = Number(request.searchParams.get("end"));
      if (end - start >= 200) return Response.json({ error: "Request exceeded 200 lines" }, { status: 400 });
      return Response.json({ ...source, start_line: start, end_line: end, text: '    """Runs the pipeline."""\n', truncated: false });
    }
    if (request.pathname === "/api/cypher")
      return Response.json({
        columns: ["name"],
        record_count: 1,
        truncated: false,
        took_ms: 5,
        records: [{ name: "Engine" }],
        graph: { nodes: [{ id: "class1", labels: ["Class"], name: "Engine" }], edges: [] },
      });
    return Response.json({ error: `unexpected ${request.pathname}` }, { status: 500 });
  });
}

test("renders the pinned snapshot census and graph canvas", async () => {
  stubRoutes();
  mount();
  expect(await screen.findByText(/abcdef01/)).toBeTruthy();
  expect(await screen.findByRole("img", { name: "Interactive knowledge graph canvas" })).toBeTruthy();
  expect(await screen.findByText("CONTAINS")).toBeTruthy();
});

test("search finds the Engine class and opens its pinned source lines", async () => {
  stubRoutes();
  mount();
  fireEvent.change(await screen.findByRole("searchbox", { name: "Search the repository" }), {
    target: { value: "runs the pipeline" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
  expect(await screen.findByText("hybrid entity hit")).toBeTruthy();
  const passage = await screen.findByText('"""Runs the pipeline."""');
  fireEvent.click(passage.closest("button")!);
  const reader = await screen.findByLabelText("Pinned source reader");
  expect(within(reader).getByText("src/pkg/core.py")).toBeTruthy();
  expect(await within(reader).findByText(/Runs the pipeline/)).toBeTruthy();
  expect(await within(reader).findByText("5", { selector: ".line-no" })).toBeTruthy();
});

test("Cypher examples run read-only and project into the table", async () => {
  stubRoutes();
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /Cypher query/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Run read-only query" }));
  expect(await screen.findByRole("cell", { name: "Engine" })).toBeTruthy();
  const editor = screen.getByRole("textbox", { name: "Cypher query" });
  expect((editor as HTMLTextAreaElement).value).toContain("MATCH (c:Class)");
});

test("reads a citation longer than the source API page size in exact line ranges", async () => {
  stubRoutes(220);
  mount();
  fireEvent.change(await screen.findByRole("searchbox", { name: "Search the repository" }), {
    target: { value: "runs the pipeline" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
  fireEvent.click((await screen.findByText('"""Runs the pipeline."""')).closest("button")!);
  const reader = within(await screen.findByLabelText("Pinned source reader"));
  expect(await reader.findByText(/Lines 5–204/)).toBeTruthy();
  fireEvent.click(reader.getByRole("button", { name: "Next lines" }));
  expect(await reader.findByText(/Lines 205–220/)).toBeTruthy();
  expect((reader.getByRole("button", { name: "Next lines" }) as HTMLButtonElement).disabled).toBe(true);
});

test("shows a useful error when the snapshot cannot be opened", async () => {
  vi.stubGlobal("fetch", async () => Response.json({ error: "Not a completed snapshot" }, { status: 503 }));
  mount();
  expect(await screen.findByText("Not a completed snapshot")).toBeTruthy();
});
