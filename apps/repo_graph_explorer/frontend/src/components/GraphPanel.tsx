import { useMemo } from "react";
import { ChevronLeft, ChevronRight, Spline } from "lucide-react";
import { DefaultSvgGraphCanvas } from "@studio-graph/DefaultSvgGraphCanvas";
import type { GraphCanvasEdge, GraphCanvasNode } from "@studio-graph/types";
import type { GraphEdge, GraphNode, Schema } from "../api";
import { colorFor } from "./display";
import { Hint } from "./Tooltip";

export type GraphData = { nodes: GraphNode[]; edges: GraphEdge[]; title: string; total?: number; nextCursor?: string };

export type GraphFilters = { hops: number; predicate: string; onHops: (hops: number) => void; onPredicate: (predicate: string) => void };

type Props = {
  data: GraphData | undefined;
  isLoading: boolean;
  error: Error | null;
  schema: Schema;
  filters?: GraphFilters;
  selectedNodeId: string | null;
  selectedEdgeId: string | null;
  onSelectNode: (id: string | null) => void;
  onSelectEdge: (id: string | null) => void;
  onExpandNode: (id: string) => void;
  onNextPage: () => void;
  onResetPage: () => void;
};

export function GraphPanel({
  data,
  isLoading,
  error,
  schema,
  filters,
  selectedNodeId,
  selectedEdgeId,
  onSelectNode,
  onSelectEdge,
  onExpandNode,
  onNextPage,
  onResetPage,
}: Props) {
  const degrees = useMemo(() => {
    const map = new Map<string, number>();
    for (const edge of data?.edges ?? []) {
      map.set(edge.source_id, (map.get(edge.source_id) ?? 0) + 1);
      map.set(edge.target_id, (map.get(edge.target_id) ?? 0) + 1);
    }
    return map;
  }, [data]);

  const nodes: GraphCanvasNode[] = (data?.nodes ?? []).map((node) => ({
    id: node.id,
    label: node.name || node.id.slice(0, 24),
    primaryClass: node.labels[0] ?? "Node",
    labels: node.labels,
    colorHex: colorFor(node.labels),
    degree: node.degree ?? degrees.get(node.id) ?? 0,
    isSeed: node.is_seed ?? false,
    approval: node.status ?? "confirmed",
    evidenceCount: node.properties ? Object.keys(node.properties).length : 0,
  }));
  const edges: GraphCanvasEdge[] = (data?.edges ?? []).map((edge) => ({
    id: edge.id,
    sourceId: edge.source_id,
    targetId: edge.target_id,
    predicate: edge.predicate,
    evidenceCount: edge.evidence_count ?? 0,
  }));
  const nameOf = (id: string) => data?.nodes.find((node) => node.id === id)?.name || id.slice(0, 20);
  const definitions = new Map(schema.predicates.map((term) => [term.name, term] as const));

  return (
    <section className="panel" aria-label="Graph navigation">
      <div className="panel-head">
        <h2>Graph</h2>
        <span className="tag">
          {nodes.length} nodes · {edges.length} edges
          {data?.total !== undefined && ` of ${data.total}`}
        </span>
      </div>
      <div className="panel-body">
        {isLoading && <p className="status">Loading graph…</p>}
        {error && <p className="status error">{error.message}</p>}
        {data && (
          <>
            <div className="graph-tools">
              <strong title={data.title}>{data.title}</strong>
              {filters && (
                <>
                  <label>
                    Hops{" "}
                    <select aria-label="Traversal hops" value={filters.hops} onChange={(event) => filters.onHops(Number(event.target.value))}>
                      {[1, 2, 3].map((hops) => (
                        <option key={hops} value={hops}>{hops}</option>
                      ))}
                    </select>
                  </label>
                  <select aria-label="Relationship filter" value={filters.predicate} onChange={(event) => filters.onPredicate(event.target.value)}>
                    <option value="">All links</option>
                    {schema.predicates.map((term) => (
                      <option key={term.name} value={term.name}>{term.name}</option>
                    ))}
                  </select>
                  <Hint title="Hops controls how far the traversal travels from the current seeds; the relationship filter keeps only links with that predicate." />
                </>
              )}
              <Hint title="Click a node to inspect it; double-click to expand its neighborhood; drag a node to pin it." />
            </div>
            {nodes.length > 0 ? (
              <div className="canvas">
                <DefaultSvgGraphCanvas
                  nodes={nodes}
                  edges={edges}
                  selectedNodeId={selectedNodeId}
                  selectedEdgeId={selectedEdgeId}
                  layout="force"
                  spread={1}
                  onSelectNode={onSelectNode}
                  onSelectEdge={onSelectEdge}
                  onDoubleClickNode={onExpandNode}
                />
              </div>
            ) : (
              <p className="status">This query returned rows but no drawable graph. Project node/edge ids to draw results.</p>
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
                      title={`${nameOf(edge.sourceId)} → ${nameOf(edge.targetId)}`}
                    >
                      <span className="mono tag">{edge.predicate}</span>
                      <span>{`${nameOf(edge.sourceId)} → ${nameOf(edge.targetId)}`}</span>
                      {definitions.has(edge.predicate) && <Hint title={definitions.get(edge.predicate)!.definition} />}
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
            {data.nextCursor && (
              <div className="pager">
                <button type="button" onClick={onNextPage}>
                  <ChevronRight size={13} /> Next page
                </button>
                <button type="button" onClick={onResetPage}>
                  <ChevronLeft size={13} /> First page
                </button>
                <span>More nodes match this view.</span>
              </div>
            )}
          </>
        )}
      </div>
    </section>
  );
}
