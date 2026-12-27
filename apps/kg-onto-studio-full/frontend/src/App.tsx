import { useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useSimpleState } from "./api/queries";
import { AppShell, type NavSection } from "./components/layout/AppShell";
import { GraphExplorer } from "./features/graph/GraphExplorer";
import { IngestionStudio } from "./features/ingest/IngestionStudio";
import { OntologyDesigner } from "./features/ontology/OntologyDesigner";
import { RetrieveAndCypherPage } from "./features/retrieve/RetrieveAndCypherPage";
import type { GraphJumpTarget } from "./features/retrieve/RetrieveWorkbench";
import { SettingsPage } from "./features/settings/SettingsPage";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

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
      {state && section === "settings" && <SettingsPage state={state} />}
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
