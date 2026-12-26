import { useEffect, useMemo, useRef } from "react";
import { ChevronLeft, ChevronRight, FileText } from "lucide-react";
import type { SubgraphEvidence } from "../../api/types";
import { useSourceDocument } from "../../api/queries";
import { cn } from "../../lib/utils";

interface SourceSpanReaderProps {
  revisionId: string | null;
  evidenceList: SubgraphEvidence[];
  activeEvidenceId: string | null;
  onSelectEvidence: (evidenceId: string) => void;
}

interface TextSegment {
  text: string;
  evidenceId: string | null;
  isActive: boolean;
}

/**
 * Slices UTF-8 source text using Synirmos's exact byte offsets so multi-byte
 * characters (em-dashes, accents, Greek, PDF ligatures) align without drift.
 */
export function buildUtf8HighlightedSegments(
  text: string,
  evidenceList: SubgraphEvidence[],
  activeEvidenceId: string | null,
): TextSegment[] {
  if (!text) return [];
  const encoder = new TextEncoder();
  const decoder = new TextDecoder("utf-8", { fatal: false });
  const bytes = encoder.encode(text);
  const totalBytes = bytes.length;

  // Normalize and clamp spans inside [0, totalBytes], keeping active span priority on overlap
  const spans = evidenceList
    .filter((ev): ev is SubgraphEvidence & { span: NonNullable<SubgraphEvidence["span"]> } =>
      Boolean(ev.span && ev.span.end > ev.span.start),
    )
    .map((ev) => ({
      id: ev.evidence_id,
      start: Math.max(0, Math.min(totalBytes, ev.span.start)),
      end: Math.max(0, Math.min(totalBytes, ev.span.end)),
      isActive: ev.evidence_id === activeEvidenceId,
    }))
    .filter((s) => s.end > s.start)
    .sort((a, b) => a.start - b.start || (b.isActive ? 1 : 0) - (a.isActive ? 1 : 0));

  if (spans.length === 0) {
    return [{ text, evidenceId: null, isActive: false }];
  }

  // Merge overlapping spans while preferring active highlight
  const segments: TextSegment[] = [];
  let cursor = 0;

  for (const sp of spans) {
    const start = Math.max(cursor, sp.start);
    if (start >= sp.end) continue;
    if (start > cursor) {
      segments.push({
        text: decoder.decode(bytes.subarray(cursor, start)),
        evidenceId: null,
        isActive: false,
      });
    }
    segments.push({
      text: decoder.decode(bytes.subarray(start, sp.end)),
      evidenceId: sp.id,
      isActive: sp.isActive,
    });
    cursor = sp.end;
  }

  if (cursor < totalBytes) {
    segments.push({
      text: decoder.decode(bytes.subarray(cursor, totalBytes)),
      evidenceId: null,
      isActive: false,
    });
  }

  return segments;
}

