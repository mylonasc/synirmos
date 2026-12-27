import { useState } from "react";
import { Search, Terminal } from "lucide-react";
import type { SimpleState } from "../../api/types";
import { cn } from "../../lib/utils";
import { CypherConsole } from "./CypherConsole";
import { RetrieveWorkbench, type GraphJumpTarget } from "./RetrieveWorkbench";

interface RetrieveAndCypherPageProps {
  state: SimpleState;
  onJumpToGraph?: (target: GraphJumpTarget) => void;
}

export function RetrieveAndCypherPage({
  state,
  onJumpToGraph,
}: RetrieveAndCypherPageProps) {
  const [subTab, setSubTab] = useState<"retrieve" | "cypher">("retrieve");

  return (
    <div className="mx-auto flex max-w-[1440px] flex-col gap-4 pb-12">
      {/* Header + Sub-tab Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <span className="rounded-md bg-indigo-500/15 px-2 py-0.5 text-xs font-semibold text-indigo-300 ring-1 ring-inset ring-indigo-500/30">
              Step 4
            </span>
            <h1 className="text-xl font-semibold tracking-tight text-white">
              Retrieve &amp; Cypher Workbench
            </h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Run grounded <code className="text-indigo-300">kb.retrieve()</code> with ontology
            reasoning &amp; token-budget diagnostics, manage LanceDB index sync/pruning, or inspect
            directly with read-only Cypher.
          </p>
        </div>

        <div
          role="tablist"
          aria-label="Retrieve and Cypher mode"
          className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5 text-xs"
        >
          <button
            type="button"
            role="tab"
            aria-selected={subTab === "retrieve"}
            onClick={() => setSubTab("retrieve")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition",
              subTab === "retrieve"
                ? "bg-indigo-600/25 text-indigo-200"
                : "text-slate-400 hover:text-slate-200",
            )}
          >
            <Search className="h-3.5 w-3.5" />
            Grounded Retrieval
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={subTab === "cypher"}
            onClick={() => setSubTab("cypher")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition",
              subTab === "cypher"
                ? "bg-cyan-600/25 text-cyan-200"
                : "text-slate-400 hover:text-slate-200",
            )}
          >
            <Terminal className="h-3.5 w-3.5" />
            Cypher Console
          </button>
        </div>
      </div>

      {subTab === "retrieve" ? (
        <RetrieveWorkbench state={state} onJumpToGraph={onJumpToGraph} />
      ) : (
        <CypherConsole state={state} />
      )}
    </div>
  );
}
