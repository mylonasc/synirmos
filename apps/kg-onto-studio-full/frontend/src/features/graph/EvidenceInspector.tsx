import { ArrowRight, Compass, Crosshair, Quote } from "lucide-react";
import type { SubgraphEdge, SubgraphEvidence, SubgraphNode } from "../../api/types";
import { classColor, cn } from "../../lib/utils";
import { primaryClassOf, type MergedSubgraph } from "./types";

interface EvidenceInspectorProps {
  merged: MergedSubgraph;
  selectedNode: SubgraphNode | null;
  selectedStructureNode?: Record<string, unknown> | null;
  selectedEdge: SubgraphEdge | null;
  activeEvidenceId: string | null;
  extraCitations?: SubgraphEvidence[];
  onSelectNode: (nodeId: string) => void;
  onSelectEdge: (edgeId: string) => void;
  onSelectEvidence: (evidence: SubgraphEvidence) => void;
  onExpandEgo: (nodeId: string, hops?: number) => void;
}

function formatEvidenceLocation(ev: SubgraphEvidence): { primary: string; secondary: string } {
  if (ev.span) {
    return {
      primary: `bytes ${ev.span.start}..${ev.span.end}`,
      secondary: `${ev.span.revision_id.slice(0, 18)}…`,
    };
  }
  const loc =
    ev.locator ??
    (typeof ev.properties?.locator === "string" ? ev.properties.locator : null);
  if (loc) {
    const pageMatch = loc.match(/@page:(\d+)/);
    const refPart = loc.split("@")[0] ?? loc;
    return {
      primary: pageMatch ? `page ${pageMatch[1]} · ${refPart}` : refPart,
      secondary: ev.source_instance ?? "docling",
    };
  }
  return {
    primary: ev.evidence_id.slice(0, 22),
    secondary: ev.source_instance ?? "provenance",
  };
}