export function SourceSpanReader({
  revisionId,
  evidenceList,
  activeEvidenceId,
  onSelectEvidence,
}: SourceSpanReaderProps) {
  const sourceQuery = useSourceDocument(revisionId);
  const activeMarkRef = useRef<HTMLElement | null>(null);

  const docEvidence = useMemo(
    () =>
      evidenceList
        .filter(
          (ev): ev is SubgraphEvidence & { span: NonNullable<SubgraphEvidence["span"]> } =>
            Boolean(ev.span && ev.span.revision_id === revisionId),
        )
        .sort((a, b) => a.span.start - b.span.start),
    [evidenceList, revisionId],
  );

  const activeIdx = docEvidence.findIndex((e) => e.evidence_id === activeEvidenceId);

  const segments = useMemo(
    () =>
      buildUtf8HighlightedSegments(
        sourceQuery.data?.text ?? "",
        docEvidence,
        activeEvidenceId,
      ),
    [sourceQuery.data?.text, docEvidence, activeEvidenceId],
  );

  useEffect(() => {
    if (activeMarkRef.current && typeof activeMarkRef.current.scrollIntoView === "function") {
      activeMarkRef.current.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }, [activeEvidenceId, revisionId, sourceQuery.data?.text]);

  if (!revisionId) {
    return (
      <div className="flex h-48 flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/60 px-4 text-center">
        <FileText className="h-6 w-6 text-slate-600" />
        <p className="mt-2 text-xs font-medium text-slate-400">Synchronized Source Reader</p>
        <p className="mt-0.5 text-[11px] text-slate-500">
          Select an entity, edge, or evidence citation to inspect its grounded UTF-8 span.
        </p>
      </div>
    );
  }

  const totalBytes = sourceQuery.data?.text
    ? new TextEncoder().encode(sourceQuery.data.text).length
    : 0;

  return (
    <div className="flex flex-col rounded-xl border border-slate-800 bg-slate-950/80">
      {/* Header + span jumper */}
      <div className="flex items-center justify-between gap-2 border-b border-slate-800 px-3 py-2">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <FileText className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
            <span className="truncate text-xs font-semibold text-slate-100">
              {sourceQuery.data?.title ?? revisionId}
            </span>
          </div>
          <p className="truncate font-mono text-[10px] text-slate-500">{revisionId}</p>
        </div>

        {docEvidence.length > 0 && (
          <div className="flex shrink-0 items-center gap-1 text-[11px] text-slate-400">
            <span>
              {activeIdx >= 0 ? activeIdx + 1 : 0}/{docEvidence.length} spans
            </span>
            <button
              type="button"
              disabled={docEvidence.length <= 1}
              onClick={() => {
                const next =
                  activeIdx <= 0 ? docEvidence.length - 1 : activeIdx - 1;
                onSelectEvidence(docEvidence[next].evidence_id);
              }}
              aria-label="Previous evidence span"
              className="rounded border border-slate-800 p-0.5 text-slate-300 hover:bg-slate-800 disabled:opacity-30"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              disabled={docEvidence.length <= 1}
              onClick={() => {
                const next = (activeIdx + 1) % docEvidence.length;
                onSelectEvidence(docEvidence[next].evidence_id);
              }}
              aria-label="Next evidence span"
              className="rounded border border-slate-800 p-0.5 text-slate-300 hover:bg-slate-800 disabled:opacity-30"
            >
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        )}
      </div>

      {/* Minimap bar showing byte positions of grounded spans */}
      {totalBytes > 0 && docEvidence.length > 0 && (
        <div
          className="relative h-2 w-full bg-slate-900"
          aria-label="Evidence span minimap"
        >
          {docEvidence.map((ev) => {
            const left = Math.min(99, (ev.span.start / totalBytes) * 100);
            const width = Math.max(1.5, ((ev.span.end - ev.span.start) / totalBytes) * 100);
            const active = ev.evidence_id === activeEvidenceId;
            return (
              <button
                key={ev.evidence_id}
                type="button"
                title={`Bytes ${ev.span.start}..${ev.span.end}`}
                onClick={() => onSelectEvidence(ev.evidence_id)}
                style={{ left: `${left}%`, width: `${width}%` }}
                className={cn(
                  "absolute top-0 h-full transition",
                  active ? "z-10 bg-amber-400" : "bg-indigo-500/60 hover:bg-indigo-400",
                )}
              />
            );
          })}
        </div>
      )}

      {/* Source text viewport */}
      <div className="max-h-56 overflow-y-auto p-3 font-mono text-[11px] leading-relaxed text-slate-300">
        {sourceQuery.isLoading ? (
          <p className="text-slate-500">Loading captured UTF-8 source...</p>
        ) : sourceQuery.error ? (
          <p className="text-rose-300">Could not load source: {sourceQuery.error.message}</p>
        ) : (
          <pre className="whitespace-pre-wrap break-words font-mono">
            {segments.map((seg, idx) =>
              seg.evidenceId ? (
                <mark
                  key={`${seg.evidenceId}-${idx}`}
                  ref={seg.isActive ? activeMarkRef : undefined}
                  onClick={() => onSelectEvidence(seg.evidenceId!)}
                  className={cn(
                    "cursor-pointer rounded px-0.5 transition",
                    seg.isActive
                      ? "bg-amber-400/35 text-amber-100 ring-1 ring-amber-400/70"
                      : "bg-indigo-500/25 text-indigo-100 hover:bg-indigo-500/40",
                  )}
                >
                  {seg.text}
                </mark>
              ) : (
                <span key={idx}>{seg.text}</span>
              ),
            )}
          </pre>
        )}
      </div>
    </div>
  );
}
