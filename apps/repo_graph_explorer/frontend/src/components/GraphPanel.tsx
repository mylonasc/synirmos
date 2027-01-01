import { useMemo, useState } from "react";
import { ChevronLeft, ChevronRight, Spline } from "lucide-react";
import { DefaultSvgGraphCanvas } from "@studio-graph/DefaultSvgGraphCanvas";
import type { GraphCanvasEdge, GraphCanvasNode } from "@studio-graph/types";
import type { GraphEdge, GraphNode, Schema } from "../api";
import { colorFor } from "./display";
import { Hint } from "./Tooltip";
import { CopyAction } from "./CopyAction";

export type GraphData = {
  nodes: GraphNode[]; edges: GraphEdge[]; emptyMessage: string;
  total?: number; limits?: string[]; nextCursor?: string; firstPage?: boolean;
};

export type GraphFilters = { hops: number; predicate: string; onHops: (hops: number) => void; onPredicate: (predicate: string) => void };

type NeighborOptions = { label: string; predicate: string; direction: string };

type Props = {
  data: GraphData | undefined;
  title: string;
  isLoading: boolean;
  error: Error | null;
  schema: Schema;
  filters?: GraphFilters;
  neighbors?: NeighborOptions & { onChange: (patch: Partial<NeighborOptions>) => void };
  selectedNodeId: string | null;
  selectedEdgeId: string | null;
  onSelectNode: (id: string | null) => void;
  onSelectEdge: (id: string | null) => void;
  onExpandNode: (id: string) => void;
  onConnections: (id: string, name: string) => void;
  onNextPage: () => void;
  onResetPage: () => void;
  onBack?: () => void;
  onOverview?: () => void;
  shareLink?: string;
  shareLabel: string;
  plotFiltered: boolean;
  hiddenSelection: boolean;
};

