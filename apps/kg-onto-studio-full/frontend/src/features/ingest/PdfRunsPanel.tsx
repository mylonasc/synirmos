import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Loader2,
  Play,
  RefreshCw,
  Square,
  XCircle,
} from "lucide-react";
import type { PdfIngestRunView } from "../../api/types";
import { useCancelIngestRun } from "../../api/queries";
import { cn } from "../../lib/utils";

interface PdfRunsPanelProps {
  runs: PdfIngestRunView[];
  isFetching: boolean;
  onRefresh: () => void;
  onUseRunIdForResume: (run: PdfIngestRunView) => void;
}

function isPartialConversion(run: PdfIngestRunView): boolean {
  return Boolean(
    run.partial_conversion ||
      (run.conversion_error_count ?? 0) > 0 ||
      run.diagnostics?.includes("docling-partial-conversion"),
  );
}

function statusMeta(run: PdfIngestRunView) {
  if (run.status === "completed" && isPartialConversion(run)) {
    return {
      label: "Partial Conversion",
      tone: "border-amber-500/50 bg-amber-500/15 text-amber-200",
      icon: AlertTriangle,
    };
  }
  switch (run.status) {
    case "completed":
      return {
        label: "Completed",
        tone: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
        icon: CheckCircle2,
      };
    case "failed":
      return {
        label: "Failed",
        tone: "border-rose-500/40 bg-rose-500/10 text-rose-300",
        icon: AlertCircle,
      };
    case "cancelled":
      return {
        label: "Cancelled",
        tone: "border-amber-500/40 bg-amber-500/10 text-amber-300",
        icon: XCircle,
      };
    default:
      return {
        label: run.status.charAt(0).toUpperCase() + run.status.slice(1),
        tone: "border-indigo-500/40 bg-indigo-500/15 text-indigo-200",
        icon: Loader2,
      };
  }
}

