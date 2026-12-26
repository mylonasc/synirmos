import { useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useSimpleState } from "./api/queries";
import { AppShell, type NavSection } from "./components/layout/AppShell";
import { OntologyDesigner } from "./features/ontology/OntologyDesigner";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

const UPCOMING: Record<
  Exclude<NavSection, "ontology">,
  { slice: string; title: string; summary: string; capabilities: string[] }
> = {
  ingest: {
    slice: "UI-2",
    title: "Document & Multi-Page PDF Ingestion Studio",
    summary:
      "Stream multi-page PDFs (up to 50 MiB) via Docling with live batch/passage progress, durable checkpoint resume, plus Markdown/text notes and quick samples.",
    capabilities: [
      "Drag-and-drop multipart PDF streaming with Docling health check",
      "Resumable async runs with live progress bar and one-click cancel/resume",
      "Sample note loaders (Apollo, Hermes, Aurora 4-chapter report) & inline revision replace",
    ],
  },
  graph: {
    slice: "UI-3",
    title: "Interactive Graph Explorer & UTF-8 Evidence Reader",
    summary:
      "Renderer-agnostic graph canvas port powered by cursor-paginated kb.subgraph() reads, paired with a resizable UTF-8 source-span evidence inspector.",
    capabilities: [
      "Pluggable GraphCanvas adapter interface so custom or third-party React/JS graph renderers drop in cleanly",
      "Scoped filtering by document, project metadata, entity type, hops, and fanout",
      "Cursor pagination (Load Next Page), truncation badges, double-click Ego Expand, and synchronized UTF-8 span highlighting",
    ],
  },
  retrieve: {
    slice: "UI-4",
    title: "Grounded Retrieval Workbench & Cypher Console",
    summary:
      "Hybrid/Graph/Lexical/Vector retrieval with bounded subclass/inverse reasoning, balanced token-budget diagnostics, and tabular Cypher exploration.",
    capabilities: [
      "Interactive token-budget slider and asserted vs. inferred reasoning badges",
      "Citation cards linking directly into Graph Explorer and Source Reader",
      "Cypher preset queries rendered in a sortable TanStack Table with CSV/JSON export",
    ],
  },
  settings: {
    slice: "UI-5",
    title: "Model Providers & Diagnostics",
    summary:
      "Configure OpenAI-compatible and Ollama chat/embedding providers, inspect local GLiNER capabilities, and monitor structured backend logs.",
    capabilities: [
      "Add, test, and probe model catalogs for OpenAI-compatible and Ollama endpoints",
      "Inspect local CPU extractor availability (GLiNER2.5, GLiNER-Relex)",
      "Full live backend stage-log filtering and level control",
    ],
  },
};

export function WorkbenchApp() {
  const [section, setSection] = useState<NavSection>("ontology");
  const { data: state, isLoading, error } = useSimpleState();

  return (
    <AppShell
      activeSection={section}
      onSelectSection={setSection}
      state={state}
      isLoading={isLoading}
      error={error instanceof Error ? error : null}
    >
      {state && section === "ontology" && <OntologyDesigner state={state} />}

      {state && section !== "ontology" && (
        <div className="mx-auto max-w-3xl rounded-2xl border border-slate-800 bg-slate-900/60 p-8">
          <span className="rounded-md bg-indigo-500/15 px-2.5 py-1 text-xs font-semibold text-indigo-300 ring-1 ring-inset ring-indigo-500/30">
            Scheduled for {UPCOMING[section].slice}
          </span>
          <h1 className="mt-3 text-xl font-semibold text-white">{UPCOMING[section].title}</h1>
          <p className="mt-2 text-sm text-slate-400">{UPCOMING[section].summary}</p>
          <ul className="mt-5 space-y-2 text-sm text-slate-300">
            {UPCOMING[section].capabilities.map((cap) => (
              <li key={cap} className="flex items-start gap-2.5">
                <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-indigo-400" />
                <span>{cap}</span>
              </li>
            ))}
          </ul>
          <div className="mt-6 flex items-center gap-3 border-t border-slate-800 pt-4 text-xs text-slate-400">
            <span>Need this right now?</span>
            <a
              href="/"
              className="font-medium text-indigo-300 underline decoration-indigo-500/40 underline-offset-4 hover:text-indigo-200"
            >
              Open existing Studio UI →
            </a>
          </div>
        </div>
      )}
    </AppShell>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <WorkbenchApp />
    </QueryClientProvider>
  );
}
