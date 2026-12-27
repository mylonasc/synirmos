import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  ChevronRight,
  Columns2,
  Crosshair,
  Layers,
  Loader2,
  Network,
  RefreshCw,
  Search,
  SlidersHorizontal,
  X,
} from "lucide-react";
import type {
  RetrievalMode,
  SimpleGraphPayload,
  SimpleState,
  SubgraphEvidence,
} from "../../api/types";
import { ApiError, simpleApi, type GraphQueryParams } from "../../api/client";
import { useEntityCitations, useSimpleGraph } from "../../api/queries";
import { classColor, cn } from "../../lib/utils";
import { DefaultSvgGraphCanvas } from "./DefaultSvgGraphCanvas";
import { EvidenceInspector } from "./EvidenceInspector";
import { SourcePassageView } from "./SourcePassageView";
import {
  mergeSubgraphPages,
  primaryClassOf,
  projectSubgraphToCanvas,
  type GraphLayoutMode,
  type GraphRendererComponent,
} from "./types";

interface GraphExplorerProps {
  state: SimpleState;
  /**
   * Pluggable renderer slot: swap in any custom React/JS graph visualization
   * library implementing GraphCanvasProps without touching pagination, filters,
   * or the UTF-8 source evidence reader.
   */
  renderer?: GraphRendererComponent;
  initialSeed?: {
    entityId?: string;
    label?: string;
    query?: string;
    mode?: RetrievalMode;
  } | null;
  onInitialSeedApplied?: () => void;
}

