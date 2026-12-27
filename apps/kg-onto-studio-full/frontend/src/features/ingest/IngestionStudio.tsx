import { useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  BookOpen,
  CheckCircle2,
  Cpu,
  FileText,
  FileUp,
  Loader2,
  Plus,
  RefreshCw,
  Server,
  Sparkles,
  Tag,
  X,
} from "lucide-react";
import type {
  AgentLoopReportView,
  ContextMode,
  PdfIngestRunView,
  SimpleDocumentRecord,
  SimpleSampleNote,
  SimpleState,
} from "../../api/types";
import { ApiError } from "../../api/client";
import {
  useCheckDocling,
  useImportOntologyPreset,
  useIngestRuns,
  useIngestText,
  useReplaceText,
  useSaveOntology,
  useStartPdfIngest,
  useSyncOntologyIndex,
} from "../../api/queries";
import { cn } from "../../lib/utils";
import { DocumentsLibrary } from "./DocumentsLibrary";
import { PdfRunsPanel } from "./PdfRunsPanel";

interface IngestionStudioProps {
  state: SimpleState;
}

type InputTab = "pdf" | "text" | "samples";

const MAX_PDF_BYTES = 50 * 1024 * 1024;
const MAX_TEXT_CHARS = 48_000;

const CONTEXT_MODES: Array<{ id: ContextMode; label: string; hint: string }> = [
  { id: "none", label: "None", hint: "Independent passage extraction" },
  { id: "structural", label: "Structural", hint: "Document headings & sibling passages" },
  { id: "graph", label: "Graph", hint: "Prior extracted entities in KB" },
  { id: "hybrid", label: "Hybrid", hint: "Graph + LanceDB vector recall" },
];

function parseTypedMetaValue(raw: string): string | number | boolean {
  const trimmed = raw.trim();
  if (trimmed === "true") return true;
  if (trimmed === "false") return false;
  if (trimmed !== "" && !Number.isNaN(Number(trimmed))) return Number(trimmed);
  return trimmed;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}

const STORAGE_ENGINE_KEY = "synirmos.ingest.engine";
const STORAGE_CTX_KEY = "synirmos.ingest.contextMode";
const STORAGE_CONSENT_KEY = "synirmos.ingest.consent";

function readStoredString(key: string, fallback: string): string {
  try {
    return window.sessionStorage.getItem(key) ?? fallback;
  } catch {
    return fallback;
  }
}

