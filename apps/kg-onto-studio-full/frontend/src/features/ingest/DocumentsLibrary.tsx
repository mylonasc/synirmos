import { useMemo, useState } from "react";
import { Eye, FileCode2, FileText, FileType2, RefreshCw, Search, X } from "lucide-react";
import type { SimpleDocumentRecord } from "../../api/types";
import { useSourceDocument } from "../../api/queries";
import { cn } from "../../lib/utils";

interface DocumentsLibraryProps {
  documents: SimpleDocumentRecord[];
  onStartReplace: (doc: SimpleDocumentRecord) => void;
}

function kindBadge(kind: SimpleDocumentRecord["source_kind"]) {
  if (kind === "pdf") {
    return {
      label: "PDF",
      icon: FileType2,
      tone: "border-rose-500/35 bg-rose-500/10 text-rose-300",
    };
  }
  if (kind === "markdown") {
    return {
      label: "MD",
      icon: FileCode2,
      tone: "border-cyan-500/35 bg-cyan-500/10 text-cyan-300",
    };
  }
  return {
    label: "TXT",
    icon: FileText,
    tone: "border-slate-700 bg-slate-800 text-slate-300",
  };
}

export function DocumentsLibrary({ documents, onStartReplace }: DocumentsLibraryProps) {
  const [search, setSearch] = useState("");
  const [previewRevisionId, setPreviewRevisionId] = useState<string | null>(null);
  const sourceQuery = useSourceDocument(previewRevisionId);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    const ordered = [...documents].reverse();
    if (!q) return ordered;
    return ordered.filter((doc) => {
      const metaStr = Object.entries(doc.metadata ?? {})
        .map(([k, v]) => `${k}=${v}`)
        .join(" ");
      return `${doc.key} ${doc.source_kind} ${doc.engine} ${metaStr} ${doc.preview}`
        .toLowerCase()
        .includes(q);
    });
  }, [documents, search]);

  return (
    <section
      aria-label="Ingested documents library"
      className="rounded-xl border border-slate-800 bg-slate-900/60 p-4"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            Ingested Documents ({documents.length})
          </h2>
          <p className="text-xs text-slate-400">
            All ingested revisions stay immutable in GestaltDB. Replacing a revision supersedes its
            prior facts cleanly.
          </p>
        </div>

        {documents.length > 0 && (
          <div className="relative w-64">
            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Filter documents or metadata..."
              aria-label="Filter ingested documents"
              className="w-full rounded-lg border border-slate-800 bg-slate-950 py-1.5 pl-8 pr-3 text-xs text-slate-200 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
          </div>
        )}
      </div>

      {filtered.length === 0 ? (
        <div className="rounded-lg border border-dashed border-slate-800 py-8 text-center text-xs text-slate-500">
          {documents.length === 0
            ? "No documents ingested yet. Upload a PDF, compose a note, or run a sample above."
            : "No documents match the current filter."}
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          {filtered.map((doc) => {
            const badge = kindBadge(doc.source_kind);
            const Icon = badge.icon;
            const metaPairs = Object.entries(doc.metadata ?? {});
            const isSuperseded = Boolean(doc.replaced_by);

            return (
              <div
                key={doc.revision_id}
                className={cn(
                  "rounded-lg border p-3 transition",
                  isSuperseded
                    ? "border-slate-800/70 bg-slate-950/40 opacity-70"
                    : "border-slate-800 bg-slate-950/70 hover:border-slate-700",
                )}
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={cn(
                          "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-semibold",
                          badge.tone,
                        )}
                      >
                        <Icon className="h-3 w-3" />
                        {badge.label}
                      </span>
                      <span className="text-sm font-semibold text-slate-100">{doc.key}</span>
                      {isSuperseded && (
                        <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-300">
                          Replaced
                        </span>
                      )}
                      {doc.supersedes && (
                        <span className="rounded bg-indigo-500/15 px-1.5 py-0.5 text-[10px] font-medium text-indigo-300">
                          Supersedes prior
                        </span>
                      )}
                      <span className="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-400">
                        {doc.chunks} chunk{doc.chunks === 1 ? "" : "s"}
                      </span>
                      {doc.batches ? (
                        <span className="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-400">
                          {doc.batches} batch{doc.batches === 1 ? "" : "es"}
                        </span>
                      ) : null}
                      <span className="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-400">
                        {doc.engine} · ctx:{doc.context}
                      </span>
                    </div>

                    <p className="line-clamp-1 text-xs text-slate-400">{doc.preview}</p>

                    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                      {metaPairs.map(([k, v]) => (
                        <span
                          key={k}
                          className="rounded-md border border-slate-800 bg-slate-900 px-1.5 py-0.5 text-slate-300"
                        >
                          <span className="text-slate-500">{k}=</span>
                          {String(v)}
                        </span>
                      ))}
                      <code className="text-[10px] text-slate-500">{doc.revision_id}</code>
                    </div>
                  </div>

                  <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => setPreviewRevisionId(doc.revision_id)}
                      className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-800 hover:text-white"
                    >
                      <Eye className="h-3.5 w-3.5" />
                      Preview
                    </button>
                    {!isSuperseded && doc.source_kind !== "pdf" && (
                      <button
                        type="button"
                        onClick={() => onStartReplace(doc)}
                        className="inline-flex items-center gap-1 rounded-md border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-1 text-xs text-indigo-200 hover:bg-indigo-500/20"
                      >
                        <RefreshCw className="h-3.5 w-3.5" />
                        Replace
                      </button>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Source preview modal */}
      {previewRevisionId && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Source document preview"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm"
          onClick={() => setPreviewRevisionId(null)}
        >
          <div
            className="flex max-h-[80vh] w-full max-w-3xl flex-col rounded-2xl border border-slate-800 bg-slate-900 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
              <div>
                <h3 className="text-sm font-semibold text-white">
                  {sourceQuery.data?.title ?? "Loading source..."}
                </h3>
                <p className="font-mono text-[11px] text-slate-400">{previewRevisionId}</p>
              </div>
              <button
                type="button"
                onClick={() => setPreviewRevisionId(null)}
                aria-label="Close source preview"
                className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-5">
              {sourceQuery.isLoading ? (
                <p className="text-xs text-slate-400">Loading captured source text...</p>
              ) : sourceQuery.error ? (
                <p className="text-xs text-rose-300">
                  Failed to load source: {sourceQuery.error.message}
                </p>
              ) : (
                <pre className="whitespace-pre-wrap rounded-xl border border-slate-800 bg-slate-950 p-4 font-mono text-xs leading-relaxed text-slate-200">
                  {sourceQuery.data?.text}
                </pre>
              )}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
