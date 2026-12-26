import { useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useSimpleState } from "./api/queries";
import { AppShell, type NavSection } from "./components/layout/AppShell";
import { GraphExplorer } from "./features/graph/GraphExplorer";
import { IngestionStudio } from "./features/ingest/IngestionStudio";
import { OntologyDesigner } from "./features/ontology/OntologyDesigner";
import { RetrieveAndCypherPage } from "./features/retrieve/RetrieveAndCypherPage";
import type { GraphJumpTarget } from "./features/retrieve/RetrieveWorkbench";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

const UPCOMING: Record<
  Exclude<NavSection, "ontology" | "ingest" | "graph" | "retrieve">,
  { slice: string; title: string; summary: string; capabilities: string[] }
> = {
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
  const [graphSeed, setGraphSeed] = useState<GraphJumpTarget | null>(null);
  const { data: state, isLoading, error } = useSimpleState();

  function handleJumpToGraph(target: GraphJumpTarget) {
    setGraphSeed(target);
    setSection("graph");
  }

  return (
    <AppShell
      activeSection={section}
      onSelectSection={setSection}
      state={state}
      isLoading={isLoading}
      error={error instanceof Error ? error : null}
    >
      {state && section === "ontology" && <OntologyDesigner state={state} />}
      {state && section === "ingest" && <IngestionStudio state={state} />}
      {state && section === "graph" && (
        <GraphExplorer
          state={state}
          initialSeed={graphSeed}
          onInitialSeedApplied={() => setGraphSeed(null)}
        />
      )}
      {state && section === "retrieve" && (
        <RetrieveAndCypherPage state={state} onJumpToGraph={handleJumpToGraph} />
      )}

      {state &&
        section !== "ontology" &&
        section !== "ingest" &&
        section !== "graph" &&
        section !== "retrieve" && (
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
