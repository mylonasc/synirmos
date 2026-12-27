import { useState, type ReactNode } from "react";
import {
  Database,
  ExternalLink,
  FileText,
  GitFork,
  Layers,
  Network,
  RefreshCw,
  Search,
  Settings,
  Terminal,
  Trash2,
  X,
} from "lucide-react";
import type { LogLevel, SimpleState } from "../../api/types";
import {
  useClearLogs,
  useLogs,
  useResetSimpleKb,
  useSetLogLevel,
  useSyncIndex,
} from "../../api/queries";
import { cn } from "../../lib/utils";

export type NavSection = "ontology" | "ingest" | "graph" | "retrieve" | "settings";

interface AppShellProps {
  activeSection: NavSection;
  onSelectSection: (section: NavSection) => void;
  state: SimpleState | undefined;
  isLoading: boolean;
  error: Error | null;
  children: ReactNode;
}

const LOG_LEVELS: LogLevel[] = ["DEBUG", "INFO", "WARNING", "ERROR"];

export function AppShell({
  activeSection,
  onSelectSection,
  state,
  isLoading,
  error,
  children,
}: AppShellProps) {
  const [logsOpen, setLogsOpen] = useState(false);
  const [logsPaused, setLogsPaused] = useState(false);
  const [logStageFilter, setLogStageFilter] = useState("");
  const [logSearch, setLogSearch] = useState("");
  const [confirmReset, setConfirmReset] = useState(false);

  const syncMutation = useSyncIndex();
  const resetMutation = useResetSimpleKb();
  const logsQuery = useLogs(logsOpen && !logsPaused, undefined, logStageFilter.trim() || undefined);
  const setLevelMutation = useSetLogLevel();
  const clearLogsMutation = useClearLogs();

  const navItems: Array<{
    id: NavSection;
    step: string;
    label: string;
    icon: typeof Layers;
    badge?: string | number;
  }> = [
    {
      id: "ontology",
      step: "1",
      label: "Ontology",
      icon: GitFork,
      badge: state
        ? (state.ontology_summary?.class_count ?? Object.keys(state.ontology.entities ?? {}).length)
        : undefined,
    },
    {
      id: "ingest",
      step: "2",
      label: "Ingest & Sources",
      icon: FileText,
      badge: state ? state.documents.length : undefined,
    },
    {
      id: "graph",
      step: "3",
      label: "Graph Explorer",
      icon: Network,
      badge: state ? state.graph.entity_count : undefined,
    },
    {
      id: "retrieve",
      step: "4",
      label: "Search & Cypher",
      icon: Search,
    },
    {
      id: "settings",
      step: "5",
      label: "Models & Settings",
      icon: Settings,
      badge: state ? state.engines.length : undefined,
    },
  ];

  const indexBadge = (() => {
    if (!state) return null;
    if (!state.index.rag_available) {
      return { label: "LanceDB not installed", tone: "text-slate-400 border-slate-700 bg-slate-900" };
    }
    if (state.index.ready) {
      return {
        label: `Index ready (c${state.index.indexed_commit ?? 0})`,
        tone: "text-emerald-300 border-emerald-500/40 bg-emerald-500/10",
      };
    }
    if (state.index.stale) {
      return {
        label: "Index stale",
        tone: "text-amber-300 border-amber-500/40 bg-amber-500/10",
      };
    }
    return {
      label: "Index unbuilt",
      tone: "text-slate-300 border-slate-700 bg-slate-800/80",
    };
  })();

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-slate-950 text-slate-100">
      {/* Top status bar */}
      <header className="flex h-14 shrink-0 items-center justify-between gap-4 border-b border-slate-800 bg-slate-900/90 px-4 backdrop-blur">
        <div className="flex items-center gap-3">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600/20 text-indigo-300 ring-1 ring-inset ring-indigo-500/40">
            <Layers className="h-4 w-4" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold tracking-tight text-white">
                Synirmos KB Studio
              </span>
              <span className="rounded bg-indigo-500/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-indigo-300">
                KB Studio
              </span>
            </div>
            <p className="text-[11px] text-slate-400">
              Local KnowledgeBase Construction Workbench
            </p>
          </div>
        </div>

        {/* Workspace live pills */}
        <div className="flex flex-wrap items-center gap-2">
          {state && (
            <div className="hidden items-center gap-3 rounded-lg border border-slate-800 bg-slate-950/80 px-3 py-1.5 text-xs text-slate-300 md:flex">
              <span className="inline-flex items-center gap-1">
                <Database className="h-3.5 w-3.5 text-indigo-400" />
                <strong className="text-white">{state.graph.entity_count}</strong> entities
              </span>
              <span className="text-slate-700">·</span>
              <span>
                <strong className="text-white">{state.graph.relation_count}</strong> relations
              </span>
              <span className="text-slate-700">·</span>
              <span>
                <strong className="text-white">{state.documents.length}</strong> docs
              </span>
            </div>
          )}

          {indexBadge && (
            <div className="flex items-center gap-1.5">
              <span
                className={cn(
                  "rounded-lg border px-2.5 py-1 text-xs font-medium",
                  indexBadge.tone,
                )}
              >
                {indexBadge.label}
              </span>
              {state?.index.rag_available && (
                <button
                  type="button"
                  onClick={() => syncMutation.mutate()}
                  disabled={syncMutation.isPending}
                  title="Synchronize incremental LanceDB hybrid index"
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 transition hover:bg-slate-700 disabled:opacity-40"
                >
                  <RefreshCw
                    className={cn("h-3.5 w-3.5", syncMutation.isPending && "animate-spin")}
                  />
                  Sync
                </button>
              )}
            </div>
          )}

          <button
            type="button"
            onClick={() => setLogsOpen((v) => !v)}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition",
              logsOpen
                ? "border-indigo-500/60 bg-indigo-500/15 text-indigo-200"
                : "border-slate-700 bg-slate-800/80 text-slate-300 hover:bg-slate-800",
            )}
          >
            <Terminal className="h-3.5 w-3.5" />
            Logs
          </button>

          {confirmReset ? (
            <div className="flex items-center gap-1.5 rounded-lg border border-rose-500/50 bg-rose-950/60 px-2.5 py-1 text-xs">
              <span className="text-rose-200">Reset local KB?</span>
              <button
                type="button"
                disabled={resetMutation.isPending}
                onClick={async () => {
                  await resetMutation.mutateAsync();
                  setConfirmReset(false);
                }}
                className="rounded bg-rose-600 px-2 py-0.5 font-semibold text-white hover:bg-rose-500"
              >
                Confirm
              </button>
              <button
                type="button"
                onClick={() => setConfirmReset(false)}
                className="rounded px-1.5 py-0.5 text-slate-300 hover:bg-slate-800"
              >
                Cancel
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => setConfirmReset(true)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-xs font-medium text-slate-300 transition hover:border-rose-500/40 hover:text-rose-300"
            >
              <Trash2 className="h-3.5 w-3.5" />
              Reset KB
            </button>
          )}

          <a
            href="/governed"
            className="inline-flex items-center gap-1 rounded-lg border border-slate-800 px-2.5 py-1 text-xs text-slate-400 transition hover:border-slate-700 hover:text-slate-200"
          >
            Governed Studio
            <ExternalLink className="h-3 w-3" />
          </a>
        </div>
      </header>

      {/* Main workspace body */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Left Navigation Rail */}
        <aside className="flex w-60 shrink-0 flex-col justify-between border-r border-slate-800 bg-slate-900/50 p-3">
          <nav aria-label="Workbench sections" className="flex flex-col gap-1">
            {navItems.map((item) => {
              const Icon = item.icon;
              const isActive = activeSection === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onSelectSection(item.id)}
                  className={cn(
                    "flex items-center justify-between rounded-lg px-3 py-2 text-left text-sm transition",
                    isActive
                      ? "bg-indigo-600/20 font-medium text-white ring-1 ring-inset ring-indigo-500/40"
                      : "text-slate-400 hover:bg-slate-800/70 hover:text-slate-200",
                  )}
                >
                  <span className="flex items-center gap-2.5">
                    <span
                      className={cn(
                        "flex h-5 w-5 items-center justify-center rounded-md text-[11px] font-semibold",
                        isActive
                          ? "bg-indigo-500 text-white"
                          : "bg-slate-800 text-slate-400",
                      )}
                    >
                      {item.step}
                    </span>
                    <Icon className="h-4 w-4 shrink-0" />
                    <span className="truncate">{item.label}</span>
                  </span>
                  {item.badge !== undefined && (
                    <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] font-medium text-slate-300">
                      {item.badge}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>

          <div className="rounded-xl border border-slate-800/90 bg-slate-950/60 p-3 text-[11px] text-slate-400">
            <p className="font-medium text-slate-300">Ordinary Local Workflow</p>
            <p className="mt-1 leading-relaxed">
              Backed directly by <code className="text-indigo-300">synirmos.KnowledgeBase</code>.
              Extracted facts stay <code className="text-amber-300">proposed</code> in isolated{" "}
              <code className="text-slate-300">simple_kb/</code>.
            </p>
          </div>
        </aside>

        {/* Main Content Viewport */}
        <main className="flex-1 overflow-y-auto px-6 py-6">
          {isLoading ? (
            <div className="flex h-full items-center justify-center text-sm text-slate-400">
              Loading workspace state...
            </div>
          ) : error ? (
            <div className="mx-auto max-w-lg rounded-xl border border-rose-500/40 bg-rose-500/10 p-5 text-sm text-rose-200">
              <p className="font-semibold text-rose-300">Unable to reach Studio backend</p>
              <p className="mt-1 text-xs text-rose-200/80">{error.message}</p>
            </div>
          ) : (
            children
          )}
        </main>
      </div>

      {/* Collapsible Backend Logs Drawer */}
      {logsOpen && (
        <section
          aria-label="Backend logs"
          className="flex h-56 shrink-0 flex-col border-t border-slate-800 bg-slate-950"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-4 py-2">
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-200">
                <Terminal className="h-3.5 w-3.5 text-indigo-400" />
                Backend Pipeline Logs
              </span>
              <select
                value={logsQuery.data?.level ?? "INFO"}
                onChange={(e) => setLevelMutation.mutate(e.target.value as LogLevel)}
                aria-label="Backend log level"
                className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-200"
              >
                {LOG_LEVELS.map((lvl) => (
                  <option key={lvl} value={lvl}>
                    {lvl}
                  </option>
                ))}
              </select>
              <input
                type="text"
                value={logStageFilter}
                onChange={(e) => setLogStageFilter(e.target.value)}
                placeholder="stage (e.g. kb.pipeline)"
                aria-label="Filter logs by stage"
                className="w-36 rounded border border-slate-800 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-200 placeholder:text-slate-600 focus:border-indigo-500 focus:outline-none"
              />
              <input
                type="search"
                value={logSearch}
                onChange={(e) => setLogSearch(e.target.value)}
                placeholder="search message..."
                aria-label="Search backend log messages"
                className="w-36 rounded border border-slate-800 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-200 placeholder:text-slate-600 focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setLogsPaused((v) => !v)}
                className={cn(
                  "rounded border px-2 py-0.5 text-[11px]",
                  logsPaused
                    ? "border-amber-500/40 bg-amber-500/10 text-amber-200"
                    : "border-slate-800 text-slate-400 hover:bg-slate-900 hover:text-slate-200",
                )}
              >
                {logsPaused ? "Resume" : "Pause"}
              </button>
              <button
                type="button"
                onClick={() => clearLogsMutation.mutate()}
                className="rounded border border-slate-800 px-2 py-0.5 text-[11px] text-slate-400 hover:bg-slate-900 hover:text-slate-200"
              >
                Clear
              </button>
              <button
                type="button"
                onClick={() => setLogsOpen(false)}
                aria-label="Close logs drawer"
                className="rounded p-1 text-slate-400 hover:bg-slate-900 hover:text-slate-200"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
          <div className="flex-1 overflow-y-auto p-3 font-mono text-[11px] leading-relaxed">
            {(() => {
              const needle = logSearch.trim().toLowerCase();
              const entries = (logsQuery.data?.entries ?? []).filter((e) =>
                needle
                  ? e.message.toLowerCase().includes(needle) ||
                    e.stage.toLowerCase().includes(needle)
                  : true,
              );
              if (!entries.length) {
                return <p className="text-slate-500">No backend logs match the current filter.</p>;
              }
              return entries.map((entry) => (
                <div key={entry.seq} className="flex gap-2 py-0.5 text-slate-300">
                  <span className="shrink-0 text-slate-500">
                    {entry.timestamp.slice(11, 19)}
                  </span>
                  <span
                    className={cn(
                      "w-14 shrink-0 font-semibold",
                      entry.level === "ERROR"
                        ? "text-rose-400"
                        : entry.level === "WARNING"
                          ? "text-amber-300"
                          : entry.level === "DEBUG"
                            ? "text-slate-500"
                            : "text-cyan-300",
                    )}
                  >
                    {entry.level}
                  </span>
                  {entry.stage && (
                    <span className="shrink-0 rounded bg-slate-900 px-1.5 text-indigo-300">
                      [{entry.stage}]
                    </span>
                  )}
                  <span className="break-all text-slate-200">{entry.message}</span>
                  {entry.fields && Object.keys(entry.fields).length > 0 && (
                    <span className="shrink-0 text-[10px] text-slate-500">
                      {JSON.stringify(entry.fields)}
                    </span>
                  )}
                </div>
              ));
            })()}
          </div>
        </section>
      )}
    </div>
  );
}
