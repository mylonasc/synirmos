import { useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  Check,
  Copy,
  ExternalLink,
  FileCode2,
  GitBranch,
  Loader2,
  Plus,
  Quote,
  Search,
  Sparkles,
  Tag,
  X,
} from "lucide-react";
import type {
  RetrievalMode,
  RetrievedCitation,
  SimpleRetrieveResponse,
  SimpleState,
} from "../../api/types";
import { useRetrieve } from "../../api/queries";
import { classColor, cn } from "../../lib/utils";
import { IndexSyncPanel } from "./IndexSyncPanel";

export interface GraphJumpTarget {
  entityId?: string;
  label?: string;
  query?: string;
  mode?: RetrievalMode;
}

interface RetrieveWorkbenchProps {
  state: SimpleState;
  onJumpToGraph?: (target: GraphJumpTarget) => void;
}

type ResultTab = "structured" | "markdown" | "citations";

function parseFilterValue(raw: string): string | number | boolean {
  const trimmed = raw.trim();
  if (trimmed === "true") return true;
  if (trimmed === "false") return false;
  if (trimmed !== "" && !Number.isNaN(Number(trimmed))) return Number(trimmed);
  return trimmed;
}

function formatCitationLocation(cite: RetrievedCitation): string {
  if (cite.locator) {
    const pageMatch = cite.locator.match(/@page:(\d+)/);
    const refPart = cite.locator.split("@")[0] ?? cite.locator;
    return pageMatch ? `page ${pageMatch[1]} · ${refPart}` : cite.locator;
  }
  if (cite.span) {
    return `${cite.span.revision_id.slice(0, 18)}… bytes ${cite.span.start}..${cite.span.end}`;
  }
  return cite.evidence_id.slice(0, 22);
}

