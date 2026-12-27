import { useEffect, useState } from "react";
import {
  AlertCircle,
  ArrowUpRight,
  BookOpen,
  CheckCircle2,
  ChevronRight,
  Database,
  FileUp,
  Layers,
  Loader2,
  RefreshCw,
  Search,
  Sparkles,
} from "lucide-react";
import type {
  OntologySearchResponse,
  SimpleState,
  SyncOntologyIndexResponse,
} from "../../api/types";
import { ApiError } from "../../api/client";
import {
  useImportOntologyPreset,
  useOntologyTerm,
  useSearchOntology,
  useSyncOntologyIndex,
  useUploadOntologyFile,
} from "../../api/queries";
import { cn } from "../../lib/utils";

interface LargeOntologyPanelProps {
  state: SimpleState;
}

export function LargeOntologyPanel({ state }: LargeOntologyPanelProps) {
  const summary = state.ontology_summary;
  const ontIndex = state.ontology_index;
  const providers = state.embedding_providers ?? [];

  const [selectedProviderId, setSelectedProviderId] = useState<string>(
    ontIndex?.embedding_provider_id ?? state.embedding_config?.provider_id ?? "hash",
  );
  const [embeddingDim, setEmbeddingDim] = useState<string>(
    ontIndex?.embedding_dimension ? String(ontIndex.embedding_dimension) : "",
  );
  const [vectorSearch, setVectorSearch] = useState<"auto" | "exact" | "ann">("auto");
  const [consent, setConsent] = useState<boolean>(
    Boolean(state.embedding_config?.consented) || selectedProviderId === "hash",
  );

  // TBox search state
  const [query, setQuery] = useState("floral meristem");
  const [searchMode, setSearchMode] = useState<"hybrid" | "lexical" | "vector">(
    ontIndex?.ready ? "hybrid" : "lexical",
  );
  const [kindFilter, setKindFilter] = useState<"" | "ontology_class" | "ontology_property">("");
  const [branchFilter, setBranchFilter] = useState<string>("");
  const [previewSlice, setPreviewSlice] = useState<boolean>(true);
  const [maxClasses, setMaxClasses] = useState<number>(18);
  const [selectedTermId, setSelectedTermId] = useState<string | null>(
    summary?.top_roots?.[0]?.id ?? null,
  );

  const [lastSync, setLastSync] = useState<SyncOntologyIndexResponse | null>(null);
  const [toast, setToast] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const importPresetMutation = useImportOntologyPreset();
  const uploadMutation = useUploadOntologyFile();
  const syncIndexMutation = useSyncOntologyIndex();
  const searchMutation = useSearchOntology();
  const termQuery = useOntologyTerm(selectedTermId);

  useEffect(() => {
    if (ontIndex?.ready && searchMode === "lexical") {
      setSearchMode("hybrid");
    }
  }, [ontIndex?.ready]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const firstRoot = summary?.top_roots?.[0]?.id ?? null;
    if (!selectedTermId && firstRoot) {
      setSelectedTermId(firstRoot);
    }
  }, [summary?.top_roots, selectedTermId]);

  const activeProvider = providers.find((p) => p.id === selectedProviderId);
  const needsConsent = Boolean(activeProvider?.needs_consent);

  function handleProviderChange(nextId: string) {
    setSelectedProviderId(nextId);
    const chosen = providers.find((p) => p.id === nextId);
    setEmbeddingDim(chosen?.default_dimension ? String(chosen.default_dimension) : "");
    setConsent(!chosen?.needs_consent);
  }

  async function handleSyncTbox(forceRebuild: boolean) {
    if (needsConsent && !consent) {
      setToast({
        kind: "err",
        text: "Confirm consent before sending ontology text to an external embedding provider.",
      });
      return;
    }
    setToast(null);
    const parsedDim = embeddingDim.trim() ? Number(embeddingDim.trim()) : null;
    try {
      const res = await syncIndexMutation.mutateAsync({
        vector_search: vectorSearch,
        embedding_provider_id: selectedProviderId,
        embedding_dimension: parsedDim && !Number.isNaN(parsedDim) ? parsedDim : null,
        consent: needsConsent ? consent : false,
        force_rebuild: forceRebuild,
      });
      setLastSync(res);
      setToast({
        kind: "ok",
        text: res.reused
          ? `Reused sealed TBox index (${res.total_terms.toLocaleString()} terms · 0 embedding calls).`
          : `Indexed ${res.total_terms.toLocaleString()} ontology terms (${res.vector_search}) in ${(res.elapsed_ms / 1000).toFixed(2)}s.`,
      });
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof ApiError ? err.message : err instanceof Error ? err.message : "TBox sync failed",
      });
    }
  }

  async function handleSearch(e?: React.FormEvent) {
    e?.preventDefault();
    const q = query.trim();
    if (!q) return;
    setToast(null);
    try {
      const res = await searchMutation.mutateAsync({
        query: q,
        mode: ontIndex?.ready ? searchMode : "lexical",
        top_k: 12,
        kind: kindFilter || null,
        branch: branchFilter || null,
        preview_slice: previewSlice,
        max_classes: maxClasses,
        max_predicates: 6,
        consent: needsConsent ? consent : false,
      });
      if (res.hits.length > 0) {
        setSelectedTermId(res.hits[0].term_id);
      }
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof ApiError ? err.message : err instanceof Error ? err.message : "Ontology search failed",
      });
    }
  }

  async function handleSwitchPlantVariant(presetKey: "plant_ontology_full" | "plant_ontology_slice") {
    setToast(null);
    try {
      const res = await importPresetMutation.mutateAsync(presetKey);
      const count = res.ontology_summary?.class_count ?? 0;
      setSelectedTermId(res.ontology_summary?.top_roots?.[0]?.id ?? null);
      setToast({
        kind: "ok",
        text: `Loaded ${res.ontology_summary?.source_name ?? presetKey} (${count.toLocaleString()} active classes).`,
      });
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof ApiError ? err.message : err instanceof Error ? err.message : "Failed to load ontology",
      });
    }
  }

  async function handleFileUpload(file: File | null) {
    if (!file) return;
    setToast(null);
    try {
      const res = await uploadMutation.mutateAsync(file);
      setSelectedTermId(res.ontology_summary?.top_roots?.[0]?.id ?? null);
      setToast({
        kind: "ok",
        text: `Imported ${file.name} (${res.ontology_summary?.class_count.toLocaleString() ?? 0} classes, ${res.ontology_summary?.property_count ?? 0} properties).`,
      });
    } catch (err) {
      setToast({
        kind: "err",
        text: err instanceof ApiError ? err.message : err instanceof Error ? err.message : "Ontology upload failed",
      });
    }
  }

  const searchResult: OntologySearchResponse | undefined = searchMutation.data;
  const term = termQuery.data;

  return (
    <div className="flex flex-col gap-5">
      {/* Large Ontology Summary & Variant Bar */}
      <section
        aria-label="Large ontology summary"
        className="rounded-xl border border-indigo-500/35 bg-indigo-500/5 p-4"
      >
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded bg-indigo-500/20 px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-indigo-200">
                Large Ontology · {(summary?.format ?? "obo").toUpperCase()}
              </span>
              <h2 className="text-base font-semibold text-white">
                {summary?.source_name ?? "File-backed Ontology"}
              </h2>
              {summary?.fingerprint && (
                <code className="rounded bg-slate-950 px-2 py-0.5 text-[10px] text-slate-400">
                  {summary.fingerprint.slice(0, 18)}
                </code>
              )}
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Authoritative TBox stays outside prompts and DOM tables. Build the standalone{" "}
              <code className="text-indigo-200">OntologyHybridIndex</code> below, then let{" "}
              <code className="text-indigo-200">HybridOntologySelector</code> and bounded LangChain
              agentic loops pull compact ~18-class slices on demand.
            </p>
            <div className="mt-2.5 flex flex-wrap gap-3 text-xs text-slate-200">
              <span className="rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1">
                <strong className="text-white">
                  {(summary?.class_count ?? 0).toLocaleString()}
                </strong>{" "}
                active classes
              </span>
              <span className="rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1">
                <strong className="text-white">{summary?.property_count ?? 0}</strong> properties
              </span>
              <span className="rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1">
                <strong className="text-white">
                  {(summary?.tbox_relation_count ?? 0).toLocaleString()}
                </strong>{" "}
                TBox relations
              </span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {summary?.full_po_available && (
              <button
                type="button"
                disabled={importPresetMutation.isPending}
                onClick={() => void handleSwitchPlantVariant("plant_ontology_full")}
                className={cn(
                  "rounded-lg border px-2.5 py-1.5 text-xs font-medium transition",
                  summary.source_name === "po.obo"
                    ? "border-indigo-500/60 bg-indigo-600/25 text-indigo-100"
                    : "border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800",
                )}
              >
                Full PO (1,659C)
              </button>
            )}
            {summary?.slice_po_available && (
              <button
                type="button"
                disabled={importPresetMutation.isPending}
                onClick={() => void handleSwitchPlantVariant("plant_ontology_slice")}
                className={cn(
                  "rounded-lg border px-2.5 py-1.5 text-xs font-medium transition",
                  summary.source_name === "po_slice.obo"
                    ? "border-indigo-500/60 bg-indigo-600/25 text-indigo-100"
                    : "border-slate-700 bg-slate-900 text-slate-300 hover:bg-slate-800",
                )}
              >
                Bundled PO Slice (176C)
              </button>
            )}
            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition hover:border-indigo-500/50 hover:bg-slate-800">
              <FileUp className="h-3.5 w-3.5 text-indigo-400" />
              Upload .obo / .owl / .ttl
              <input
                type="file"
                accept=".obo,.owl,.rdf,.xml,.ttl,.json"
                className="sr-only"
                onChange={(e) => {
                  const f = e.target.files?.[0] ?? null;
                  e.target.value = "";
                  void handleFileUpload(f);
                }}
              />
            </label>
          </div>
        </div>
      </section>

      {/* Step 1b: Standalone TBox Hybrid Index Card */}
      <section
        aria-label="Ontology TBox hybrid index"
        className="rounded-xl border border-slate-800 bg-slate-900/60 p-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="flex items-center gap-1.5 text-sm font-semibold text-white">
              <Database className="h-4 w-4 text-emerald-400" />
              Ontology Hybrid Index (TBox · LanceDB)
            </div>
            <span
              className={cn(
                "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium",
                ontIndex?.ready
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
                  : "border-amber-500/40 bg-amber-500/10 text-amber-200",
              )}
            >
              {ontIndex?.ready ? (
                <>
                  <CheckCircle2 className="h-3 w-3" />
                  Indexed · {ontIndex.total_terms.toLocaleString()} terms ·{" "}
                  {ontIndex.vector_search ?? "exact"} · {ontIndex.embedding_label}
                </>
              ) : (
                <>Not indexed yet — build for BM25 + Dense semantic mapping</>
              )}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={!ontIndex?.rag_available || syncIndexMutation.isPending}
              onClick={() => void handleSyncTbox(false)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-emerald-500 disabled:opacity-40"
            >
              {syncIndexMutation.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RefreshCw className="h-3.5 w-3.5" />
              )}
              {ontIndex?.ready ? "Sync / Verify TBox Index" : "Build Ontology Index"}
            </button>
            {ontIndex?.ready && (
              <button
                type="button"
                disabled={syncIndexMutation.isPending}
                onClick={() => void handleSyncTbox(true)}
                className="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-40"
              >
                Force Rebuild
              </button>
            )}
          </div>
        </div>

        {/* Embedding provider & vector policy row */}
        <div className="mt-3 grid grid-cols-1 gap-3 border-t border-slate-800/80 pt-3 md:grid-cols-3">
          <label className="flex flex-col gap-1 text-xs text-slate-300">
            <span className="text-[11px] font-medium text-slate-400">
              Embedding Backend (shared by TBox &amp; ABox)
            </span>
            <select
              value={selectedProviderId}
              onChange={(e) => handleProviderChange(e.target.value)}
              aria-label="Ontology embedding provider"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
            >
              {providers.length > 0 ? (
                providers.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label}
                  </option>
                ))
              ) : (
                <option value="hash">Offline Hash Embeddings (32D)</option>
              )}
            </select>
          </label>

          <label className="flex flex-col gap-1 text-xs text-slate-300">
            <span className="text-[11px] font-medium text-slate-400">
              Vector Dimension (optional, e.g. 256 for text-embedding-3-small)
            </span>
            <input
              type="number"
              min={8}
              max={4096}
              value={embeddingDim}
              onChange={(e) => setEmbeddingDim(e.target.value)}
              placeholder={activeProvider?.default_dimension ? String(activeProvider.default_dimension) : "auto"}
              aria-label="Embedding vector dimension"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
          </label>

          <label className="flex flex-col gap-1 text-xs text-slate-300">
            <span className="text-[11px] font-medium text-slate-400">Vector Search Policy</span>
            <select
              value={vectorSearch}
              onChange={(e) => setVectorSearch(e.target.value as "auto" | "exact" | "ann")}
              aria-label="Vector search policy"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
            >
              <option value="auto">Auto (exact &lt; 4k terms, IVF_FLAT ANN ≥ 4k)</option>
              <option value="exact">Exact cosine</option>
              <option value="ann">Approximate (IVF_FLAT ANN)</option>
            </select>
          </label>
        </div>

        {needsConsent && (
          <label className="mt-2.5 inline-flex cursor-pointer items-center gap-2 text-xs text-amber-300">
            <input
              type="checkbox"
              checked={consent}
              onChange={(e) => setConsent(e.target.checked)}
              className="rounded border-amber-500/50 bg-slate-950 accent-amber-500"
            />
            I consent to sending ontology term cards and search queries to{" "}
            <strong>{activeProvider?.label}</strong>
          </label>
        )}

        {lastSync && (
          <div
            role="status"
            className="mt-2.5 flex flex-wrap items-center gap-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-[11px] text-emerald-200"
          >
            <span className="font-semibold">
              {lastSync.reused ? "Reused immutable TBox generation" : "Built TBox generation"}:
            </span>
            <span>{lastSync.total_terms.toLocaleString()} terms</span>
            <span>mode: {lastSync.vector_search}</span>
            <span>{lastSync.elapsed_ms.toFixed(0)} ms</span>
            <code className="text-emerald-300/80">{lastSync.generation_id.slice(0, 18)}</code>
          </div>
        )}
      </section>

      {toast && (
        <div
          role="status"
          className={cn(
            "flex items-center gap-2 rounded-xl border px-3.5 py-2.5 text-xs",
            toast.kind === "ok"
              ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
              : "border-rose-500/40 bg-rose-500/10 text-rose-200",
          )}
        >
          {toast.kind === "ok" ? (
            <CheckCircle2 className="h-4 w-4 shrink-0" />
          ) : (
            <AlertCircle className="h-4 w-4 shrink-0" />
          )}
          <span>{toast.text}</span>
        </div>
      )}

      {/* Interactive Hybrid TBox Search + On-Demand Term Card Browser */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        {/* Left: Search & Hits + Slice Preview */}
        <section className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-7">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-white">
                Search Ontology &amp; Preview Extraction Slice
              </h3>
              <p className="text-xs text-slate-400">
                Test BM25 + Dense term mapping (CURIEs, synonyms, paraphrases) and inspect the
                bounded <code className="text-indigo-300">OntologySlice</code> passed to extractors.
              </p>
            </div>
          </div>

          <form onSubmit={handleSearch} className="flex flex-col gap-2.5">
            <div className="flex gap-2">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-slate-500" />
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search terms, CURIEs (PO:0009032), synonyms, or descriptions..."
                  aria-label="Search large ontology"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <button
                type="submit"
                disabled={!query.trim() || searchMutation.isPending}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-40"
              >
                {searchMutation.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Search className="h-3.5 w-3.5" />
                )}
                Search TBox
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-2 text-[11px]">
              <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5">
                {(["hybrid", "lexical", "vector"] as const).map((m) => (
                  <button
                    key={m}
                    type="button"
                    disabled={m !== "lexical" && !ontIndex?.ready}
                    onClick={() => setSearchMode(m)}
                    className={cn(
                      "rounded-md px-2 py-1 capitalize transition disabled:opacity-35",
                      searchMode === m
                        ? "bg-indigo-600/30 text-indigo-200"
                        : "text-slate-400 hover:text-slate-200",
                    )}
                  >
                    {m}
                  </button>
                ))}
              </div>

              <select
                value={kindFilter}
                onChange={(e) =>
                  setKindFilter(e.target.value as "" | "ontology_class" | "ontology_property")
                }
                aria-label="Filter ontology term kind"
                className="rounded-lg border border-slate-800 bg-slate-950 px-2 py-1 text-slate-200"
              >
                <option value="">All terms</option>
                <option value="ontology_class">Classes only</option>
                <option value="ontology_property">Properties only</option>
              </select>

              {(summary?.top_roots?.length ?? 0) > 0 && (
                <select
                  value={branchFilter}
                  onChange={(e) => setBranchFilter(e.target.value)}
                  aria-label="Filter ontology branch"
                  className="max-w-52 rounded-lg border border-slate-800 bg-slate-950 px-2 py-1 text-slate-200"
                >
                  <option value="">All branches</option>
                  {summary?.top_roots.map((r) => (
                    <option key={r.id} value={r.external_id ?? r.id}>
                      {r.name} ({r.descendant_count})
                    </option>
                  ))}
                </select>
              )}

              <label className="inline-flex cursor-pointer items-center gap-1.5 text-slate-300">
                <input
                  type="checkbox"
                  checked={previewSlice}
                  onChange={(e) => setPreviewSlice(e.target.checked)}
                  className="rounded border-slate-700 bg-slate-950 accent-indigo-500"
                />
                Preview slice (≤
                <input
                  type="number"
                  min={5}
                  max={50}
                  value={maxClasses}
                  onChange={(e) => setMaxClasses(Math.max(5, Math.min(50, Number(e.target.value) || 18)))}
                  aria-label="Slice preview max classes"
                  className="w-11 rounded border border-slate-700 bg-slate-950 px-1 py-0.5 text-center font-mono text-[11px] text-indigo-200"
                />
                classes)
              </label>
            </div>
          </form>

          {/* Search hits */}
          {searchResult ? (
            <div className="flex flex-col gap-2">
              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                <span>
                  {searchResult.hits.length} hit(s) via{" "}
                  <strong className="text-slate-200">{searchResult.mode}</strong> in{" "}
                  <strong className="text-slate-200">{searchResult.elapsed_ms} ms</strong>
                </span>
                {searchResult.receipt_fingerprint && (
                  <code className="text-[10px] text-slate-500">
                    receipt: {searchResult.receipt_fingerprint.slice(0, 18)}
                  </code>
                )}
              </div>

              <div className="flex max-h-80 flex-col gap-1.5 overflow-y-auto pr-1">
                {searchResult.hits.map((hit) => {
                  const isSelected = selectedTermId === hit.term_id;
                  return (
                    <button
                      key={hit.term_id}
                      type="button"
                      onClick={() => setSelectedTermId(hit.term_id)}
                      className={cn(
                        "flex flex-col items-start rounded-lg border p-2.5 text-left transition",
                        isSelected
                          ? "border-indigo-400/70 bg-indigo-500/15"
                          : "border-slate-800 bg-slate-950/60 hover:border-slate-700",
                      )}
                    >
                      <div className="flex w-full items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-2">
                          <span className="truncate text-xs font-semibold text-white">
                            {hit.name}
                          </span>
                          {hit.external_id && (
                            <span className="shrink-0 rounded bg-indigo-500/20 px-1.5 py-0.5 font-mono text-[10px] text-indigo-200">
                              {hit.external_id}
                            </span>
                          )}
                          <span className="shrink-0 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                            {hit.term_kind === "ontology_property" ? "relation" : "class"}
                          </span>
                        </div>
                        <div className="flex shrink-0 items-center gap-1 font-mono text-[10px] text-slate-400">
                          {hit.lexical_rank && <span>L#{hit.lexical_rank}</span>}
                          {hit.vector_rank && <span>V#{hit.vector_rank}</span>}
                        </div>
                      </div>
                      {hit.definition && (
                        <p className="mt-1 line-clamp-2 text-[11px] text-slate-400">
                          {hit.definition}
                        </p>
                      )}
                    </button>
                  );
                })}
                {searchResult.hits.length === 0 && (
                  <p className="rounded-lg border border-dashed border-slate-800 py-5 text-center text-xs text-slate-500">
                    No matching ontology terms found.
                  </p>
                )}
              </div>

              {/* Compact OntologySlice Preview */}
              {searchResult.slice && (
                <div className="mt-1 rounded-lg border border-violet-500/30 bg-violet-500/5 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="inline-flex items-center gap-1.5 font-semibold text-violet-200">
                      <Sparkles className="h-3.5 w-3.5" />
                      Extraction OntologySlice ({searchResult.slice.class_count} classes ·{" "}
                      {searchResult.slice.predicate_count} predicates)
                    </span>
                    <span className="text-[10px] text-violet-300/80">
                      vs. {(summary?.class_count ?? 0).toLocaleString()} total classes
                    </span>
                  </div>
                  <div className="mt-2 flex flex-wrap gap-1">
                    {searchResult.slice.classes.map((c) => (
                      <button
                        key={c.class_id}
                        type="button"
                        onClick={() => setSelectedTermId(c.class_id)}
                        className="rounded border border-violet-500/30 bg-slate-950/80 px-2 py-0.5 text-[11px] text-violet-100 hover:border-violet-400"
                      >
                        {c.name}
                        {c.external_id && (
                          <span className="ml-1 font-mono text-[10px] text-violet-300/75">
                            {c.external_id}
                          </span>
                        )}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : (
            /* Top Root Branches quick browse before first search */
            <div className="flex flex-col gap-2">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                Top Ontology Branches (click to inspect)
              </div>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {(summary?.top_roots ?? []).map((root) => (
                  <button
                    key={root.id}
                    type="button"
                    onClick={() => setSelectedTermId(root.id)}
                    className={cn(
                      "flex items-center justify-between rounded-lg border p-2.5 text-left transition",
                      selectedTermId === root.id
                        ? "border-indigo-400/70 bg-indigo-500/15"
                        : "border-slate-800 bg-slate-950/60 hover:border-slate-700",
                    )}
                  >
                    <div className="min-w-0">
                      <div className="truncate text-xs font-semibold text-slate-100">
                        {root.name}
                      </div>
                      <div className="text-[10px] text-slate-400">
                        {root.external_id ?? root.id} · {root.descendant_count.toLocaleString()}{" "}
                        descendants
                      </div>
                    </div>
                    <ChevronRight className="h-3.5 w-3.5 shrink-0 text-slate-500" />
                  </button>
                ))}
              </div>
            </div>
          )}
        </section>

        {/* Right: On-Demand Term Card & Taxonomy Navigator */}
        <section
          aria-label="Ontology term inspector"
          className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-5"
        >
          <div className="flex items-center gap-1.5 text-sm font-semibold text-white">
            <BookOpen className="h-4 w-4 text-sky-400" />
            Term Card &amp; Taxonomy Navigator
          </div>

          {termQuery.isLoading ? (
            <div className="flex items-center gap-2 py-8 text-xs text-slate-400">
              <Loader2 className="h-4 w-4 animate-spin" />
              Loading term card...
            </div>
          ) : term ? (
            <div className="flex flex-col gap-3 text-xs">
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold text-white">{term.name}</span>
                  {term.external_id && (
                    <span className="rounded bg-indigo-500/20 px-1.5 py-0.5 font-mono text-[11px] text-indigo-200">
                      {term.external_id}
                    </span>
                  )}
                </div>
                <div className="mt-1 flex flex-wrap gap-2 text-[10px] text-slate-400">
                  <code className="rounded bg-slate-950 px-1.5 py-0.5">{term.term_id}</code>
                  {term.namespace && <span>ns: {term.namespace}</span>}
                  {term.descendant_count > 0 && (
                    <span>{term.descendant_count.toLocaleString()} descendants</span>
                  )}
                </div>
                {term.definition && (
                  <p className="mt-2 rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 text-[11px] leading-relaxed text-slate-300">
                    {term.definition}
                  </p>
                )}
              </div>

              {term.synonyms.length > 0 && (
                <div>
                  <div className="mb-1 text-[11px] font-semibold text-slate-400">Synonyms</div>
                  <div className="flex flex-wrap gap-1">
                    {term.synonyms.slice(0, 10).map((syn) => (
                      <span
                        key={syn}
                        className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-slate-200"
                      >
                        {syn}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {term.parents.length > 0 && (
                <div>
                  <div className="mb-1 text-[11px] font-semibold text-slate-400">
                    Parents (is_a)
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {term.parents.map((p) => (
                      <button
                        key={p.id}
                        type="button"
                        onClick={() => setSelectedTermId(p.id)}
                        className="inline-flex items-center gap-1 rounded-md border border-sky-500/35 bg-sky-500/10 px-2 py-1 text-[11px] text-sky-200 hover:bg-sky-500/20"
                      >
                        <ArrowUpRight className="h-3 w-3" />
                        {p.name}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {term.relations_out.length > 0 && (
                <div>
                  <div className="mb-1 text-[11px] font-semibold text-slate-400">
                    TBox Relations
                  </div>
                  <div className="flex flex-col gap-1">
                    {term.relations_out.slice(0, 8).map((rel, i) => (
                      <button
                        key={`${rel.predicate}-${rel.target_id}-${i}`}
                        type="button"
                        onClick={() => setSelectedTermId(rel.target_id)}
                        className="flex items-center justify-between rounded border border-slate-800 bg-slate-950/70 px-2 py-1 text-left text-[11px] text-slate-200 hover:border-indigo-500/50"
                      >
                        <span>
                          <code className="text-violet-300">{rel.predicate}</code> →{" "}
                          {rel.target_name}
                        </span>
                        <ChevronRight className="h-3 w-3 text-slate-500" />
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {term.children.length > 0 && (
                <div>
                  <div className="mb-1 text-[11px] font-semibold text-slate-400">
                    Direct Children ({term.children.length}
                    {term.total_children > term.children.length
                      ? ` of ${term.total_children}`
                      : ""}
                    )
                  </div>
                  <div className="flex max-h-44 flex-wrap gap-1.5 overflow-y-auto pr-1">
                    {term.children.map((ch) => (
                      <button
                        key={ch.id}
                        type="button"
                        onClick={() => setSelectedTermId(ch.id)}
                        className="rounded-md border border-slate-800 bg-slate-950 px-2 py-1 text-[11px] text-slate-200 hover:border-indigo-500/60 hover:text-white"
                      >
                        {ch.name}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="flex flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-slate-800 py-10 text-center text-xs text-slate-500">
              <Layers className="h-5 w-5 text-slate-600" />
              <span>Select a branch or search hit to inspect its term card.</span>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