export function GraphExplorer({
  state,
  renderer: GraphCanvas = DefaultSvgGraphCanvas,
  initialSeed = null,
  onInitialSeedApplied,
}: GraphExplorerProps) {
  // Server-side kb.subgraph() scoping controls
  const [documentId, setDocumentId] = useState<string>("");
  const [entityType, setEntityType] = useState<string>("");
  const [project, setProject] = useState<string>("");
  const [queryText, setQueryText] = useState<string>("");
  const [appliedQuery, setAppliedQuery] = useState<string>("");
  const [queryMode, setQueryMode] = useState<"graph" | "lexical" | "vector" | "hybrid">("graph");
  const [seedEntityId, setSeedEntityId] = useState<string>("");
  const [seedLabel, setSeedLabel] = useState<string>("");
  const [hops, setHops] = useState<number>(1);
  const [fanout, setFanout] = useState<number>(25);
  const [limit, setLimit] = useState<number>(150);

  // Client-side display controls
  const [viewMode, setViewMode] = useState<"split" | "source" | "graph">("split");
  const [layout, setLayout] = useState<GraphLayoutMode>("force");
  const [spread, setSpread] = useState<number>(1.0);
  const [showStructure, setShowStructure] = useState<boolean>(false);
  const [showChunks, setShowChunks] = useState<boolean>(false);
  const [hiddenClasses, setHiddenClasses] = useState<Set<string>>(() => new Set());

  // Cursor pagination state
  const [extraPages, setExtraPages] = useState<SimpleGraphPayload[]>([]);
  const [loadingMore, setLoadingMore] = useState(false);
  const [pageError, setPageError] = useState<string | null>(null);

  // Selection & synchronized source evidence state
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [activeRevisionId, setActiveRevisionId] = useState<string | null>(null);
  const [activeEvidenceId, setActiveEvidenceId] = useState<string | null>(null);

  const queryParams: GraphQueryParams = useMemo(
    () => ({
      document_id: documentId || undefined,
      entity_type: entityType || undefined,
      project: project.trim() || undefined,
      query: appliedQuery.trim() || undefined,
      query_mode: appliedQuery.trim() ? queryMode : undefined,
      seed_entity_id: seedEntityId || undefined,
      hops: seedEntityId || appliedQuery.trim() ? hops : undefined,
      fanout,
      limit,
    }),
    [documentId, entityType, project, appliedQuery, queryMode, seedEntityId, hops, fanout, limit],
  );

  const paramsKey = JSON.stringify(queryParams);
  useEffect(() => {
    setExtraPages([]);
    setPageError(null);
  }, [paramsKey]);

  // Apply jump-link seed when navigating from Retrieve Workbench
  useEffect(() => {
    if (!initialSeed) return;
    if (initialSeed.entityId) {
      setSeedEntityId(initialSeed.entityId);
      setSeedLabel(initialSeed.label ?? initialSeed.entityId);
      setSelectedNodeId(initialSeed.entityId);
      setSelectedEdgeId(null);
      setHops(1);
    } else if (initialSeed.query) {
      setQueryText(initialSeed.query);
      setAppliedQuery(initialSeed.query);
      if (initialSeed.mode) setQueryMode(initialSeed.mode);
    }
    onInitialSeedApplied?.();
  }, [initialSeed, onInitialSeedApplied]);

  const firstPageQuery = useSimpleGraph(queryParams, true);

  const allPages = useMemo(() => {
    const pages: SimpleGraphPayload[] = [];
    if (firstPageQuery.data) pages.push(firstPageQuery.data);
    pages.push(...extraPages);
    return pages;
  }, [firstPageQuery.data, extraPages]);

  const latestPageMeta = allPages.length > 0 ? allPages[allPages.length - 1].page : null;
  const merged = useMemo(() => mergeSubgraphPages(allPages), [allPages]);

  const canvasData = useMemo(
    () => projectSubgraphToCanvas(merged, { hiddenClasses, showStructure, showChunks }),
    [merged, hiddenClasses, showStructure, showChunks],
  );

  // Distinct domain (+ optional structural) classes present in current subgraph for clickable legend
  const classCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const ent of merged.entities) {
      const cls = primaryClassOf(ent);
      counts.set(cls, (counts.get(cls) ?? 0) + 1);
    }
    if (showStructure) {
      for (const sNode of merged.structureNodes) {
        const kind = String(sNode.kind ?? sNode.label ?? "Structure");
        if (kind === "Chunk" && !showChunks) continue;
        counts.set(kind, (counts.get(kind) ?? 0) + 1);
      }
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }, [merged.entities, merged.structureNodes, showStructure, showChunks]);

  const selectedNode = useMemo(
    () => merged.entities.find((e) => e.entity_id === selectedNodeId) ?? null,
    [merged.entities, selectedNodeId],
  );
  const selectedStructureNode = useMemo(
    () =>
      merged.structureNodes.find((s) => String(s.id ?? "") === selectedNodeId) ?? null,
    [merged.structureNodes, selectedNodeId],
  );
  const selectedEdge = useMemo(
    () => merged.supports.find((e) => e.relationship_id === selectedEdgeId) ?? null,
    [merged.supports, selectedEdgeId],
  );

  // Direct GestaltDB citation lookup whenever a domain node (or edge source) is selected
  const citationTargetId = selectedNode?.entity_id ?? selectedEdge?.source_id ?? null;
  const entityCitationsQuery = useEntityCitations(citationTargetId);

  const evidenceById = useMemo(() => {
    const map = new Map(merged.evidence.map((ev) => [ev.evidence_id, ev]));
    for (const ev of entityCitationsQuery.data?.citations ?? []) {
      if (!map.has(ev.evidence_id)) map.set(ev.evidence_id, ev);
    }
    return map;
  }, [merged.evidence, entityCitationsQuery.data]);

  function handleSelectNode(nodeId: string | null) {
    setSelectedNodeId(nodeId);
    setSelectedEdgeId(null);
    if (!nodeId) return;
    const ent = merged.entities.find((e) => e.entity_id === nodeId);
    const firstEv = ent?.evidence_ids
      .map((id) => evidenceById.get(id))
      .find((ev): ev is SubgraphEvidence => Boolean(ev));
    if (firstEv) {
      setActiveEvidenceId(firstEv.evidence_id);
      if (firstEv.span?.revision_id) {
        setActiveRevisionId(firstEv.span.revision_id);
      }
    }
  }

  function handleSelectEdge(edgeId: string | null) {
    setSelectedEdgeId(edgeId);
    setSelectedNodeId(null);
    if (!edgeId) return;
    const edge = merged.supports.find((e) => e.relationship_id === edgeId);
    const firstEv = edge?.evidence_ids
      .map((id) => evidenceById.get(id))
      .find((ev): ev is SubgraphEvidence => Boolean(ev));
    if (firstEv) {
      setActiveEvidenceId(firstEv.evidence_id);
      if (firstEv.span?.revision_id) {
        setActiveRevisionId(firstEv.span.revision_id);
      }
    }
  }

  function handleSelectEvidence(ev: SubgraphEvidence) {
    setActiveEvidenceId(ev.evidence_id);
    if (ev.span?.revision_id) {
      setActiveRevisionId(ev.span.revision_id);
    }
  }

  function handleExpandEgo(nodeId: string, nextHops?: number) {
    const ent = merged.entities.find((e) => e.entity_id === nodeId);
    setSeedEntityId(nodeId);
    setSeedLabel(ent?.properties.name || nodeId);
    if (nextHops !== undefined) setHops(nextHops);
    setSelectedNodeId(nodeId);
  }

  async function handleLoadNextPage() {
    const cursor = latestPageMeta?.next_cursor;
    if (!cursor || loadingMore) return;
    setLoadingMore(true);
    setPageError(null);
    try {
      const nextPage = await simpleApi.getGraph({ ...queryParams, cursor });
      setExtraPages((prev) => [...prev, nextPage]);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setPageError(
          "Workspace commit changed since page 1 (stale cursor). Reloading fresh page 1.",
        );
        setExtraPages([]);
        void firstPageQuery.refetch();
      } else {
        setPageError(err instanceof Error ? err.message : "Failed to load next subgraph page");
      }
    } finally {
      setLoadingMore(false);
    }
  }

  function toggleClassVisibility(cls: string) {
    setHiddenClasses((prev) => {
      const next = new Set(prev);
      if (next.has(cls)) next.delete(cls);
      else next.add(cls);
      return next;
    });
  }

  const uniqueDocs = useMemo(() => {
    const seen = new Map<string, { document_id: string; key: string }>();
    for (const doc of state.documents) {
      if (!seen.has(doc.document_id)) {
        seen.set(doc.document_id, { document_id: doc.document_id, key: doc.key });
      }
    }
    return [...seen.values()];
  }, [state.documents]);

  const ontologyClasses = Object.keys(state.ontology.entities ?? {});

  return (
    <div className="mx-auto flex max-w-[1440px] flex-col gap-4 pb-12">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <span className="rounded-md bg-indigo-500/15 px-2 py-0.5 text-xs font-semibold text-indigo-300 ring-1 ring-inset ring-indigo-500/30">
              Step 3
            </span>
            <h1 className="text-xl font-semibold tracking-tight text-white">Graph Explorer</h1>
          </div>
          <p className="mt-0.5 text-xs text-slate-400">
            Scoped, cursor-paginated <code className="text-indigo-300">kb.subgraph()</code>{" "}
            exploration with a pluggable <code className="text-slate-300">GraphCanvas</code> port
            and synchronized UTF-8 evidence highlighting.
          </p>
        </div>

        {/* View mode + Layout & spread controls */}
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div
            role="group"
            aria-label="Graph and source view layout"
            className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5"
          >
            <button
              type="button"
              onClick={() => setViewMode("split")}
              className={cn(
                "inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition",
                viewMode === "split"
                  ? "bg-indigo-600/25 text-indigo-200"
                  : "text-slate-400 hover:text-slate-200",
              )}
            >
              <Columns2 className="h-3 w-3" />
              Split
            </button>
            <button
              type="button"
              onClick={() => setViewMode("source")}
              className={cn(
                "inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition",
                viewMode === "source"
                  ? "bg-cyan-600/25 text-cyan-200"
                  : "text-slate-400 hover:text-slate-200",
              )}
            >
              <BookOpen className="h-3 w-3" />
              Source View
            </button>
            <button
              type="button"
              onClick={() => setViewMode("graph")}
              className={cn(
                "inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition",
                viewMode === "graph"
                  ? "bg-indigo-600/25 text-indigo-200"
                  : "text-slate-400 hover:text-slate-200",
              )}
            >
              <Network className="h-3 w-3" />
              Graph Only
            </button>
          </div>

          <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5">
            {(["force", "radial", "grid"] as GraphLayoutMode[]).map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => setLayout(m)}
                className={cn(
                  "rounded-md px-2.5 py-1 text-[11px] font-medium capitalize transition",
                  layout === m
                    ? "bg-indigo-600/25 text-indigo-200"
                    : "text-slate-400 hover:text-slate-200",
                )}
              >
                {m}
              </button>
            ))}
          </div>

          <label className="inline-flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-300">
            <SlidersHorizontal className="h-3 w-3 text-slate-400" />
            Spread
            <input
              type="range"
              min={0.6}
              max={1.9}
              step={0.1}
              value={spread}
              onChange={(e) => setSpread(Number(e.target.value))}
              aria-label="Graph layout spread"
              className="w-16 accent-indigo-500"
            />
          </label>

          <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-300">
            <input
              type="checkbox"
              checked={showStructure}
              onChange={(e) => setShowStructure(e.target.checked)}
              className="rounded border-slate-700 bg-slate-950 accent-indigo-500"
            />
            <Layers className="h-3 w-3 text-slate-400" />
            Structure ({merged.structureNodes.length})
          </label>

          {showStructure && (
            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-300">
              <input
                type="checkbox"
                checked={showChunks}
                onChange={(e) => setShowChunks(e.target.checked)}
                className="rounded border-slate-700 bg-slate-950 accent-indigo-500"
              />
              Chunks
            </label>
          )}

          <button
            type="button"
            onClick={() => {
              setExtraPages([]);
              void firstPageQuery.refetch();
            }}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
          >
            <RefreshCw className={cn("h-3 w-3", firstPageQuery.isFetching && "animate-spin")} />
            Refresh
          </button>
        </div>
      </div>

      {/* Subgraph Scope & Query Bar */}
      <section
        aria-label="Subgraph scope filters"
        className="rounded-xl border border-slate-800 bg-slate-900/60 p-3"
      >
        <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2 lg:grid-cols-6">
          <select
            value={documentId}
            onChange={(e) => setDocumentId(e.target.value)}
            aria-label="Scope by document"
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
          >
            <option value="">All documents</option>
            {uniqueDocs.map((d) => (
              <option key={d.document_id} value={d.document_id}>
                Doc: {d.key}
              </option>
            ))}
          </select>

          <select
            value={entityType}
            onChange={(e) => setEntityType(e.target.value)}
            aria-label="Filter by entity class"
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
          >
            <option value="">All entity classes</option>
            {ontologyClasses.map((cls) => (
              <option key={cls} value={cls}>
                Class: {cls}
              </option>
            ))}
          </select>

          <input
            type="text"
            value={project}
            onChange={(e) => setProject(e.target.value)}
            placeholder="project metadata (e.g. Apollo)"
            aria-label="Filter by project metadata"
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
          />

          <form
            onSubmit={(e) => {
              e.preventDefault();
              setAppliedQuery(queryText);
            }}
            className="flex gap-1 lg:col-span-2"
          >
            <div className="relative min-w-0 flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
              <input
                type="search"
                value={queryText}
                onChange={(e) => {
                  setQueryText(e.target.value);
                  if (e.target.value === "") setAppliedQuery("");
                }}
                placeholder="Query-seeded subgraph..."
                aria-label="Query seed"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 py-1.5 pl-8 pr-2 text-xs text-slate-200 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <select
              value={queryMode}
              onChange={(e) =>
                setQueryMode(e.target.value as "graph" | "lexical" | "vector" | "hybrid")
              }
              aria-label="Query seed mode"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-300"
            >
              <option value="graph">graph</option>
              <option value="lexical">lexical</option>
              <option value="vector">vector</option>
              <option value="hybrid">hybrid</option>
            </select>
            <button
              type="submit"
              className="rounded-lg bg-indigo-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
            >
              Seed
            </button>
          </form>

          <select
            value={limit}
            onChange={(e) => setLimit(Number(e.target.value))}
            aria-label="Page node limit"
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
          >
            <option value={50}>Page: 50 nodes</option>
            <option value={150}>Page: 150 nodes</option>
            <option value={300}>Page: 300 nodes</option>
          </select>
        </div>

        {/* Active Ego Seed & Hops/Fanout strip */}
        {seedEntityId && (
          <div className="mt-2.5 flex flex-wrap items-center gap-3 border-t border-slate-800/80 pt-2.5 text-xs">
            <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-0.5 font-medium text-amber-200">
              <Crosshair className="h-3 w-3" />
              Ego seed: {seedLabel || seedEntityId}
              <button
                type="button"
                onClick={() => {
                  setSeedEntityId("");
                  setSeedLabel("");
                }}
                aria-label="Clear ego seed"
                className="ml-1 text-amber-300 hover:text-white"
              >
                <X className="h-3 w-3" />
              </button>
            </span>

            <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-300">
              Hops:
              <select
                value={hops}
                onChange={(e) => setHops(Number(e.target.value))}
                aria-label="Ego hops"
                className="rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-xs"
              >
                {[0, 1, 2, 3, 4].map((h) => (
                  <option key={h} value={h}>
                    {h}
                  </option>
                ))}
              </select>
            </label>

            <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-300">
              Fanout cap:
              <input
                type="number"
                min={1}
                max={250}
                value={fanout}
                onChange={(e) => setFanout(Math.max(1, Math.min(250, Number(e.target.value) || 25)))}
                aria-label="Hop fanout cap"
                className="w-16 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-xs"
              />
            </label>
          </div>
        )}
      </section>

      {/* Pagination, Truncation & Class Legend Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800/90 bg-slate-900/50 px-3.5 py-2 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          {classCounts.map(([cls, count]) => {
            const palette = classColor(cls);
            const hidden = hiddenClasses.has(cls);
            return (
              <button
                key={cls}
                type="button"
                onClick={() => toggleClassVisibility(cls)}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition",
                  hidden
                    ? "border-slate-800 bg-slate-950 text-slate-500 line-through"
                    : cn(palette.bg, palette.border, palette.text),
                )}
              >
                <span className={cn("h-2 w-2 rounded-full", hidden ? "bg-slate-600" : palette.dot)} />
                {cls} ({count})
              </button>
            );
          })}
          {classCounts.length === 0 && (
            <span className="text-[11px] text-slate-500">No domain classes in current view</span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
          {latestPageMeta && (
            <>
              <span>
                <strong className="text-slate-200">{merged.entities.length}</strong>/
                {latestPageMeta.total_matched_nodes} nodes ·{" "}
                <strong className="text-slate-200">{merged.supports.length}</strong>/
                {latestPageMeta.total_matched_edges} edges
              </span>
              <span className="text-slate-700">·</span>
              <span>
                c{latestPageMeta.commit_horizon} · {latestPageMeta.elapsed_ms.toFixed(1)}ms
              </span>
              {latestPageMeta.truncated && (
                <span className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-amber-200">
                  <AlertTriangle className="h-3 w-3" />
                  {latestPageMeta.truncation_reasons.join(", ") || "truncated"}
                </span>
              )}
              {latestPageMeta.next_cursor && (
                <button
                  type="button"
                  disabled={loadingMore}
                  onClick={handleLoadNextPage}
                  className="inline-flex items-center gap-1 rounded-md bg-indigo-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-indigo-500 disabled:opacity-40"
                >
                  {loadingMore ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <ChevronRight className="h-3 w-3" />
                  )}
                  Load Next Page
                </button>
              )}
            </>
          )}
        </div>
      </div>

      {pageError && (
        <div
          role="alert"
          className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-200"
        >
          {pageError}
        </div>
      )}

      {/* Main Split / Source / Graph View */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        {viewMode !== "source" && (
          <div className={viewMode === "graph" ? "xl:col-span-12" : "xl:col-span-7"}>
            {firstPageQuery.isLoading ? (
              <div className="flex h-[540px] items-center justify-center rounded-xl border border-slate-800 bg-slate-950 text-xs text-slate-400">
                Loading scoped subgraph...
              </div>
            ) : firstPageQuery.error ? (
              <div className="flex h-[540px] items-center justify-center rounded-xl border border-rose-500/40 bg-rose-500/10 p-6 text-xs text-rose-200">
                Failed to load subgraph: {firstPageQuery.error.message}
              </div>
            ) : canvasData.nodes.length === 0 && documentId ? (
              <div className="flex h-[540px] flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/60 px-6 text-center">
                <p className="text-sm font-medium text-slate-200">
                  No domain entities extracted for this document yet
                </p>
                <p className="mt-1.5 max-w-md text-xs text-slate-400">
                  Only structural sections and passages were stored (likely because the offline{" "}
                  <code className="text-slate-300">demo</code> pattern extractor ran, or the active
                  ontology did not match the document). Switch ontology in Step 1, choose an LLM
                  (JERE) or GLiNER extractor in Step 2, and re-ingest — or clear the document filter.
                </p>
                <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
                  {merged.structureNodes.length > 0 && !showStructure && (
                    <button
                      type="button"
                      onClick={() => setShowStructure(true)}
                      className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500"
                    >
                      Show Structural Nodes ({merged.structureNodes.length})
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setDocumentId("")}
                    className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
                  >
                    Show All Documents
                  </button>
                </div>
              </div>
            ) : (
              <GraphCanvas
                nodes={canvasData.nodes}
                edges={canvasData.edges}
                selectedNodeId={selectedNodeId}
                selectedEdgeId={selectedEdgeId}
                layout={layout}
                spread={spread}
                onSelectNode={handleSelectNode}
                onSelectEdge={handleSelectEdge}
                onDoubleClickNode={(id) => handleExpandEgo(id, 1)}
              />
            )}
          </div>
        )}

        {viewMode !== "graph" && (
          <div
            className={cn(
              "flex flex-col gap-4",
              viewMode === "source" ? "xl:col-span-12" : "xl:col-span-5",
            )}
          >
            <SourcePassageView
              merged={merged}
              selectedNodeId={selectedNodeId}
              selectedStructureNodeId={
                selectedStructureNode ? String(selectedStructureNode.id ?? "") : null
              }
              selectedEdge={selectedEdge}
              activeRevisionId={activeRevisionId}
              activeEvidenceId={activeEvidenceId}
              entityCitations={entityCitationsQuery.data ?? null}
              loadingCitations={entityCitationsQuery.isFetching}
              expanded={viewMode === "source"}
              onSelectNode={handleSelectNode}
              onSelectEdge={handleSelectEdge}
              onSelectEvidence={(evId) => {
                const found = evidenceById.get(evId);
                if (found) handleSelectEvidence(found);
              }}
            />
            <EvidenceInspector
              merged={merged}
              selectedNode={selectedNode}
              selectedStructureNode={selectedStructureNode}
              selectedEdge={selectedEdge}
              activeEvidenceId={activeEvidenceId}
              extraCitations={entityCitationsQuery.data?.citations ?? []}
              onSelectNode={handleSelectNode}
              onSelectEdge={handleSelectEdge}
              onSelectEvidence={handleSelectEvidence}
              onExpandEgo={handleExpandEgo}
            />
          </div>
        )}
      </div>
    </div>
  );
}