export function EvidenceInspector({
  merged,
  selectedNode,
  selectedStructureNode,
  selectedEdge,
  activeEvidenceId,
  extraCitations = [],
  onSelectNode,
  onSelectEdge,
  onSelectEvidence,
  onExpandEgo,
}: EvidenceInspectorProps) {
  const nodeById = new Map(merged.entities.map((e) => [e.entity_id, e]));
  const evidenceById = new Map(merged.evidence.map((e) => [e.evidence_id, e]));
  for (const ev of extraCitations) {
    if (!evidenceById.has(ev.evidence_id)) {
      evidenceById.set(ev.evidence_id, ev);
    }
  }

  if (selectedNode) {
    const primary = primaryClassOf(selectedNode);
    const palette = classColor(primary);
    const outgoing = merged.supports.filter((s) => s.source_id === selectedNode.entity_id);
    const incoming = merged.supports.filter((s) => s.target_id === selectedNode.entity_id);
    const seenEv = new Set<string>();
    const nodeEvidence: SubgraphEvidence[] = [];
    for (const id of selectedNode.evidence_ids) {
      const ev = evidenceById.get(id);
      if (ev && !seenEv.has(ev.evidence_id)) {
        seenEv.add(ev.evidence_id);
        nodeEvidence.push(ev);
      }
    }
    for (const ev of extraCitations) {
      if (!seenEv.has(ev.evidence_id)) {
        seenEv.add(ev.evidence_id);
        nodeEvidence.push(ev);
      }
    }

    return (
      <div className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className={cn("h-2.5 w-2.5 shrink-0 rounded-full", palette.dot)} />
              <h3 className="truncate text-sm font-semibold text-white">
                {selectedNode.properties.name || selectedNode.entity_id}
              </h3>
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px]">
              {selectedNode.labels.map((lbl) => (
                <span
                  key={lbl}
                  className={cn(
                    "rounded border px-1.5 py-0.5 font-medium",
                    palette.bg,
                    palette.border,
                    palette.text,
                  )}
                >
                  {lbl}
                </span>
              ))}
              <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-300">
                {selectedNode.properties.approval || "proposed"}
              </span>
              <span className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-300">
                degree {selectedNode.degree}
              </span>
            </div>
          </div>

          <button
            type="button"
            onClick={() => onExpandEgo(selectedNode.entity_id, 1)}
            className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1 text-[11px] font-medium text-indigo-200 hover:bg-indigo-500/25"
          >
            <Crosshair className="h-3 w-3" />
            Focus Ego
          </button>
        </div>

        <code className="truncate rounded bg-slate-950 px-2 py-1 text-[10px] text-slate-500">
          {selectedNode.entity_id}
        </code>

        {/* Connected edges */}
        <div className="space-y-1.5">
          <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Relations ({outgoing.length + incoming.length})
          </h4>
          {outgoing.length + incoming.length === 0 ? (
            <p className="text-xs text-slate-500">No edges in current subgraph page.</p>
          ) : (
            <div className="flex max-h-36 flex-col gap-1 overflow-y-auto pr-1 text-xs">
              {outgoing.map((edge) => {
                const target = nodeById.get(edge.target_id);
                return (
                  <div
                    key={edge.relationship_id}
                    className="flex items-center justify-between gap-1 rounded-md border border-slate-800 bg-slate-950/70 px-2 py-1"
                  >
                    <button
                      type="button"
                      onClick={() => onSelectEdge(edge.relationship_id)}
                      className="font-mono text-[10px] font-semibold text-indigo-300 hover:underline"
                    >
                      {edge.predicate_id}
                    </button>
                    <ArrowRight className="h-3 w-3 shrink-0 text-slate-600" />
                    <button
                      type="button"
                      onClick={() => onSelectNode(edge.target_id)}
                      className="truncate text-left text-[11px] text-slate-200 hover:text-white hover:underline"
                    >
                      {target?.properties.name || edge.target_id}
                    </button>
                  </div>
                );
              })}
              {incoming.map((edge) => {
                const source = nodeById.get(edge.source_id);
                return (
                  <div
                    key={edge.relationship_id}
                    className="flex items-center justify-between gap-1 rounded-md border border-slate-800 bg-slate-950/70 px-2 py-1"
                  >
                    <button
                      type="button"
                      onClick={() => onSelectNode(edge.source_id)}
                      className="truncate text-left text-[11px] text-slate-200 hover:text-white hover:underline"
                    >
                      {source?.properties.name || edge.source_id}
                    </button>
                    <ArrowRight className="h-3 w-3 shrink-0 text-slate-600" />
                    <button
                      type="button"
                      onClick={() => onSelectEdge(edge.relationship_id)}
                      className="font-mono text-[10px] font-semibold text-cyan-300 hover:underline"
                    >
                      {edge.predicate_id}
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Grounded Evidence citations */}
        <div className="space-y-1.5">
          <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Evidence Provenance ({nodeEvidence.length})
          </h4>
          {nodeEvidence.length === 0 ? (
            <p className="text-xs text-slate-500">No span-grounded evidence loaded.</p>
          ) : (
            <div className="flex max-h-36 flex-col gap-1.5 overflow-y-auto pr-1">
              {nodeEvidence.map((ev) => {
                const active = ev.evidence_id === activeEvidenceId;
                const quote =
                  ev.quote ??
                  (typeof ev.properties.quote === "string" ? ev.properties.quote : null);
                const loc = formatEvidenceLocation(ev);
                return (
                  <button
                    key={ev.evidence_id}
                    type="button"
                    onClick={() => onSelectEvidence(ev)}
                    className={cn(
                      "rounded-lg border p-2 text-left text-xs transition",
                      active
                        ? "border-amber-400/60 bg-amber-500/10 text-amber-100"
                        : "border-slate-800 bg-slate-950/70 text-slate-300 hover:border-slate-700",
                    )}
                  >
                    <div className="flex items-center justify-between gap-2 text-[10px] text-slate-400">
                      <span className="inline-flex items-center gap-1 font-mono">
                        <Quote className="h-3 w-3 text-indigo-400" />
                        {loc.primary}
                      </span>
                      <span className="truncate">{loc.secondary}</span>
                    </div>
                    {quote && (
                      <p className="mt-1 line-clamp-2 text-[11px] italic text-slate-200">
                        “{quote}”
                      </p>
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>
    );
  }

  if (selectedStructureNode) {
    const sid = String(selectedStructureNode.id ?? "");
    const kind = String(selectedStructureNode.kind ?? "Structure");
    const title = String(
      selectedStructureNode.heading ?? selectedStructureNode.title ?? selectedStructureNode.key ?? sid,
    );
    const text = typeof selectedStructureNode.text === "string" ? selectedStructureNode.text : null;
    const mentioned = merged.structureMentions
      .filter(([src]) => src === sid)
      .map(([, target]) => nodeById.get(target))
      .filter((n): n is SubgraphNode => Boolean(n));
    return (
      <div className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
        <div>
          <div className="flex items-center gap-2">
            <span className="rounded bg-sky-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-sky-200">
              {kind}
            </span>
            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">
              structural
            </span>
          </div>
          <h3 className="mt-1.5 text-sm font-semibold text-white">{title}</h3>
          <code className="mt-1 block truncate rounded bg-slate-950 px-2 py-1 text-[10px] text-slate-500">
            {sid}
          </code>
        </div>
        {text && (
          <div className="max-h-44 overflow-y-auto rounded-lg border border-slate-800 bg-slate-950/80 p-2.5 text-[11px] leading-relaxed text-slate-300">
            {text}
          </div>
        )}
        {mentioned.length > 0 && (
          <div className="space-y-1">
            <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Mentions ({mentioned.length})
            </h4>
            <div className="flex flex-wrap gap-1.5">
              {mentioned.map((ent) => (
                <button
                  key={ent.entity_id}
                  type="button"
                  onClick={() => onSelectNode(ent.entity_id)}
                  className="rounded-md border border-indigo-500/40 bg-indigo-500/15 px-2 py-0.5 text-xs text-indigo-200 hover:bg-indigo-500/25"
                >
                  {ent.properties.name || ent.entity_id}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    );
  }

  if (selectedEdge) {
    const source = nodeById.get(selectedEdge.source_id);
    const target = nodeById.get(selectedEdge.target_id);
    const edgeEvidence = selectedEdge.evidence_ids
      .map((id) => evidenceById.get(id))
      .filter((e): e is SubgraphEvidence => Boolean(e));

    return (
      <div className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
        <div>
          <span className="font-mono text-xs font-semibold text-indigo-300">
            {selectedEdge.predicate_id}
          </span>
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-xs">
            <button
              type="button"
              onClick={() => onSelectNode(selectedEdge.source_id)}
              className="rounded bg-slate-800 px-2 py-0.5 font-medium text-slate-100 hover:bg-slate-700"
            >
              {source?.properties.name || selectedEdge.source_id}
            </button>
            <ArrowRight className="h-3.5 w-3.5 text-slate-500" />
            <button
              type="button"
              onClick={() => onSelectNode(selectedEdge.target_id)}
              className="rounded bg-slate-800 px-2 py-0.5 font-medium text-slate-100 hover:bg-slate-700"
            >
              {target?.properties.name || selectedEdge.target_id}
            </button>
          </div>
          <div className="mt-2 flex items-center gap-1.5 text-[10px]">
            <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-300">
              {selectedEdge.properties.approval || "proposed"}
            </span>
            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-300">
              polarity: {selectedEdge.properties.polarity || "positive"}
            </span>
          </div>
        </div>

        <div className="space-y-1.5">
          <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Edge Evidence ({edgeEvidence.length})
          </h4>
          {edgeEvidence.length === 0 ? (
            <p className="text-xs text-slate-500">No span-grounded evidence loaded for this edge.</p>
          ) : (
            <div className="flex max-h-40 flex-col gap-1.5 overflow-y-auto pr-1">
              {edgeEvidence.map((ev) => {
                const active = ev.evidence_id === activeEvidenceId;
                const quote =
                  ev.quote ??
                  (typeof ev.properties.quote === "string" ? ev.properties.quote : null);
                const loc = formatEvidenceLocation(ev);
                return (
                  <button
                    key={ev.evidence_id}
                    type="button"
                    onClick={() => onSelectEvidence(ev)}
                    className={cn(
                      "rounded-lg border p-2 text-left text-xs transition",
                      active
                        ? "border-amber-400/60 bg-amber-500/10 text-amber-100"
                        : "border-slate-800 bg-slate-950/70 text-slate-300 hover:border-slate-700",
                    )}
                  >
                    <div className="flex items-center justify-between text-[10px] text-slate-400">
                      <span className="font-mono">{loc.primary}</span>
                      <span className="truncate">{loc.secondary}</span>
                    </div>
                    {quote && (
                      <p className="mt-1 line-clamp-2 text-[11px] italic text-slate-200">
                        “{quote}”
                      </p>
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>
    );
  }

  // Default overview: Top hubs in current subgraph
  const topHubs = [...merged.entities]
    .sort((a, b) => b.degree - a.degree || (a.properties.name ?? "").localeCompare(b.properties.name ?? ""))
    .slice(0, 8);

  return (
    <div className="flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
      <div className="flex items-center gap-2">
        <Compass className="h-4 w-4 text-indigo-400" />
        <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
          Subgraph Inspector
        </h3>
      </div>
      <p className="text-xs text-slate-400">
        Click any node or edge in the canvas to inspect its provenance and highlight grounded UTF-8
        source spans, or pick a hub below.
      </p>

      {topHubs.length > 0 && (
        <div className="space-y-1.5">
          <h4 className="text-[11px] font-semibold text-slate-400">Top Nodes in Page</h4>
          <div className="flex flex-col gap-1">
            {topHubs.map((hub) => {
              const primary = primaryClassOf(hub);
              const palette = classColor(primary);
              return (
                <div
                  key={hub.entity_id}
                  className="flex items-center justify-between gap-2 rounded-lg border border-slate-800/80 bg-slate-950/60 px-2.5 py-1.5 text-xs"
                >
                  <button
                    type="button"
                    onClick={() => onSelectNode(hub.entity_id)}
                    className="flex min-w-0 items-center gap-2 text-left hover:text-white"
                  >
                    <span className={cn("h-2 w-2 shrink-0 rounded-full", palette.dot)} />
                    <span className="truncate font-medium text-slate-200">
                      {hub.properties.name || hub.entity_id}
                    </span>
                    <span className="text-[10px] text-slate-500">{primary}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => onExpandEgo(hub.entity_id, 1)}
                    title="Focus ego neighborhood"
                    className="shrink-0 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300 hover:bg-indigo-600/30 hover:text-indigo-200"
                  >
                    deg {hub.degree}
                  </button>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
