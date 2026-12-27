import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Database,
  Loader2,
  RefreshCw,
  Trash2,
} from "lucide-react";
import type {
  OntologyIndexStatus,
  PruneIndexesResponse,
  SimpleIndexStatus,
  SyncIndexResponse,
} from "../../api/types";
import { usePruneIndexes, useSyncIndex, useSyncOntologyIndex } from "../../api/queries";
import { cn, formatBytes } from "../../lib/utils";

interface IndexSyncPanelProps {
  index: SimpleIndexStatus;
  ontologyIndex?: OntologyIndexStatus;
  isLargeOntology?: boolean;
}

export function IndexSyncPanel({
  index,
  ontologyIndex,
  isLargeOntology = false,
}: IndexSyncPanelProps) {
  const syncMutation = useSyncIndex();
  const syncTboxMutation = useSyncOntologyIndex();
  const pruneMutation = usePruneIndexes();
  const [lastSync, setLastSync] = useState<SyncIndexResponse | null>(null);
  const [lastPrune, setLastPrune] = useState<PruneIndexesResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function handleSync(forceRebuild: boolean) {
    setError(null);
    setLastPrune(null);
    try {
      const res = await syncMutation.mutateAsync({
        force_rebuild: forceRebuild,
        retire_previous: true,
      });
      setLastSync(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Index sync failed");
    }
  }

  async function handlePrune() {
    setError(null);
    try {
      const res = await pruneMutation.mutateAsync();
      setLastPrune(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to prune retired index generations");
    }
  }

  const busy = syncMutation.isPending || pruneMutation.isPending || syncTboxMutation.isPending;

  const statusTone = !index.rag_available
    ? "border-slate-700 bg-slate-900/60 text-slate-300"
    : index.ready
      ? "border-emerald-500/35 bg-emerald-500/10 text-emerald-200"
      : index.stale
        ? "border-amber-500/35 bg-amber-500/10 text-amber-200"
        : "border-indigo-500/35 bg-indigo-500/10 text-indigo-200";

  const statusLabel = !index.rag_available
    ? "LanceDB unavailable (graph mode only)"
    : index.ready
      ? `Synced · commit ${index.indexed_commit ?? "?"}`
      : index.stale
        ? `Stale · indexed c${index.indexed_commit ?? "?"} vs graph c${index.graph_commit ?? "?"}`
        : `Not indexed yet (${index.reason})`;

  return (
    <section
      aria-label="Hybrid index status and sync controls"
      className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-100">
            <Database className="h-4 w-4 text-indigo-400" />
            LanceDB Hybrid Index
          </div>
          <span
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium",
              statusTone,
            )}
          >
            {index.ready ? (
              <CheckCircle2 className="h-3 w-3" />
            ) : (
              <AlertTriangle className="h-3 w-3" />
            )}
            {statusLabel}
          </span>
          {index.generation_id && (
            <code className="rounded bg-slate-950 px-1.5 py-0.5 text-[10px] text-slate-400">
              gen: {index.generation_id.slice(0, 18)}
            </code>
          )}
          {(isLargeOntology || ontologyIndex?.ready) && ontologyIndex && (
            <span
              className={cn(
                "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium",
                ontologyIndex.ready
                  ? "border-violet-500/40 bg-violet-500/10 text-violet-200"
                  : "border-amber-500/35 bg-amber-500/10 text-amber-200",
              )}
            >
              TBox:{" "}
              {ontologyIndex.ready
                ? `${ontologyIndex.total_terms.toLocaleString()} terms`
                : "unindexed"}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {(isLargeOntology || ontologyIndex?.ready) && ontologyIndex?.rag_available && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void syncTboxMutation.mutateAsync({})}
              className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/40 bg-violet-600/20 px-2.5 py-1.5 text-xs font-medium text-violet-100 hover:bg-violet-600/30 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {syncTboxMutation.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RefreshCw className="h-3.5 w-3.5" />
              )}
              Sync TBox
            </button>
          )}
          <button
            type="button"
            disabled={!index.rag_available || busy}
            onClick={() => void handleSync(false)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {syncMutation.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" />
            )}
            Sync Index
          </button>
          <button
            type="button"
            disabled={!index.rag_available || busy}
            onClick={() => void handleSync(true)}
            title="Rebuild a fresh sealed LanceDB generation from scratch"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Force Rebuild
          </button>
          <button
            type="button"
            disabled={!index.rag_available || busy}
            onClick={() => void handlePrune()}
            title="Reclaim disk space from retired LanceDB index generations"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-300 hover:border-rose-500/40 hover:text-rose-200 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {pruneMutation.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Trash2 className="h-3.5 w-3.5" />
            )}
            Prune Retired
          </button>
        </div>
      </div>

      {lastSync && (
        <div
          role="status"
          className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-[11px] text-emerald-200"
        >
          <span className="font-semibold">Sync ({lastSync.mode}) complete:</span>
          <span>embedded {lastSync.embedded}</span>
          <span>reused {lastSync.reused}</span>
          <span>removed {lastSync.removed}</span>
          <span>total rows {lastSync.total}</span>
          {lastSync.reason && <span className="text-emerald-300/80">({lastSync.reason})</span>}
        </div>
      )}

      {lastPrune && (
        <div
          role="status"
          className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-1.5 text-[11px] text-cyan-200"
        >
          <span className="font-semibold">Prune complete:</span>
          <span>{lastPrune.pruned_generations.length} retired generation(s) removed</span>
          <span>reclaimed {formatBytes(lastPrune.reclaimed_bytes)}</span>
          {lastPrune.orphaned_temp_dirs > 0 && (
            <span>{lastPrune.orphaned_temp_dirs} temp dir(s) cleaned</span>
          )}
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="mt-2.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs text-rose-200"
        >
          {error}
        </div>
      )}
    </section>
  );
}