export function RetrieveWorkbench({ state, onJumpToGraph }: RetrieveWorkbenchProps) {
  const isLargeOntology = state.ontology_summary?.mode === "large";
  const defaultMode: RetrievalMode = state.index.ready ? "hybrid" : "graph";
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<RetrievalMode>(defaultMode);
  const [reasoning, setReasoning] = useState(true);
  const [includeOntology, setIncludeOntology] = useState<boolean>(isLargeOntology);
  const [topK, setTopK] = useState(8);
  const [maxTokens, setMaxTokens] = useState(1200);
  const [selectedTypes, setSelectedTypes] = useState<string[]>([]);
  const [customTypeInput, setCustomTypeInput] = useState("");
  const [filters, setFilters] = useState<Record<string, string | number | boolean>>({});
  const [filterKey, setFilterKey] = useState("");
  const [filterVal, setFilterVal] = useState("");
  const [resultTab, setResultTab] = useState<ResultTab>("structured");
  const [copiedMd, setCopiedMd] = useState(false);

  const retrieveMutation = useRetrieve();
  const data: SimpleRetrieveResponse | undefined = retrieveMutation.data;
  const ctx = data?.context;

  const ontologyClasses = Object.keys(state.ontology.entities ?? {});

  function addCustomType() {
    const val = customTypeInput.trim();
    if (!val) return;
    setSelectedTypes((prev) => (prev.includes(val) ? prev : [...prev, val]));
    setCustomTypeInput("");
  }

  const entityNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const ent of ctx?.entities ?? []) {
      map.set(ent.id, ent.name || ent.id);
    }
    return map;
  }, [ctx?.entities]);

  const citationIndexById = useMemo(() => {
    const map = new Map<string, number>();
    (ctx?.citations ?? []).forEach((c, idx) => map.set(c.evidence_id, idx + 1));
    return map;
  }, [ctx?.citations]);

  function toggleType(cls: string) {
    setSelectedTypes((prev) =>
      prev.includes(cls) ? prev.filter((item) => item !== cls) : [...prev, cls],
    );
  }

  function addFilter() {
    const k = filterKey.trim();
    const v = filterVal.trim();
    if (!k || !v) return;
    setFilters((prev) => ({ ...prev, [k]: parseFilterValue(v) }));
    setFilterKey("");
    setFilterVal("");
  }

  function removeFilter(k: string) {
    setFilters((prev) => {
      const next = { ...prev };
      delete next[k];
      return next;
    });
  }

  function handleRun(e?: React.FormEvent) {
    e?.preventDefault();
    const q = query.trim();
    if (!q) return;
    retrieveMutation.mutate({
      query: q,
      mode,
      filters: Object.keys(filters).length > 0 ? filters : null,
      entity_types: selectedTypes.length > 0 ? selectedTypes : null,
      reasoning,
      max_tokens: maxTokens,
      top_k: topK,
      include_ontology: includeOntology,
      ontology_top_k: 6,
    });
  }

  async function copyMarkdown() {
    if (!data?.markdown) return;
    try {
      await navigator.clipboard.writeText(data.markdown);
      setCopiedMd(true);
      window.setTimeout(() => setCopiedMd(false), 1600);
    } catch {
      /* ignore clipboard error in headless test */
    }
  }

  const budgetPct =
    ctx?.diagnostics.token_budget && ctx.diagnostics.token_budget > 0
      ? Math.min(100, Math.round((ctx.diagnostics.estimated_tokens / ctx.diagnostics.token_budget) * 100))
      : 0;

  return (
    <div className="flex flex-col gap-4">
      <IndexSyncPanel
        index={state.index}
        ontologyIndex={state.ontology_index}
        isLargeOntology={isLargeOntology}
      />

      {/* Retrieval Controls Card */}
      <form
        onSubmit={handleRun}
        className="flex flex-col gap-3.5 rounded-xl border border-slate-800 bg-slate-900/60 p-4"
      >
        {/* Main Query Row */}
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[260px] flex-1">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Ask a grounded question (e.g. What methods outperform Transformers on long context?)"
              aria-label="Retrieval query"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2 pl-9 pr-3 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
          </div>

          <button
            type="submit"
            disabled={!query.trim() || retrieveMutation.isPending}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {retrieveMutation.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Search className="h-3.5 w-3.5" />
            )}
            Retrieve Context
          </button>
        </div>

        {/* Mode, Reasoning, Top-K & Token Budget Controls */}
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-4">
          <div className="flex flex-col gap-1">
            <span className="text-[11px] font-medium text-slate-400">Retrieval Mode</span>
            <div
              role="group"
              aria-label="Retrieval mode"
              className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5"
            >
              {(["hybrid", "lexical", "vector", "graph"] as RetrievalMode[]).map((m) => {
                const needsIndex = m !== "graph" && !state.index.ready;
                return (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setMode(m)}
                    title={
                      needsIndex
                        ? "Sync LanceDB index above before running hybrid/lexical/vector retrieval"
                        : undefined
                    }
                    className={cn(
                      "flex-1 rounded-md px-2 py-1 text-[11px] font-medium capitalize transition",
                      mode === m
                        ? "bg-indigo-600/30 text-indigo-200"
                        : "text-slate-400 hover:text-slate-200",
                    )}
                  >
                    {m}
                  </button>
                );
              })}
            </div>
          </div>

          <label className="flex flex-col justify-between gap-1 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-1.5 text-xs">
            <span className="text-[11px] font-medium text-slate-400">Ontology Reasoning</span>
            <span className="inline-flex cursor-pointer items-center gap-2 text-slate-200">
              <input
                type="checkbox"
                checked={reasoning}
                onChange={(e) => setReasoning(e.target.checked)}
                aria-label="Enable ontology reasoning"
                className="rounded border-slate-700 bg-slate-950 accent-indigo-500"
              />
              <Sparkles className="h-3.5 w-3.5 text-violet-400" />
              <span>Subclass, inverse &amp; transitive</span>
            </span>
          </label>

          <label className="flex flex-col gap-1 text-xs">
            <span className="flex items-center justify-between text-[11px] font-medium text-slate-400">
              <span>Token Budget</span>
              <strong className="font-mono text-indigo-300">{maxTokens} tok</strong>
            </span>
            <input
              type="range"
              min={200}
              max={6000}
              step={200}
              value={maxTokens}
              onChange={(e) => setMaxTokens(Number(e.target.value))}
              aria-label="Token budget"
              className="mt-1.5 accent-indigo-500"
            />
          </label>

          <label className="flex flex-col gap-1 text-xs">
            <span className="flex items-center justify-between text-[11px] font-medium text-slate-400">
              <span>Top-K Seeds</span>
              <strong className="font-mono text-slate-200">{topK}</strong>
            </span>
            <input
              type="number"
              min={1}
              max={50}
              value={topK}
              onChange={(e) => setTopK(Math.max(1, Math.min(50, Number(e.target.value) || 8)))}
              aria-label="Top-K seeds"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
            />
          </label>
        </div>

        {/* Entity class filter chips (or CURIE input for large ontologies) + metadata key=value filters */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-800/80 pt-3">
          <div className="flex flex-wrap items-center gap-2">
            {(isLargeOntology || state.ontology_index?.ready) && (
              <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-violet-500/35 bg-violet-500/10 px-2.5 py-1 text-[11px] font-medium text-violet-200">
                <input
                  type="checkbox"
                  checked={includeOntology}
                  onChange={(e) => setIncludeOntology(e.target.checked)}
                  aria-label="Include ontology TBox search"
                  className="rounded border-violet-500/50 bg-slate-950 accent-violet-500"
                />
                Unified TBox + ABox search
              </label>
            )}

            {isLargeOntology ? (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] text-slate-400">Type / CURIE:</span>
                {selectedTypes.map((t) => (
                  <span
                    key={t}
                    className="inline-flex items-center gap-1 rounded-full border border-indigo-500/40 bg-indigo-500/15 px-2 py-0.5 font-mono text-[10px] text-indigo-200"
                  >
                    {t}
                    <button
                      type="button"
                      onClick={() => toggleType(t)}
                      aria-label={`Remove class filter ${t}`}
                      className="hover:text-white"
                    >
                      <X className="h-2.5 w-2.5" />
                    </button>
                  </span>
                ))}
                <input
                  type="text"
                  value={customTypeInput}
                  onChange={(e) => setCustomTypeInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addCustomType();
                    }
                  }}
                  placeholder="e.g. PO:0009013"
                  aria-label="Entity class or CURIE filter"
                  className="w-32 rounded-md border border-slate-800 bg-slate-950 px-2 py-1 font-mono text-[11px] text-slate-200 placeholder:text-slate-600 focus:border-indigo-500 focus:outline-none"
                />
                <button
                  type="button"
                  onClick={addCustomType}
                  aria-label="Add class filter"
                  className="inline-flex items-center gap-0.5 rounded-md border border-slate-700 bg-slate-800 px-2 py-1 text-[11px] text-slate-200 hover:bg-slate-700"
                >
                  <Plus className="h-3 w-3" />
                  Type
                </button>
              </div>
            ) : (
              ontologyClasses.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-slate-400">Classes:</span>
                  {ontologyClasses.slice(0, 14).map((cls) => {
                    const active = selectedTypes.includes(cls);
                    const palette = classColor(cls);
                    return (
                      <button
                        key={cls}
                        type="button"
                        onClick={() => toggleType(cls)}
                        className={cn(
                          "rounded-full border px-2 py-0.5 text-[10px] font-medium transition",
                          active
                            ? cn(palette.bg, palette.border, palette.text)
                            : "border-slate-800 bg-slate-950 text-slate-400 hover:border-slate-700 hover:text-slate-200",
                        )}
                      >
                        {cls}
                      </button>
                    );
                  })}
                  {selectedTypes.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setSelectedTypes([])}
                      className="text-[10px] text-slate-400 hover:text-slate-200"
                    >
                      Clear
                    </button>
                  )}
                </div>
              )
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {Object.entries(filters).map(([k, v]) => (
              <span
                key={k}
                className="inline-flex items-center gap-1 rounded-full border border-indigo-500/40 bg-indigo-500/10 px-2 py-0.5 font-mono text-[10px] text-indigo-200"
              >
                {k}={String(v)}
                <button
                  type="button"
                  onClick={() => removeFilter(k)}
                  aria-label={`Remove filter ${k}`}
                  className="hover:text-white"
                >
                  <X className="h-2.5 w-2.5" />
                </button>
              </span>
            ))}
            <input
              type="text"
              value={filterKey}
              onChange={(e) => setFilterKey(e.target.value)}
              placeholder="meta key (e.g. project)"
              aria-label="Metadata filter key"
              className="w-32 rounded-md border border-slate-800 bg-slate-950 px-2 py-1 text-[11px] text-slate-200 placeholder:text-slate-600 focus:border-indigo-500 focus:outline-none"
            />
            <input
              type="text"
              value={filterVal}
              onChange={(e) => setFilterVal(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  addFilter();
                }
              }}
              placeholder="value"
              aria-label="Metadata filter value"
              className="w-24 rounded-md border border-slate-800 bg-slate-950 px-2 py-1 text-[11px] text-slate-200 placeholder:text-slate-600 focus:border-indigo-500 focus:outline-none"
            />
            <button
              type="button"
              onClick={addFilter}
              aria-label="Add metadata filter"
              className="inline-flex items-center gap-0.5 rounded-md border border-slate-700 bg-slate-800 px-2 py-1 text-[11px] text-slate-200 hover:bg-slate-700"
            >
              <Plus className="h-3 w-3" />
              Filter
            </button>
          </div>
        </div>
      </form>

      {/* Error banner */}
      {retrieveMutation.error && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3.5 text-xs text-rose-200"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <div>
            <p className="font-semibold">Retrieval failed</p>
            <p className="mt-0.5 text-rose-200/90">{retrieveMutation.error.message}</p>
          </div>
        </div>
      )}

      {/* Results Area */}
      {ctx && data && (
        <div className="flex flex-col gap-4">
          {/* Unified Ontology (TBox) Hits Strip */}
          {data.ontology_hits && data.ontology_hits.length > 0 && (
            <section
              aria-label="Unified ontology TBox hits"
              className="rounded-xl border border-violet-500/35 bg-violet-500/5 p-3.5"
            >
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="inline-flex items-center gap-1.5 font-semibold text-violet-200">
                  <Sparkles className="h-3.5 w-3.5" />
                  Matched Ontology Terms (TBox · {data.ontology_hits.length})
                </span>
                <div className="flex items-center gap-3 font-mono text-[10px] text-violet-300/80">
                  {data.query_embedding_calls !== null &&
                    data.query_embedding_calls !== undefined && (
                      <span>shared query embeds: {data.query_embedding_calls}</span>
                    )}
                  {data.tbox_receipt_fingerprint && (
                    <span>receipt: {data.tbox_receipt_fingerprint.slice(0, 16)}</span>
                  )}
                </div>
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {data.ontology_hits.map((hit) => (
                  <div
                    key={hit.term_id}
                    className="rounded-lg border border-violet-500/25 bg-slate-950/70 p-2.5 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-semibold text-white">{hit.name}</span>
                      {hit.external_id && (
                        <button
                          type="button"
                          onClick={() => {
                            if (!selectedTypes.includes(hit.external_id!)) {
                              setSelectedTypes((prev) => [...prev, hit.external_id!]);
                            }
                          }}
                          title="Click to filter KG retrieval by this CURIE (with subclasses)"
                          className="shrink-0 rounded bg-violet-500/20 px-1.5 py-0.5 font-mono text-[10px] text-violet-200 hover:bg-violet-500/35"
                        >
                          {hit.external_id}
                        </button>
                      )}
                    </div>
                    {hit.definition && (
                      <p className="mt-1 line-clamp-2 text-[11px] text-slate-400">
                        {hit.definition}
                      </p>
                    )}
                  </div>
                ))}
              </div>
            </section>
          )}

          {/* Token Budget & Retrieval Diagnostics Bar */}
          <section
            aria-label="Token budget diagnostics"
            className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="rounded-full bg-indigo-500/20 px-2.5 py-0.5 text-[11px] font-semibold uppercase text-indigo-200">
                  {ctx.mode}
                </span>
                <span
                  className={cn(
                    "rounded-full px-2 py-0.5 text-[11px] font-medium",
                    ctx.status === "complete"
                      ? "bg-emerald-500/15 text-emerald-300"
                      : ctx.status === "partial"
                        ? "bg-amber-500/15 text-amber-300"
                        : "bg-slate-800 text-slate-400",
                  )}
                >
                  status: {ctx.status}
                </span>
                {ctx.diagnostics.truncated && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-200">
                    <AlertTriangle className="h-3 w-3" />
                    budget truncated
                  </span>
                )}
                {ctx.inferences.length > 0 && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-violet-500/40 bg-violet-500/15 px-2 py-0.5 text-[11px] font-medium text-violet-200">
                    <Sparkles className="h-3 w-3" />
                    {ctx.inferences.length} inferred
                  </span>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-3 font-mono text-[11px] text-slate-400">
                <span>
                  tokens:{" "}
                  <strong className="text-slate-100">
                    {ctx.diagnostics.estimated_tokens}
                  </strong>
                  /{ctx.diagnostics.token_budget ?? "∞"} ({budgetPct}%)
                </span>
                <span>hydrated: {ctx.diagnostics.hydrated_records}</span>
                <span>embed calls: {ctx.diagnostics.embed_calls}</span>
                {onJumpToGraph && (
                  <button
                    type="button"
                    onClick={() =>
                      onJumpToGraph({
                        query: ctx.query,
                        mode: ctx.mode,
                      })
                    }
                    className="inline-flex items-center gap-1 rounded-md border border-indigo-500/40 bg-indigo-500/15 px-2 py-0.5 font-sans text-[11px] font-medium text-indigo-200 hover:bg-indigo-500/25"
                  >
                    <ExternalLink className="h-3 w-3" />
                    Visualize in Graph
                  </button>
                )}
              </div>
            </div>

            {ctx.diagnostics.token_budget && (
              <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                <div
                  className={cn(
                    "h-full transition-all",
                    ctx.diagnostics.truncated
                      ? "bg-amber-500"
                      : budgetPct > 85
                        ? "bg-indigo-400"
                        : "bg-emerald-500",
                  )}
                  style={{ width: `${budgetPct}%` }}
                />
              </div>
            )}

            {ctx.diagnostics.gaps.length > 0 && (
              <p className="mt-2 text-[11px] text-amber-300">
                Gaps: {ctx.diagnostics.gaps.join(", ")}
              </p>
            )}
          </section>

          {/* Sub-view Tabs: Structured vs Citations vs Agent Markdown */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setResultTab("structured")}
                className={cn(
                  "rounded-md px-3 py-1 font-medium transition",
                  resultTab === "structured"
                    ? "bg-indigo-600/25 text-indigo-200"
                    : "text-slate-400 hover:text-slate-200",
                )}
              >
                Grounded Context ({ctx.entities.length}E · {ctx.relations.length}R ·{" "}
                {ctx.inferences.length}I · {ctx.passages.length}P)
              </button>
              <button
                type="button"
                onClick={() => setResultTab("citations")}
                className={cn(
                  "rounded-md px-3 py-1 font-medium transition",
                  resultTab === "citations"
                    ? "bg-indigo-600/25 text-indigo-200"
                    : "text-slate-400 hover:text-slate-200",
                )}
              >
                Citations ({ctx.citations.length})
              </button>
              <button
                type="button"
                onClick={() => setResultTab("markdown")}
                className={cn(
                  "inline-flex items-center gap-1 rounded-md px-3 py-1 font-medium transition",
                  resultTab === "markdown"
                    ? "bg-indigo-600/25 text-indigo-200"
                    : "text-slate-400 hover:text-slate-200",
                )}
              >
                <FileCode2 className="h-3.5 w-3.5" />
                Agent Markdown
              </button>
            </div>

            {resultTab === "markdown" && (
              <button
                type="button"
                onClick={() => void copyMarkdown()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-800"
              >
                {copiedMd ? (
                  <>
                    <Check className="h-3.5 w-3.5 text-emerald-400" />
                    Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3.5 w-3.5" />
                    Copy Markdown
                  </>
                )}
              </button>
            )}
          </div>

          {resultTab === "markdown" && (
            <pre className="max-h-[540px] overflow-auto rounded-xl border border-slate-800 bg-slate-950 p-4 font-mono text-xs leading-relaxed text-slate-200 whitespace-pre-wrap">
              {data.markdown}
            </pre>
          )}

          {resultTab === "citations" && (
            <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
              {ctx.citations.length === 0 ? (
                <p className="text-xs text-slate-500">No citations attached to this context.</p>
              ) : (
                ctx.citations.map((cite, idx) => (
                  <div
                    key={cite.evidence_id}
                    className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2 text-[11px] text-slate-400">
                      <span className="inline-flex items-center gap-1.5 font-mono font-semibold text-indigo-300">
                        <Quote className="h-3 w-3" />[{idx + 1}] {formatCitationLocation(cite)}
                      </span>
                      <span className="rounded bg-slate-950 px-1.5 py-0.5 text-[10px]">
                        {cite.text_origin}
                      </span>
                    </div>
                    {cite.quote && (
                      <p className="mt-1.5 italic text-slate-200">“{cite.quote}”</p>
                    )}
                    <p className="mt-1 truncate font-mono text-[10px] text-slate-500">
                      {cite.source_instance} · {cite.evidence_id}
                    </p>
                  </div>
                ))
              )}
            </div>
          )}

          {resultTab === "structured" && (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
              {/* Left column: Passages */}
              <div className="flex flex-col gap-3 lg:col-span-6">
                <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
                  <BookOpen className="h-3.5 w-3.5 text-cyan-400" />
                  Grounded Passages ({ctx.passages.length})
                </div>
                {ctx.passages.length === 0 ? (
                  <div className="rounded-xl border border-dashed border-slate-800 bg-slate-950/50 p-5 text-xs text-slate-500">
                    No passages returned for this query/mode.
                  </div>
                ) : (
                  ctx.passages.map((p) => (
                    <article
                      key={p.id}
                      className="rounded-xl border border-slate-800 bg-slate-950/75 p-3.5 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-400">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 font-medium text-cyan-200">
                            {p.why}
                          </span>
                          {p.score !== null && (
                            <span className="font-mono text-slate-300">
                              score {p.score.toFixed(3)}
                            </span>
                          )}
                          {p.locator && (
                            <span className="font-mono text-slate-500">{p.locator}</span>
                          )}
                        </div>
                        <div className="flex items-center gap-1">
                          {p.citation_ids.map((cid) => {
                            const num = citationIndexById.get(cid);
                            return num ? (
                              <button
                                key={cid}
                                type="button"
                                onClick={() => setResultTab("citations")}
                                className="rounded bg-indigo-500/20 px-1.5 py-0.5 font-mono text-[10px] text-indigo-200 hover:bg-indigo-500/35"
                              >
                                [{num}]
                              </button>
                            ) : null;
                          })}
                        </div>
                      </div>
                      <p className="mt-2 whitespace-pre-wrap leading-relaxed text-slate-200">
                        {p.text}
                      </p>
                    </article>
                  ))
                )}
              </div>

              {/* Right column: Entities, Asserted Relations, and Inferred Derivations */}
              <div className="flex flex-col gap-4 lg:col-span-6">
                {/* Inferred Relations (Ontology Reasoning) */}
                {ctx.inferences.length > 0 && (
                  <div className="flex flex-col gap-2">
                    <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-violet-300">
                      <Sparkles className="h-3.5 w-3.5" />
                      Inferred via Ontology Reasoning ({ctx.inferences.length})
                    </div>
                    {ctx.inferences.map((inf, idx) => {
                      const srcName = entityNameById.get(inf.source_id) ?? inf.source_id;
                      const dstName = entityNameById.get(inf.target_id) ?? inf.target_id;
                      return (
                        <div
                          key={`${inf.source_id}-${inf.predicate}-${inf.target_id}-${idx}`}
                          className="rounded-xl border border-violet-500/35 bg-violet-500/10 p-3 text-xs"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="rounded bg-violet-500/25 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-violet-200">
                                Inferred · {inf.derivation}
                              </span>
                              <span className="font-medium text-white">{srcName}</span>
                              <ArrowRight className="h-3 w-3 text-violet-300" />
                              <span className="font-mono text-[11px] font-semibold text-violet-200">
                                {inf.predicate}
                              </span>
                              <ArrowRight className="h-3 w-3 text-violet-300" />
                              <span className="font-medium text-white">{dstName}</span>
                            </div>
                            {onJumpToGraph && (
                              <button
                                type="button"
                                onClick={() =>
                                  onJumpToGraph({ entityId: inf.source_id, label: srcName })
                                }
                                className="inline-flex items-center gap-1 text-[10px] font-medium text-violet-200 hover:underline"
                              >
                                <ExternalLink className="h-3 w-3" />
                                Graph
                              </button>
                            )}
                          </div>
                          <p className="mt-1 text-[11px] text-violet-200/80">{inf.why}</p>
                        </div>
                      );
                    })}
                  </div>
                )}

                {/* Asserted Relations */}
                <div className="flex flex-col gap-2">
                  <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
                    <GitBranch className="h-3.5 w-3.5 text-indigo-400" />
                    Asserted Relations ({ctx.relations.length})
                  </div>
                  {ctx.relations.length === 0 ? (
                    <p className="text-xs text-slate-500">No asserted relations in context.</p>
                  ) : (
                    <div className="flex flex-col gap-1.5">
                      {ctx.relations.map((rel) => {
                        const srcName = entityNameById.get(rel.source_id) ?? rel.source_id;
                        const dstName = entityNameById.get(rel.target_id) ?? rel.target_id;
                        return (
                          <div
                            key={rel.id}
                            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/75 px-3 py-2 text-xs"
                          >
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
                                Explicit
                              </span>
                              <span className="font-medium text-slate-100">{srcName}</span>
                              <ArrowRight className="h-3 w-3 text-slate-500" />
                              <span className="font-mono text-[11px] font-semibold text-indigo-300">
                                {rel.predicate}
                              </span>
                              <ArrowRight className="h-3 w-3 text-slate-500" />
                              <span className="font-medium text-slate-100">{dstName}</span>
                            </div>
                            <div className="flex items-center gap-2 text-[10px] text-slate-400">
                              <span>hop {rel.hop}</span>
                              {onJumpToGraph && (
                                <button
                                  type="button"
                                  onClick={() =>
                                    onJumpToGraph({ entityId: rel.source_id, label: srcName })
                                  }
                                  className="inline-flex items-center gap-0.5 text-indigo-300 hover:underline"
                                >
                                  <ExternalLink className="h-3 w-3" />
                                  Graph
                                </button>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                {/* Entities */}
                <div className="flex flex-col gap-2">
                  <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-300">
                    <Tag className="h-3.5 w-3.5 text-indigo-400" />
                    Retrieved Entities ({ctx.entities.length})
                  </div>
                  {ctx.entities.length === 0 ? (
                    <p className="text-xs text-slate-500">No entities matched.</p>
                  ) : (
                    <div className="flex flex-col gap-1.5">
                      {ctx.entities.map((ent) => {
                        const cls = ent.labels[0] ?? "Entity";
                        const palette = classColor(cls);
                        return (
                          <div
                            key={ent.id}
                            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/75 px-3 py-2 text-xs"
                          >
                            <div className="flex flex-wrap items-center gap-2">
                              <span className={cn("h-2 w-2 rounded-full", palette.dot)} />
                              <span className="font-medium text-slate-100">{ent.name}</span>
                              {ent.labels.map((lbl) => (
                                <span
                                  key={lbl}
                                  className={cn(
                                    "rounded border px-1.5 py-0.5 text-[10px]",
                                    palette.bg,
                                    palette.border,
                                    palette.text,
                                  )}
                                >
                                  {lbl}
                                </span>
                              ))}
                              <span className="text-[10px] text-slate-400">{ent.why}</span>
                            </div>
                            <div className="flex items-center gap-2">
                              {ent.score !== null && (
                                <span className="font-mono text-[10px] text-slate-400">
                                  {ent.score.toFixed(3)}
                                </span>
                              )}
                              {onJumpToGraph && (
                                <button
                                  type="button"
                                  onClick={() =>
                                    onJumpToGraph({ entityId: ent.id, label: ent.name })
                                  }
                                  className="inline-flex items-center gap-1 rounded border border-indigo-500/35 bg-indigo-500/10 px-2 py-0.5 text-[10px] font-medium text-indigo-200 hover:bg-indigo-500/25"
                                >
                                  <ExternalLink className="h-3 w-3" />
                                  Open in Graph
                                </button>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