export function GraphPanel({
  data,
  title,
  isLoading,
  error,
  schema,
  filters,
  neighbors,
  selectedNodeId,
  selectedEdgeId,
  onSelectNode,
  onSelectEdge,
  onExpandNode,
  onConnections,
  onNextPage,
  onResetPage,
  onBack,
  onOverview,
  shareLink,
  shareLabel,
  plotFiltered,
  hiddenSelection,
}: Props) {
  const [spotlight, setSpotlight] = useState("");
  const degrees = useMemo(() => {
    const map = new Map<string, number>();
    for (const edge of data?.edges ?? []) {
      map.set(edge.source_id, (map.get(edge.source_id) ?? 0) + 1);
      map.set(edge.target_id, (map.get(edge.target_id) ?? 0) + 1);
    }
    return map;
  }, [data]);

  const nodes = useMemo<GraphCanvasNode[]>(() => (data?.nodes ?? []).map((node) => ({
    id: node.id,
    label: node.name || node.id.slice(0, 24),
    primaryClass: node.labels[0] ?? "Node",
    labels: node.labels,
    colorHex: colorFor(node.labels),
    degree: node.degree ?? degrees.get(node.id) ?? 0,
    isSeed: node.is_seed ?? false,
    approval: node.status ?? "confirmed",
    evidenceCount: node.properties ? Object.keys(node.properties).length : 0,
  })), [data, degrees]);
  const edges = useMemo<GraphCanvasEdge[]>(() => (data?.edges ?? []).map((edge) => ({
    id: edge.id,
    sourceId: edge.source_id,
    targetId: edge.target_id,
    predicate: edge.predicate,
    evidenceCount: edge.evidence_count ?? 0,
  })), [data]);
  const byId = useMemo(() => new Map(nodes.map((node) => [node.id, node])), [nodes]);
  const nameOf = (id: string) => byId.get(id)?.label || id.slice(0, 20);
  const picked = selectedNodeId ? byId.get(selectedNodeId) : undefined;
  const peers = new Set<string>();
  for (const edge of edges) {
    if (edge.sourceId === picked?.id && edge.targetId !== picked.id) peers.add(edge.targetId);
    if (edge.targetId === picked?.id && edge.sourceId !== picked.id) peers.add(edge.sourceId);
  }
  const visibleLabels = [...new Set([...peers].flatMap((id) => byId.get(id)?.labels ?? []))].sort();
  const activeLabel = !neighbors && visibleLabels.includes(spotlight) ? spotlight : "";
  const highlighted = activeLabel && picked ? new Set([picked.id, ...[...peers].filter(
    (id) => byId.get(id)?.labels.includes(activeLabel),
  )]) : undefined;
  const noConnections = neighbors && !plotFiltered && data?.edges.length === 0;
  const definitions = new Map(schema.predicates.map((term) => [term.name, term] as const));

  return (
    <section className="panel" aria-label="Graph navigation">
      <div className="panel-head">
        <h2>Graph</h2>
        <span className="tag" aria-live="polite">
          {nodes.length} nodes · {edges.length} edges
          {data?.total !== undefined && ` · ${data.total} nodes in browse scope`}
        </span>
      </div>
      <div className="panel-body">
        <div className="graph-tools">
          {onBack && <button type="button" onClick={onBack}>← Back</button>}
          {onOverview && <button type="button" onClick={onOverview}>Overview</button>}
          <strong>{title}</strong>
        </div>
        {isLoading && <p className="status" role="status">Loading graph…</p>}
        {error && <p className="status error" role="alert">{error.message}</p>}
        {plotFiltered && <p className="status">Schema filters applied to this plot{data?.nextCursor ? " page" : ""}.</p>}
        {hiddenSelection && <p className="status">The inspected node is hidden by the current plot filters.</p>}
        {shareLink && <CopyAction key={shareLink} label={shareLabel} prepare={() => shareLink} />}
        {filters && (
          <div className="graph-tools">
            <label>
              Hops{" "}
              <select aria-label="Traversal hops" value={filters.hops} onChange={(event) => filters.onHops(Number(event.target.value))}>
                {[1, 2, 3].map((hops) => <option key={hops} value={hops}>{hops}</option>)}
              </select>
            </label>
            <select aria-label="Traversal relationship" value={filters.predicate} onChange={(event) => filters.onPredicate(event.target.value)}>
              <option value="">All links</option>
              {schema.predicates.map((term) => <option key={term.name}>{term.name}</option>)}
            </select>
            <Hint title="Hops controls how far the traversal travels from the current seeds; the relationship filter keeps only links with that predicate." />
          </div>
        )}
        {neighbors && (
          <div className="graph-tools">
            <select aria-label="Connected node type" value={neighbors.label} onChange={(event) => neighbors.onChange({ label: event.target.value })}>
              <option value="">Any node type</option>
              {schema.labels.filter((term) => term.count > 0).map((term) => <option key={term.name}>{term.name}</option>)}
            </select>
            <select aria-label="Connection direction" value={neighbors.direction} onChange={(event) => neighbors.onChange({ direction: event.target.value })}>
              <option value="both">Both directions</option>
              <option value="in">Incoming</option>
              <option value="out">Outgoing</option>
            </select>
            <select aria-label="Connection relationship" value={neighbors.predicate} onChange={(event) => neighbors.onChange({ predicate: event.target.value })}>
              <option value="">Any relationship</option>
              {schema.predicates.filter((term) => term.count > 0).map((term) => <option key={term.name}>{term.name}</option>)}
            </select>
          </div>
        )}
        {data?.limits?.includes("hop-fanout-limit") && (
          <p className="status">Traversal sample. Select a node and explore its connections to see links beyond the hop limit.</p>
        )}
        {data?.limits?.includes("edge-page-limit") && <p className="status">This page shows a limited set of links.</p>}
        {data && (
          <>
            {picked && (
              <div className="graph-tools selection-tools">
                <span>Selected: <b>{picked.label}</b></span>
                {(!neighbors || !data.nodes.find((node) => node.id === picked.id)?.is_seed) && (
                  <button type="button" onClick={() => onConnections(picked.id, picked.label)}>Explore connections</button>
                )}
                <button type="button" onClick={() => onExpandNode(picked.id)}>Expand by hops</button>
                {!neighbors && visibleLabels.length > 0 && (
                  <label>Highlight connected types{" "}
                    <select value={activeLabel} onChange={(event) => setSpotlight(event.target.value)}>
                      <option value="">Any visible type</option>
                      {visibleLabels.map((label) => <option key={label}>{label}</option>)}
                    </select>
                  </label>
                )}
                {!neighbors && <span className="tag">{highlighted ? highlighted.size - 1 : peers.size} visible neighbors</span>}
              </div>
            )}
            {noConnections && <p className="status" role="status">{data.emptyMessage}</p>}
            {plotFiltered && nodes.length > 0 && edges.length === 0 && (
              <p className="status">No relationships on this plot match the selected types and endpoints.</p>
            )}
            {nodes.length > 0 ? (
              <>
                <p className="status graph-guide">Select a node to inspect it, or double-click to expand. Drag to reposition.</p>
                <div className="canvas">
                  <DefaultSvgGraphCanvas
                    nodes={nodes}
                    edges={edges}
                    selectedNodeId={picked?.id ?? null}
                    selectedEdgeId={selectedEdgeId}
                    highlightedNodeIds={highlighted}
                    layout={nodes.length > 120 ? "grid" : "force"}
                    spread={1}
                    onSelectNode={(id) => { setSpotlight(""); onSelectNode(id); }}
                    onSelectEdge={onSelectEdge}
                    onDoubleClickNode={onExpandNode}
                  />
                </div>
                <details className="graph-node-list">
                  <summary>Nodes in this view ({nodes.length})</summary>
                  <ul className="link-list" aria-label="Graph nodes">
                    {nodes.map((node) => (
                      <li key={node.id}>
                        <button type="button" aria-pressed={picked?.id === node.id} onClick={() => { setSpotlight(""); onSelectNode(node.id); }}>
                          <span className="tag">{node.labels.join(" · ") || "Node"}</span> {node.label}
                        </button>
                      </li>
                    ))}
                  </ul>
                </details>
              </>
            ) : (
              <p className="status" role="status">{data.emptyMessage}</p>
            )}
            {edges.length > 0 && (
              <ul className="edge-list" aria-label="Graph links">
                {edges.slice(0, 60).map((edge) => (
                  <li key={edge.id}>
                    <button
                      className="edge"
                      type="button"
                      onClick={() => onSelectEdge(edge.id)}
                      aria-pressed={selectedEdgeId === edge.id}
                      title={definitions.get(edge.predicate)?.definition || `${nameOf(edge.sourceId)} → ${nameOf(edge.targetId)}`}
                    >
                      <span className="mono tag">{edge.predicate}</span>
                      <span>{`${nameOf(edge.sourceId)} → ${nameOf(edge.targetId)}`}</span>
                    </button>
                    <button
                      type="button"
                      className="edge-open"
                      aria-label={`Expand ${nameOf(edge.targetId)}`}
                      onClick={() => onExpandNode(edge.targetId)}
                    >
                      <Spline size={14} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {(data.nextCursor || data.firstPage === false) && (
              <div className="pager">
                {data.nextCursor && <button type="button" onClick={onNextPage}>
                  <ChevronRight size={13} /> Next page
                </button>}
                {!data.firstPage && <button type="button" onClick={onResetPage}>
                  <ChevronLeft size={13} /> First page
                </button>}
                <span>{data.nextCursor ? `More ${neighbors ? "connections" : "nodes"} match this view.` : "Last page"}</span>
              </div>
            )}
          </>
        )}
      </div>
    </section>
  );
}