export function IngestionStudio({ state }: IngestionStudioProps) {
  const [tab, setTab] = useState<InputTab>("pdf");

  // Shared pipeline settings (persisted in sessionStorage so tab switches don't reset engine!)
  const [engine, setEngineState] = useState<string>(() => {
    const saved = readStoredString(STORAGE_ENGINE_KEY, "");
    if (saved && state.engines.some((e) => e.id === saved)) return saved;
    return state.engines[0]?.id ?? "demo";
  });
  const [contextMode, setContextModeState] = useState<ContextMode>(() => {
    const saved = readStoredString(STORAGE_CTX_KEY, "none");
    if (saved === "none" || saved === "structural" || saved === "graph" || saved === "hybrid") {
      return saved;
    }
    return "none";
  });
  const [consent, setConsentState] = useState<boolean>(
    () => readStoredString(STORAGE_CONSENT_KEY, "false") === "true",
  );

  function setEngine(next: string) {
    setEngineState(next);
    try {
      window.sessionStorage.setItem(STORAGE_ENGINE_KEY, next);
    } catch {
      /* ignore */
    }
  }

  function setContextMode(next: ContextMode) {
    setContextModeState(next);
    try {
      window.sessionStorage.setItem(STORAGE_CTX_KEY, next);
    } catch {
      /* ignore */
    }
  }

  function setConsent(next: boolean) {
    setConsentState(next);
    try {
      window.sessionStorage.setItem(STORAGE_CONSENT_KEY, next ? "true" : "false");
    } catch {
      /* ignore */
    }
  }
  const [metadata, setMetadata] = useState<Record<string, string | number | boolean>>({});
  const [metaKey, setMetaKey] = useState("");
  const [metaVal, setMetaVal] = useState("");

  // PDF upload state
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [pdfFile, setPdfFile] = useState<File | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [pdfKey, setPdfKey] = useState("");
  const [doclingUrl, setDoclingUrl] = useState(state.default_docling_url);
  const [maxPagesPerBatch, setMaxPagesPerBatch] = useState(10);
  const [runId, setRunId] = useState("");
  const [bypassDoclingCache, setBypassDoclingCache] = useState(false);
  const [doclingStatus, setDoclingStatus] = useState<{
    checked: boolean;
    available: boolean;
    url: string;
  } | null>(null);

  // Text / Markdown composer state
  const [docKey, setDocKey] = useState("");
  const [mediaType, setMediaType] = useState<"text/plain" | "text/markdown">("text/plain");
  const [text, setText] = useState("");
  const [replacingRev, setReplacingRev] = useState<string>("");

  // Large ontology slicing & AgenticLoopExtractor bounds
  const [sliceMaxClasses, setSliceMaxClasses] = useState<number>(18);
  const [sliceMaxPredicates, setSliceMaxPredicates] = useState<number>(6);
  const [maxToolSteps, setMaxToolSteps] = useState<number>(8);
  const [maxRepairs, setMaxRepairs] = useState<number>(2);
  const [lastAgentReport, setLastAgentReport] = useState<AgentLoopReportView | null>(null);

  const [toast, setToast] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const isLargeOntology = state.ontology_summary?.mode === "large";
  const isAgenticEngine = engine.startsWith("agentic:");

  const selectedEngine = useMemo(
    () => state.engines.find((e) => e.id === engine) ?? state.engines[0],
    [state.engines, engine],
  );
  const activeRevisions = useMemo(
    () => state.documents.filter((d) => !d.replaced_by && d.source_kind !== "pdf"),
    [state.documents],
  );

  const ingestMutation = useIngestText();
  const replaceMutation = useReplaceText();
  const checkDoclingMutation = useCheckDocling();
  const startPdfMutation = useStartPdfIngest();
  const saveOntologyMutation = useSaveOntology();
  const importOntologyPresetMutation = useImportOntologyPreset();
  const syncOntologyIndexMutation = useSyncOntologyIndex();
  const runsQuery = useIngestRuns(true);

  const isBusy =
    ingestMutation.isPending || replaceMutation.isPending || startPdfMutation.isPending;

  function addMetadataPair(e: React.FormEvent) {
    e.preventDefault();
    const k = metaKey.trim();
    const v = metaVal.trim();
    if (!k || !v) return;
    setMetadata((prev) => ({ ...prev, [k]: parseTypedMetaValue(v) }));
    setMetaKey("");
    setMetaVal("");
  }

  function removeMetadataKey(k: string) {
    setMetadata((prev) => {
      const next = { ...prev };
      delete next[k];
      return next;
    });
  }

  async function handleCheckDocling() {
    setToast(null);
    try {
      const res = await checkDoclingMutation.mutateAsync(doclingUrl.trim());
      setDoclingStatus({ checked: true, available: res.available, url: res.url });
    } catch (err) {
      setDoclingStatus({ checked: true, available: false, url: doclingUrl.trim() });
      setToast({
        kind: "err",
        text: err instanceof Error ? err.message : "Failed to reach Docling server",
      });
    }
  }

  function selectFile(file: File | null) {
    if (!file) return;
    setPdfFile(file);
    if (!pdfKey) {
      setPdfKey(file.name.replace(/\.pdf$/i, ""));
    }
    setToast(null);
  }

  async function handleStartPdf(e: React.FormEvent) {
    e.preventDefault();
    if (!pdfFile) {
      setToast({ kind: "err", text: "Choose a PDF file first." });
      return;
    }
    if (pdfFile.size > MAX_PDF_BYTES) {
      setToast({
        kind: "err",
        text: `PDF exceeds the 50 MiB streaming ceiling (${formatBytes(pdfFile.size)}).`,
      });
      return;
    }
    if (selectedEngine?.needs_consent && !consent) {
      setToast({
        kind: "err",
        text: "Confirm consent before sending passages to an external LLM provider.",
      });
      return;
    }
    setToast(null);
    try {
      const run = await startPdfMutation.mutateAsync({
        file: pdfFile,
        key: pdfKey.trim() || undefined,
        metadata: Object.keys(metadata).length > 0 ? metadata : null,
        doclingUrl: doclingUrl.trim() || state.default_docling_url,
        engine,
        providerId: selectedEngine?.provider_id ?? null,
        contextMode,
        consent,
        runId: runId.trim() || undefined,
        maxPagesPerBatch,
        bypassDoclingCache,
      });
      setToast({
        kind: "ok",
        text: `Started resumable PDF ingest run "${run.run_id}" (${pdfFile.name}).`,
      });
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Failed to start PDF ingestion";
      setToast({ kind: "err", text: message });
    }
  }

  async function handleSubmitText(e: React.FormEvent) {
    e.preventDefault();
    const trimmedKey = docKey.trim();
    const trimmedText = text.trim();
    if (!trimmedKey || !trimmedText) {
      setToast({ kind: "err", text: "Provide both a document key and text content." });
      return;
    }
    if (selectedEngine?.needs_consent && !consent) {
      setToast({
        kind: "err",
        text: "Confirm consent before sending passages to an external LLM provider.",
      });
      return;
    }
    setToast(null);
    const payload = {
      key: trimmedKey,
      text: trimmedText,
      media_type: mediaType,
      metadata: Object.keys(metadata).length > 0 ? metadata : null,
      engine,
      provider_id: selectedEngine?.provider_id ?? null,
      context_mode: contextMode,
      consent,
      ontology_slice_max_classes: sliceMaxClasses,
      ontology_slice_max_predicates: sliceMaxPredicates,
      ontology_search_mode: (state.ontology_index?.ready ? "hybrid" : "lexical") as
        | "hybrid"
        | "lexical",
      max_tool_steps: maxToolSteps,
      max_repairs: maxRepairs,
    };
    try {
      if (replacingRev) {
        const res = await replaceMutation.mutateAsync({ ...payload, replacing: replacingRev });
        setLastAgentReport(res.agent_report ?? null);
        setToast({
          kind: "ok",
          text: `Replaced "${res.document.key}" (${res.graph.entity_count} entities, ${res.graph.relation_count} relations in KB).`,
        });
        setReplacingRev("");
      } else {
        const res = await ingestMutation.mutateAsync(payload);
        setLastAgentReport(res.agent_report ?? null);
        setToast({
          kind: "ok",
          text: `Ingested "${res.document.key}" (${res.document.chunks} chunks; KB now has ${res.graph.entity_count} entities & ${res.graph.relation_count} relations).`,
        });
      }
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Ingestion failed";
      setToast({ kind: "err", text: message });
    }
  }

  function loadSampleIntoComposer(sample: SimpleSampleNote) {
    setDocKey(sample.key);
    setMediaType(sample.media_type);
    setText(sample.text);
    setMetadata({ ...(sample.metadata ?? {}) });
    if (sample.replaces_key) {
      const match = [...state.documents]
        .reverse()
        .find((d) => d.key === sample.replaces_key && !d.replaced_by);
      setReplacingRev(match?.revision_id ?? "");
    } else {
      setReplacingRev("");
    }
    setTab("text");
    setToast({ kind: "ok", text: `Loaded sample "${sample.title}" into composer.` });
  }

  async function quickIngestSample(sample: SimpleSampleNote) {
    setToast(null);
    try {
      // Auto-switch ontology preset if sample targets a different preset
      if (sample.preset && sample.preset !== state.preset && state.presets[sample.preset]) {
        const targetPreset = state.presets[sample.preset];
        if (targetPreset.source_kind === "file" || sample.preset.startsWith("plant_ontology")) {
          if (!state.preset.startsWith("plant_ontology")) {
            await importOntologyPresetMutation.mutateAsync(sample.preset);
          }
        } else {
          await saveOntologyMutation.mutateAsync({
            ontology: targetPreset.ontology,
            preset: sample.preset,
          });
        }
      }

      const replaceTarget = sample.replaces_key
        ? [...state.documents]
            .reverse()
            .find((d) => d.key === sample.replaces_key && !d.replaced_by)
        : undefined;

      const common = {
        key: sample.key,
        text: sample.text,
        media_type: sample.media_type,
        metadata: sample.metadata,
        engine,
        provider_id: selectedEngine?.provider_id ?? null,
        context_mode: contextMode,
        consent,
        ontology_slice_max_classes: sliceMaxClasses,
        ontology_slice_max_predicates: sliceMaxPredicates,
        ontology_search_mode: (state.ontology_index?.ready ? "hybrid" : "lexical") as
          | "hybrid"
          | "lexical",
        max_tool_steps: maxToolSteps,
        max_repairs: maxRepairs,
      };
      const res = replaceTarget
        ? await replaceMutation.mutateAsync({ ...common, replacing: replaceTarget.revision_id })
        : await ingestMutation.mutateAsync(common);

      setLastAgentReport(res.agent_report ?? null);
      setToast({
        kind: "ok",
        text: `${replaceTarget ? "Replaced" : "Ingested"} "${sample.title}" → KB now has ${res.graph.entity_count} entities & ${res.graph.relation_count} relations.`,
      });
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Sample ingestion failed";
      setToast({ kind: "err", text: message });
    }
  }

  function handleStartReplaceFromLibrary(doc: SimpleDocumentRecord) {
    setDocKey(doc.key);
    setMediaType(doc.source_kind === "markdown" ? "text/markdown" : "text/plain");
    setReplacingRev(doc.revision_id);
    setMetadata({ ...(doc.metadata ?? {}) });
    setTab("text");
    setToast({
      kind: "ok",
      text: `Ready to replace revision ${doc.revision_id} for "${doc.key}". Paste updated text below.`,
    });
  }

  function handleUseRunForResume(run: PdfIngestRunView) {
    setRunId(run.run_id);
    if (run.key) setPdfKey(run.key);
    setTab("pdf");
    setToast({
      kind: "ok",
      text: `Loaded run_id "${run.run_id}" — select the same PDF file and click Start to resume from checkpoints.`,
    });
  }

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6 pb-16">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="rounded-md bg-indigo-500/15 px-2 py-0.5 text-xs font-semibold text-indigo-300 ring-1 ring-inset ring-indigo-500/30">
              Step 2
            </span>
            <h1 className="text-xl font-semibold tracking-tight text-white">Ingest & Sources</h1>
          </div>
          <p className="mt-1 text-sm text-slate-400">
            Stream multi-page PDFs (up to 50 MiB) via Docling with page batching & durable resume,
            compose or replace Markdown/text notes, or load built-in samples.
          </p>
        </div>

        <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5">
          <button
            type="button"
            onClick={() => setTab("pdf")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition",
              tab === "pdf"
                ? "bg-indigo-600/25 text-indigo-200"
                : "text-slate-400 hover:text-slate-200",
            )}
          >
            <FileUp className="h-3.5 w-3.5" />
            PDF (Docling)
          </button>
          <button
            type="button"
            onClick={() => setTab("text")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition",
              tab === "text"
                ? "bg-indigo-600/25 text-indigo-200"
                : "text-slate-400 hover:text-slate-200",
            )}
          >
            <FileText className="h-3.5 w-3.5" />
            Text & Markdown
          </button>
          <button
            type="button"
            onClick={() => setTab("samples")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition",
              tab === "samples"
                ? "bg-indigo-600/25 text-indigo-200"
                : "text-slate-400 hover:text-slate-200",
            )}
          >
            <BookOpen className="h-3.5 w-3.5" />
            Quick Samples ({state.samples.length})
          </button>
        </div>
      </div>

      {/* Shared Pipeline Settings Card */}
      <section
        aria-label="Extraction pipeline settings"
        className="rounded-xl border border-slate-800 bg-slate-900/60 p-4"
      >
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          {/* Extractor engine */}
          <label className="flex flex-col gap-1.5 text-xs text-slate-300">
            <span className="inline-flex items-center gap-1.5 font-medium text-slate-200">
              <Cpu className="h-3.5 w-3.5 text-indigo-400" />
              Extractor Engine
            </span>
            <select
              value={engine}
              onChange={(e) => {
                setEngine(e.target.value);
                setConsent(false);
              }}
              aria-label="Extractor engine"
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
            >
              {state.engines.map((choice) => (
                <option key={choice.id} value={choice.id}>
                  {choice.label}
                </option>
              ))}
            </select>
            {selectedEngine?.needs_consent && (
              <label className="mt-1 inline-flex cursor-pointer items-center gap-2 text-[11px] text-amber-300">
                <input
                  type="checkbox"
                  checked={consent}
                  onChange={(e) => setConsent(e.target.checked)}
                  className="rounded border-amber-500/50 bg-slate-950 accent-amber-500"
                />
                I consent to sending passages to this external LLM provider
              </label>
            )}
          </label>

          {/* Context mode */}
          <div className="flex flex-col gap-1.5 text-xs">
            <span className="inline-flex items-center gap-1.5 font-medium text-slate-200">
              <Sparkles className="h-3.5 w-3.5 text-cyan-400" />
              Prior Context Mode
            </span>
            <div className="grid grid-cols-4 gap-1 rounded-lg border border-slate-800 bg-slate-950 p-1">
              {CONTEXT_MODES.map((m) => (
                <button
                  key={m.id}
                  type="button"
                  title={m.hint}
                  onClick={() => setContextMode(m.id)}
                  className={cn(
                    "rounded-md py-1.5 text-[11px] font-medium transition",
                    contextMode === m.id
                      ? "bg-indigo-600/25 text-indigo-200"
                      : "text-slate-400 hover:text-slate-200",
                  )}
                >
                  {m.label}
                </button>
              ))}
            </div>
            <span className="text-[11px] text-slate-400">
              {CONTEXT_MODES.find((m) => m.id === contextMode)?.hint}
            </span>
          </div>

          {/* Metadata key=value tags */}
          <div className="flex flex-col gap-1.5 text-xs">
            <span className="inline-flex items-center gap-1.5 font-medium text-slate-200">
              <Tag className="h-3.5 w-3.5 text-emerald-400" />
              Document Metadata Tags
            </span>
            <form onSubmit={addMetadataPair} className="flex gap-1.5">
              <input
                type="text"
                value={metaKey}
                onChange={(e) => setMetaKey(e.target.value)}
                placeholder="key (e.g. project)"
                aria-label="Metadata key"
                className="w-1/2 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
              <input
                type="text"
                value={metaVal}
                onChange={(e) => setMetaVal(e.target.value)}
                placeholder="value (e.g. Apollo)"
                aria-label="Metadata value"
                className="w-1/2 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
              <button
                type="submit"
                aria-label="Add metadata tag"
                className="rounded-lg border border-slate-700 bg-slate-800 px-2 text-slate-200 hover:bg-slate-700"
              >
                <Plus className="h-3.5 w-3.5" />
              </button>
            </form>
            {Object.keys(metadata).length > 0 && (
              <div className="flex flex-wrap gap-1.5 pt-0.5">
                {Object.entries(metadata).map(([k, v]) => (
                  <span
                    key={k}
                    className="inline-flex items-center gap-1 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-200"
                  >
                    {k}={String(v)}
                    <button
                      type="button"
                      onClick={() => removeMetadataKey(k)}
                      aria-label={`Remove metadata ${k}`}
                      className="text-emerald-300/70 hover:text-white"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* Large Ontology Slicing & Agentic Loop Controls */}
        {(isLargeOntology || isAgenticEngine) && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-slate-800/80 pt-3 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded bg-violet-500/20 px-2 py-0.5 text-[11px] font-semibold text-violet-200">
                Large Ontology Slicing
              </span>
              <span className="text-[11px] text-slate-400">
                TBox:{" "}
                <strong
                  className={
                    state.ontology_index?.ready ? "text-emerald-300" : "text-amber-300"
                  }
                >
                  {state.ontology_index?.ready
                    ? `Indexed (${state.ontology_index.total_terms.toLocaleString()} terms)`
                    : "Not indexed"}
                </strong>
              </span>
              {!state.ontology_index?.ready && state.ontology_index?.rag_available && (
                <button
                  type="button"
                  disabled={syncOntologyIndexMutation.isPending}
                  onClick={() => void syncOntologyIndexMutation.mutateAsync({})}
                  className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-40"
                >
                  {syncOntologyIndexMutation.isPending ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <RefreshCw className="h-3 w-3" />
                  )}
                  Build TBox Index
                </button>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-300">
              <label className="inline-flex items-center gap-1.5">
                Slice classes
                <input
                  type="number"
                  min={4}
                  max={60}
                  value={sliceMaxClasses}
                  onChange={(e) =>
                    setSliceMaxClasses(Math.max(4, Math.min(60, Number(e.target.value) || 18)))
                  }
                  aria-label="Ontology slice max classes"
                  className="w-14 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-center font-mono text-indigo-200"
                />
              </label>
              <label className="inline-flex items-center gap-1.5">
                Predicates
                <input
                  type="number"
                  min={1}
                  max={32}
                  value={sliceMaxPredicates}
                  onChange={(e) =>
                    setSliceMaxPredicates(Math.max(1, Math.min(32, Number(e.target.value) || 6)))
                  }
                  aria-label="Ontology slice max predicates"
                  className="w-12 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-center font-mono text-indigo-200"
                />
              </label>
              {isAgenticEngine && (
                <>
                  <label className="inline-flex items-center gap-1.5">
                    Max tool steps
                    <input
                      type="number"
                      min={1}
                      max={20}
                      value={maxToolSteps}
                      onChange={(e) =>
                        setMaxToolSteps(Math.max(1, Math.min(20, Number(e.target.value) || 8)))
                      }
                      aria-label="Agentic max tool steps"
                      className="w-12 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-center font-mono text-violet-200"
                    />
                  </label>
                  <label className="inline-flex items-center gap-1.5">
                    Max repairs
                    <input
                      type="number"
                      min={0}
                      max={5}
                      value={maxRepairs}
                      onChange={(e) =>
                        setMaxRepairs(Math.max(0, Math.min(5, Number(e.target.value) || 2)))
                      }
                      aria-label="Agentic max repairs"
                      className="w-12 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-center font-mono text-violet-200"
                    />
                  </label>
                </>
              )}
            </div>
          </div>
        )}
      </section>

      {lastAgentReport && (
        <section
          aria-label="Agentic loop extraction report"
          className="rounded-xl border border-violet-500/35 bg-violet-500/5 p-3.5 text-xs"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold text-violet-200">
                Agentic Loop Report
              </span>
              <span className="rounded bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-slate-200">
                attempts={lastAgentReport.attempts} · repairs={lastAgentReport.repairs} · tools=
                {lastAgentReport.tool_steps}
              </span>
              <span className="rounded bg-slate-900 px-2 py-0.5 font-mono text-[11px] text-indigo-200">
                prompt={lastAgentReport.prompt_chars.toLocaleString()} chars
              </span>
              <span className="text-[11px] text-slate-400">
                exposed: {lastAgentReport.tbox_exposed_count} TBox ·{" "}
                {lastAgentReport.abox_exposed_count} ABox
              </span>
            </div>
            <button
              type="button"
              onClick={() => setLastAgentReport(null)}
              className="text-[11px] text-slate-400 hover:text-white"
            >
              Dismiss
            </button>
          </div>
          {lastAgentReport.link_suggestions.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {lastAgentReport.link_suggestions.map((ls) => (
                <span
                  key={`${ls.mention_key}-${ls.status}`}
                  className={cn(
                    "rounded-md border px-2 py-0.5 text-[11px]",
                    ls.status === "ambiguous"
                      ? "border-amber-500/40 bg-amber-500/10 text-amber-200"
                      : "border-emerald-500/40 bg-emerald-500/10 text-emerald-200",
                  )}
                >
                  {ls.mention_name} ({ls.status} · {ls.candidates.length} candidate
                  {ls.candidates.length === 1 ? "" : "s"})
                </span>
              ))}
            </div>
          )}
        </section>
      )}

      {/* Stale backend process warning when /api/simple/ingest-runs returns 404 */}
      {runsQuery.error instanceof ApiError && runsQuery.error.status === 404 && (
        <div
          role="alert"
          className="flex items-center gap-2 rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200"
        >
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>
            The running <code className="text-amber-100">kg-onto-studio-full</code> backend does not
            have the UI-2 async PDF routes loaded yet. Restart the backend server, then reload this
            page.
          </span>
        </div>
      )}

      {/* Toast banner */}
      {toast && (
        <div
          role={toast.kind === "err" ? "alert" : "status"}
          className={cn(
            "flex items-center justify-between gap-2 rounded-xl border px-4 py-2.5 text-xs",
            toast.kind === "ok"
              ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
              : "border-rose-500/40 bg-rose-500/10 text-rose-200",
          )}
        >
          <span className="inline-flex items-center gap-2 font-medium">
            {toast.kind === "ok" ? (
              <CheckCircle2 className="h-4 w-4 shrink-0" />
            ) : (
              <AlertCircle className="h-4 w-4 shrink-0" />
            )}
            {toast.text}
          </span>
          <button
            type="button"
            onClick={() => setToast(null)}
            className="rounded p-0.5 opacity-70 hover:opacity-100"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Active Input Tab */}
      {tab === "pdf" && (
        <form
          onSubmit={handleStartPdf}
          className="rounded-xl border border-slate-800 bg-slate-900/60 p-5"
        >
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-white">
                Stream Multi-Page PDF via Docling
              </h2>
              <p className="text-xs text-slate-400">
                Raw multipart upload (up to 50 MiB, zero base64 bloat) with deterministic page
                batching and crash-safe resume checkpoints.
              </p>
            </div>
            <div className="flex items-center gap-2">
              {doclingStatus && (
                <span
                  className={cn(
                    "rounded-full border px-2.5 py-0.5 text-[11px] font-medium",
                    doclingStatus.available
                      ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                      : "border-rose-500/40 bg-rose-500/10 text-rose-300",
                  )}
                >
                  {doclingStatus.available ? "Docling online" : "Docling unreachable"}
                </span>
              )}
              <button
                type="button"
                onClick={handleCheckDocling}
                disabled={checkDoclingMutation.isPending}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-40"
              >
                <Server className="h-3.5 w-3.5" />
                {checkDoclingMutation.isPending ? "Checking..." : "Check Docling"}
              </button>
            </div>
          </div>

          {/* Drag-and-drop dropzone */}
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setIsDragging(true);
            }}
            onDragLeave={() => setIsDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setIsDragging(false);
              const dropped = e.dataTransfer.files?.[0] ?? null;
              selectFile(dropped);
            }}
            onClick={() => fileInputRef.current?.click()}
            className={cn(
              "flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 py-8 text-center transition",
              isDragging
                ? "border-indigo-400 bg-indigo-500/15"
                : pdfFile
                  ? "border-emerald-500/50 bg-emerald-500/5"
                  : "border-slate-700 bg-slate-950/60 hover:border-slate-600 hover:bg-slate-950",
            )}
          >
            <input
              ref={fileInputRef}
              type="file"
              accept="application/pdf,.pdf"
              aria-label="Select PDF file"
              className="hidden"
              onChange={(e) => selectFile(e.target.files?.[0] ?? null)}
            />
            <FileUp
              className={cn(
                "h-8 w-8",
                pdfFile ? "text-emerald-400" : "text-slate-500",
              )}
            />
            {pdfFile ? (
              <div className="mt-2">
                <p className="text-sm font-semibold text-white">{pdfFile.name}</p>
                <p className="mt-0.5 text-xs text-slate-400">
                  {formatBytes(pdfFile.size)} · click or drop another file to replace
                </p>
              </div>
            ) : (
              <div className="mt-2">
                <p className="text-sm font-medium text-slate-200">
                  Drop a PDF here, or click to browse
                </p>
                <p className="mt-0.5 text-xs text-slate-500">
                  Supports multi-page documents up to 50 MiB
                </p>
              </div>
            )}
          </div>

          <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-4">
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Document Key (optional)
              <input
                type="text"
                value={pdfKey}
                onChange={(e) => setPdfKey(e.target.value)}
                placeholder="Defaults to filename"
                aria-label="PDF document key"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Docling Serve URL
              <input
                type="url"
                value={doclingUrl}
                onChange={(e) => setDoclingUrl(e.target.value)}
                aria-label="Docling URL"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Pages per Batch ({maxPagesPerBatch})
              <input
                type="number"
                min={1}
                max={100}
                value={maxPagesPerBatch}
                onChange={(e) => setMaxPagesPerBatch(Math.max(1, Math.min(100, Number(e.target.value) || 10)))}
                aria-label="Pages per batch"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Run ID (blank = new, set = resume)
              <input
                type="text"
                value={runId}
                onChange={(e) => setRunId(e.target.value)}
                placeholder="Auto-generated"
                aria-label="Resumable run ID"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </label>
          </div>

          <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
            <div className="text-[11px] text-slate-400">
              <span>
                Active ontology: <strong className="text-slate-200">{state.preset}</strong> ·
                Engine: <strong className="text-slate-200">{selectedEngine?.label ?? engine}</strong>
              </span>
              {engine === "demo" && (
                <p className="mt-0.5 text-amber-300/90">
                  Tip: Built-in pattern extractor only matches simple demo sentences (e.g. “X
                  depends on Y”). Select an LLM (JERE) or GLiNER engine above for real PDFs.
                </p>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-400 hover:text-slate-200">
                <input
                  type="checkbox"
                  checked={bypassDoclingCache}
                  onChange={(e) => setBypassDoclingCache(e.target.checked)}
                  className="rounded border-slate-700 bg-slate-950 accent-indigo-500"
                />
                Force re-convert (bypass cache)
              </label>
              {runId && (
                <button
                  type="button"
                  onClick={() => setRunId("")}
                  className="text-xs text-slate-400 hover:text-slate-200"
                >
                  Clear run ID
                </button>
              )}
              <button
                type="submit"
                disabled={!pdfFile || isBusy}
                className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-40"
              >
                {startPdfMutation.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <FileUp className="h-3.5 w-3.5" />
                )}
                {runId ? `Resume PDF Run (${runId})` : "Start Resumable PDF Ingest"}
              </button>
            </div>
          </div>
        </form>
      )}

      {tab === "text" && (
        <form
          onSubmit={handleSubmitText}
          className="rounded-xl border border-slate-800 bg-slate-900/60 p-5"
        >
          <div className="mb-4 grid grid-cols-1 gap-3 md:grid-cols-3">
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Document Key
              <input
                type="text"
                value={docKey}
                onChange={(e) => setDocKey(e.target.value)}
                placeholder="e.g. architecture-guide"
                aria-label="Text document key"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </label>

            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Format
              <select
                value={mediaType}
                onChange={(e) => setMediaType(e.target.value as "text/plain" | "text/markdown")}
                aria-label="Document format"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              >
                <option value="text/plain">Plain Text (text/plain)</option>
                <option value="text/markdown">Markdown (text/markdown)</option>
              </select>
            </label>

            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Replace Existing Revision (optional)
              <select
                value={replacingRev}
                onChange={(e) => {
                  setReplacingRev(e.target.value);
                  const found = activeRevisions.find((r) => r.revision_id === e.target.value);
                  if (found) setDocKey(found.key);
                }}
                aria-label="Replace existing revision"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">New document (ingest_text)</option>
                {activeRevisions.map((doc) => (
                  <option key={doc.revision_id} value={doc.revision_id}>
                    Replace: {doc.key} ({doc.revision_id.slice(0, 18)}…)
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="mb-1 flex items-center justify-between text-xs text-slate-400">
            <label htmlFor="compose-text">Document Content</label>
            <span className={cn(text.length > MAX_TEXT_CHARS && "text-rose-400")}>
              {text.length.toLocaleString()} / {MAX_TEXT_CHARS.toLocaleString()} chars
            </span>
          </div>
          <textarea
            id="compose-text"
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={8}
            placeholder="Paste plain text or Markdown (e.g. Gateway depends on Vault for secret rotation.)"
            className="w-full rounded-xl border border-slate-700 bg-slate-950 p-3 text-xs leading-relaxed text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
          />

          <div className="mt-4 flex items-center justify-end gap-2">
            {replacingRev && (
              <button
                type="button"
                onClick={() => setReplacingRev("")}
                className="rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-300 hover:bg-slate-800"
              >
                Cancel Replace
              </button>
            )}
            <button
              type="submit"
              disabled={!docKey.trim() || !text.trim() || text.length > MAX_TEXT_CHARS || isBusy}
              className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {ingestMutation.isPending || replaceMutation.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : replacingRev ? (
                <RefreshCw className="h-3.5 w-3.5" />
              ) : (
                <Plus className="h-3.5 w-3.5" />
              )}
              {replacingRev ? "Replace Revision" : "Ingest Document"}
            </button>
          </div>
        </form>
      )}

      {tab === "samples" && (
        <section
          aria-label="Quick sample documents"
          className="grid grid-cols-1 gap-3 md:grid-cols-2"
        >
          {state.samples.map((sample) => {
            const presetMatch = sample.preset === state.preset;
            return (
              <div
                key={sample.id}
                className="flex flex-col justify-between rounded-xl border border-slate-800 bg-slate-900/60 p-4"
              >
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <h3 className="text-sm font-semibold text-slate-100">{sample.title}</h3>
                    <span
                      className={cn(
                        "shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium",
                        presetMatch
                          ? "bg-emerald-500/15 text-emerald-300"
                          : "bg-slate-800 text-slate-300",
                      )}
                    >
                      preset: {sample.preset}
                    </span>
                  </div>
                  <p className="mt-1.5 line-clamp-2 text-xs text-slate-400">{sample.text}</p>
                  <div className="mt-2 flex flex-wrap gap-1.5 text-[10px]">
                    <span className="rounded bg-slate-950 px-1.5 py-0.5 text-slate-400">
                      key={sample.key}
                    </span>
                    {Object.entries(sample.metadata ?? {}).map(([k, v]) => (
                      <span
                        key={k}
                        className="rounded border border-slate-800 bg-slate-950 px-1.5 py-0.5 text-slate-300"
                      >
                        {k}={String(v)}
                      </span>
                    ))}
                    {sample.replaces_key && (
                      <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-300">
                        replaces {sample.replaces_key}
                      </span>
                    )}
                  </div>
                </div>

                <div className="mt-3.5 flex items-center justify-end gap-2 border-t border-slate-800/80 pt-3">
                  <button
                    type="button"
                    onClick={() => loadSampleIntoComposer(sample)}
                    className="rounded-lg border border-slate-700 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-800 hover:text-white"
                  >
                    Load in Composer
                  </button>
                  <button
                    type="button"
                    disabled={isBusy || saveOntologyMutation.isPending}
                    onClick={() => quickIngestSample(sample)}
                    className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-40"
                  >
                    <Sparkles className="h-3 w-3" />
                    Quick Ingest
                  </button>
                </div>
              </div>
            );
          })}
        </section>
      )}

      {/* Resumable PDF runs & checkpoints */}
      <PdfRunsPanel
        runs={runsQuery.data?.runs ?? []}
        isFetching={runsQuery.isFetching}
        onRefresh={() => void runsQuery.refetch()}
        onUseRunIdForResume={handleUseRunForResume}
      />

      {/* Ingested documents library */}
      <DocumentsLibrary
        documents={state.documents}
        onStartReplace={handleStartReplaceFromLibrary}
      />
    </div>
  );
}