export function PdfRunsPanel({
  runs,
  isFetching,
  onRefresh,
  onUseRunIdForResume,
}: PdfRunsPanelProps) {
  const cancelMutation = useCancelIngestRun();

  if (runs.length === 0) {
    return null;
  }

  return (
    <section
      aria-label="Resumable PDF ingest runs"
      className="rounded-xl border border-slate-800 bg-slate-900/60 p-4"
    >
      <div className="mb-3 flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            Resumable PDF Runs & Checkpoints ({runs.length})
          </h2>
          <p className="text-xs text-slate-400">
            Durable checkpoints under <code className="text-slate-300">.ingest-checkpoints/</code>{" "}
            let failed or cancelled runs resume without re-running Docling or cached passages.
          </p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-700"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", isFetching && "animate-spin")} />
          Refresh
        </button>
      </div>

      <div className="flex flex-col gap-2.5">
        {runs.map((run) => {
          const meta = statusMeta(run);
          const partial = isPartialConversion(run);
          const Icon = meta.icon;
          const p = run.progress;
          const pct =
            p.total_batches > 0
              ? Math.min(100, Math.round((p.completed_batches / p.total_batches) * 100))
              : run.status === "completed"
                ? 100
                : 12;

          return (
            <div
              key={run.run_id}
              className="rounded-lg border border-slate-800 bg-slate-950/70 p-3"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={cn(
                      "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium",
                      meta.tone,
                    )}
                  >
                    <Icon className={cn("h-3 w-3", run.active && "animate-spin")} />
                    {meta.label}
                  </span>
                  <span className="text-sm font-semibold text-slate-100">
                    {run.key || run.filename || run.run_id}
                  </span>
                  <code className="rounded bg-slate-900 px-1.5 py-0.5 text-[11px] text-slate-400">
                    {run.run_id}
                  </code>
                  {(run.extraction_config?.label || run.engine) && (
                    <span className="rounded border border-indigo-500/30 bg-indigo-500/10 px-1.5 py-0.5 text-[10px] font-medium text-indigo-200">
                      {run.extraction_config?.label || run.engine}
                    </span>
                  )}
                  {run.extraction_config?.context_mode && (
                    <span className="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300">
                      ctx: {run.extraction_config.context_mode}
                    </span>
                  )}
                  {(run.ontology_preset ||
                    typeof run.extraction_config?.ontology_classes === "number") && (
                    <span className="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300">
                      ontology:{" "}
                      {run.ontology_preset ??
                        `${run.extraction_config?.ontology_classes ?? 0}C/${run.extraction_config?.ontology_relations ?? 0}R`}
                    </span>
                  )}
                  {p.conversion_reused && (
                    <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 text-[10px] font-medium text-cyan-300">
                      Conversion reused
                    </span>
                  )}
                  {p.cached_passages > 0 && (
                    <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
                      {p.cached_passages} cached passages
                    </span>
                  )}
                </div>

                <div className="flex items-center gap-2">
                  {run.can_cancel && (
                    <button
                      type="button"
                      disabled={cancelMutation.isPending}
                      onClick={() => cancelMutation.mutate(run.run_id)}
                      className="inline-flex items-center gap-1 rounded-md border border-rose-500/40 bg-rose-500/10 px-2.5 py-1 text-xs font-medium text-rose-200 hover:bg-rose-500/20 disabled:opacity-40"
                    >
                      <Square className="h-3 w-3" />
                      Cancel
                    </button>
                  )}
                  {run.can_resume && (
                    <button
                      type="button"
                      onClick={() => onUseRunIdForResume(run)}
                      className="inline-flex items-center gap-1 rounded-md border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1 text-xs font-medium text-indigo-200 hover:bg-indigo-500/25"
                    >
                      <Play className="h-3 w-3" />
                      Load Run ID to Resume
                    </button>
                  )}
                </div>
              </div>

              {/* Progress bar */}
              <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                <div
                  className={cn(
                    "h-full transition-all duration-300",
                    run.status === "completed" && partial
                      ? "bg-amber-500"
                      : run.status === "completed"
                        ? "bg-emerald-500"
                        : run.status === "failed"
                          ? "bg-rose-500"
                          : run.status === "cancelled"
                            ? "bg-amber-500"
                            : "bg-indigo-500",
                  )}
                  style={{ width: `${pct}%` }}
                />
              </div>

              <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-400">
                <span>
                  Stage: <strong className="text-slate-200">{run.stage}</strong>
                </span>
                <span>
                  Batches:{" "}
                  <strong className="text-slate-200">
                    {p.completed_batches}/{p.total_batches || "?"}
                  </strong>
                </span>
                <span>
                  Passages:{" "}
                  <strong className="text-slate-200">
                    {p.completed_passages}/{p.total_passages || p.passages || "?"}
                  </strong>
                </span>
                <span>
                  Graph records: <strong className="text-slate-200">{p.entities}</strong> nodes ·{" "}
                  <strong className="text-slate-200">{p.relationships}</strong> edges
                  {typeof run.domain_entities_added === "number" && (
                    <>
                      {" "}
                      (<strong className="text-indigo-300">+{run.domain_entities_added}</strong>{" "}
                      domain entities,{" "}
                      <strong className="text-indigo-300">+{run.domain_relations_added ?? 0}</strong>{" "}
                      domain relations)
                    </>
                  )}
                </span>
                {p.elapsed_ms > 0 && <span>{(p.elapsed_ms / 1000).toFixed(2)}s</span>}
              </div>

              {run.status === "completed" &&
                run.engine !== "none" &&
                run.domain_entities_added === 0 && (
                  <div
                    role="status"
                    className="mt-2 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3 py-1.5 text-[11px] text-amber-200"
                  >
                    0 domain entities matched the active ontology (
                    <strong>{run.ontology_preset ?? "custom"}</strong>) using engine{" "}
                    <strong>{run.engine ?? "demo"}</strong>. Only structural sections/passages were
                    stored — pick an LLM (JERE) or GLiNER engine and apply a matching ontology in
                    Step 1 to extract domain entities.
                  </div>
                )}

              {partial && (
                <div
                  role="alert"
                  className="mt-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
                >
                  <p className="font-semibold text-amber-300">
                    Docling reported a partial conversion
                    {(run.conversion_error_count ?? 0) > 0
                      ? ` (${run.conversion_error_count} error${run.conversion_error_count === 1 ? "" : "s"})`
                      : ""}
                    — some pages were skipped.
                  </p>
                  {run.conversion_errors && run.conversion_errors.length > 0 && (
                    <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-amber-100/90">
                      {run.conversion_errors.slice(0, 3).map((msg, idx) => (
                        <li key={idx} className="break-words">
                          {msg.length > 220 ? `${msg.slice(0, 220)}…` : msg}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}

              {run.error && <p className="mt-1.5 text-xs text-rose-300">{run.error}</p>}
            </div>
          );
        })}
      </div>
    </section>
  );
}
