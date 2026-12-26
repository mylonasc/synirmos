import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";

const commit = "abcdef0123456789";
const repository = "https://github.com/example/tf_gnns";
const source = { path: "docs/api/models.rst", start_line: 9, end_line: 9, commit, url: `${repository}/blob/${commit}/docs/api/models.rst#L9-L9` };
const section = { id: "section", name: "High-level models", labels: ["Section"], status: "proposed", citation_ids: [] };
const file = { id: "file", name: "tf_gnns/models/gcn.py", labels: ["FileVersion"], status: "proposed", citation_ids: [] };
const base = { status: "complete", commit, entities: [section], passages: [], citations: [], relations: [], diagnostics: { gaps: [] } };

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}><App /></QueryClientProvider>);
}

test("searches the walkthrough, follows its graph edge, and opens its pinned citation", async () => {
  const requests: URL[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    const request = new URL(url, "http://localhost");
    requests.push(request);
    if (request.pathname === "/api/snapshot") return Response.json({ repository, commit, counts: {}, gaps: {} });
    if (request.pathname === "/api/search") return Response.json(base);
    if (request.pathname === "/api/related") return Response.json({
      ...base, entities: [section, file], relations: [{ id: "edge", source_id: section.id, target_id: file.id,
        predicate: "DOCUMENTS", properties: { module: "tf_gnns.models.gcn" }, citation_ids: ["proof"] }],
      citations: [{ evidence_id: "proof", source, quote: ".. automodule:: tf_gnns.models.gcn" }],
    });
    return Response.json({ ...source, text: ".. automodule:: tf_gnns.models.gcn\n", truncated: false });
  });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "DOCUMENTS tf_gnns.models.gcn" }));
  expect(screen.getByRole("img", { name: "Interactive knowledge graph canvas" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /docs\/api\/models.rst:9/ }));
  const reader = screen.getByRole("region", { name: "Pinned source reader" });
  expect(await within(reader).findByText(/automodule:: tf_gnns.models.gcn/)).toBeTruthy();
  expect(within(reader).getByRole("link").getAttribute("href")).toBe(source.url);
  expect(requests.find((request) => request.pathname === "/api/related")?.searchParams.get("predicate")).toBe("DOCUMENTS");
  expect(requests.find((request) => request.pathname === "/api/source")?.searchParams.get("start")).toBe("9");
});

test("shows a useful error when the pinned snapshot cannot be opened", async () => {
  vi.stubGlobal("fetch", async () => Response.json({ error: "Not a ready snapshot" }, { status: 503 }));
  mount();
  expect((await screen.findByRole("alert")).textContent).toBe("Not a ready snapshot");
});

test("QA shows the answer and inspectable Cypher rows and subgraph", async () => {
  const edge = { id: "edge", source_id: section.id, target_id: file.id, predicate: "MENTIONS_SYMBOL", citation_ids: ["proof"], properties: {} };
  vi.stubGlobal("fetch", async (url: string, options: RequestInit) => {
    if (url.startsWith("/api/snapshot")) return Response.json({ repository, commit, counts: {}, gaps: {}, qa_enabled: true });
    if (url === "/api/qa") {
      expect(options.method).toBe("POST");
      expect(JSON.parse(String(options.body)).question).toBe("Where is the code?");
      return Response.json({ commit, answer: "It is defined in gcn.py.", tool_calls: [{ id: "query", name: "text_to_cypher",
        arguments: { shape: "docs_to_symbols" }, status: "success", result: { cypher: "MATCH …", rows: [{ file: "gcn.py" }],
        subgraph: { ...base, entities: [section, file], relations: [edge], citations: [{ evidence_id: "proof", source }] } },
      }] });
    }
    return Response.json(base);
  });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Agentic QA" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Repository question" }), { target: { value: "Where is the code?" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  expect(await screen.findByText("It is defined in gcn.py.")).toBeTruthy();
  const trace = screen.getByRole("region", { name: "Tool trace" });
  expect(within(trace).getByRole("cell", { name: "gcn.py" })).toBeTruthy();
  expect(within(trace).getByRole("link", { name: "docs/api/models.rst:9" }).getAttribute("href")).toBe(source.url);
  fireEvent.click(within(trace).getByRole("button", { name: /Subgraph/ }));
  expect(within(trace).getByRole("img", { name: "Interactive knowledge graph canvas" })).toBeTruthy();
});
