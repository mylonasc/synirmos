/** Entity/chunk graph with deterministic layout, pan, zoom and node dragging. */

import { useEffect, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";

import type { RunResult, Selection } from "../api/types";
import { layoutGraph, truncate } from "../lib/text";
import { Badge, EmptyState, Panel } from "./primitives";

const WIDTH = 920;
const HEIGHT = 480;
const MIN_ZOOM = 0.35;
const MAX_ZOOM = 3;

interface GraphNodeView {
  id: string;
  kind: "entity" | "chunk";
  name: string;
  subtitle: string;
  color: string;
  radius: number;
  entityId?: string;
  chunkId?: string;
}

interface GraphLinkView {
  id: string;
  source: string;
  target: string;
  kind: "relation" | "chunk";
  label: string;
  color: string;
  evidenceCount: number;
  manual: boolean;
  chunkId?: string;
}

interface GraphViewProps {
  result: RunResult | null;
  hiddenClasses: Set<string>;
  selection: Selection;
  onSelect: (selection: Selection) => void;
}

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.min(maximum, Math.max(minimum, value));
}

export function GraphView({ result, hiddenClasses, selection, onSelect }: GraphViewProps) {
  const [showChunks, setShowChunks] = useState(false);
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const [overrides, setOverrides] = useState<Record<string, { x: number; y: number }>>({});
  const [hovered, setHovered] = useState<string | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const drag = useRef<{
    kind: "pan" | "node";
    startX: number;
    startY: number;
    originX: number;
    originY: number;
    moved: boolean;
    nodeId?: string;
  } | null>(null);

  const graph = useMemo(() => {
    if (!result) return null;
    const entities = result.entities.filter((item) => !hiddenClasses.has(item.class_id));
    const visible = new Set(entities.map((item) => item.id));
    const classColors = new Map(result.schema.classes.map((item) => [item.id, item.color]));
    const nodes: GraphNodeView[] = entities.map((entity) => ({
      id: entity.id,
      kind: "entity" as const,
      name: entity.name,
      subtitle: entity.class_name,
      color: classColors.get(entity.class_id) ?? "#7dd3fc",
      radius: 9 + Math.min(17, Math.sqrt(Math.max(1, entity.mention_count)) * 5.5),
      entityId: entity.id,
    }));

    const chunkIds = new Set<string>();
    if (showChunks) {
      for (const chunk of result.chunks) {
        chunkIds.add(chunk.id);
        nodes.push({
          id: `chunk:${chunk.id}`,
          kind: "chunk",
          name: `§${chunk.index + 1}`,
          subtitle: chunk.heading ?? chunk.slug ?? chunk.id,
          color: "#64748b",
          radius: 7,
          chunkId: chunk.id,
        });
      }
    }

    const links: GraphLinkView[] = [];
    const predicateColors = new Map(
      result.schema.predicates.map((item) => [item.id, item.color]),
    );
    const manualRelations = new Set(
      result.relations
        .filter((relation) => relation.source.includes("manual"))
        .map((relation) => relation.id),
    );
    for (const edge of result.graph.edges) {
      if (!visible.has(edge.source) || !visible.has(edge.target)) continue;
      links.push({
        id: edge.id,
        source: edge.source,
        target: edge.target,
        kind: "relation",
        label: edge.predicate_name || edge.predicate_id,
        color: predicateColors.get(edge.predicate_id) ?? "#818cf8",
        evidenceCount: edge.evidence_count,
        manual: edge.relation_ids.some((id) => manualRelations.has(id)),
      });
    }

    if (showChunks) {
      for (const entity of entities) {
        const used = new Set<string>();
        for (const mention of entity.mentions) {
          for (const chunkId of mention.chunk_ids) {
            if (!chunkIds.has(chunkId) || used.has(chunkId)) continue;
            used.add(chunkId);
            links.push({
              id: `chunk-link:${entity.id}:${chunkId}`,
              source: entity.id,
              target: `chunk:${chunkId}`,
              kind: "chunk",
              label: "appears in",
              color: "#475569",
              evidenceCount: 1,
              manual: false,
              chunkId,
            });
          }
        }
      }
    }

    const positions = layoutGraph(
      nodes.map((node) => ({ id: node.id, kind: node.kind, radius: node.radius })),
      links.map((link) => ({ source: link.source, target: link.target })),
      { width: WIDTH, height: HEIGHT },
    );
    return {
      nodes,
      links,
      positions,
      byId: new Map(nodes.map((node) => [node.id, node])),
    };
  }, [result, hiddenClasses, showChunks]);

  const graphKey = `${result?.run_id ?? "none"}:${showChunks}:${[...hiddenClasses]
    .sort()
    .join(",")}`;

  useEffect(() => {
    setOverrides({});
  }, [graphKey]);

  useEffect(() => {
    setView({ x: 0, y: 0, k: 1 });
  }, [result?.run_id]);

  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    function handleWheel(event: WheelEvent) {
      event.preventDefault();
      const rect = svg?.getBoundingClientRect();
      if (!rect || rect.width === 0 || rect.height === 0) return;
      const px = ((event.clientX - rect.left) / rect.width) * WIDTH;
      const py = ((event.clientY - rect.top) / rect.height) * HEIGHT;
      setView((current) => {
        const factor = event.deltaY < 0 ? 1.12 : 0.89;
        const nextK = clamp(current.k * factor, MIN_ZOOM, MAX_ZOOM);
        const ratio = nextK / current.k;
        return {
          k: nextK,
          x: px - (px - current.x) * ratio,
          y: py - (py - current.y) * ratio,
        };
      });
    }
    svg.addEventListener("wheel", handleWheel, { passive: false });
    return () => svg.removeEventListener("wheel", handleWheel);
  }, []);

  function zoomBy(factor: number) {
    setView((current) => {
      const nextK = clamp(current.k * factor, MIN_ZOOM, MAX_ZOOM);
      const ratio = nextK / current.k;
      const cx = WIDTH / 2;
      const cy = HEIGHT / 2;
      return {
        k: nextK,
        x: cx - (cx - current.x) * ratio,
        y: cy - (cy - current.y) * ratio,
      };
    });
  }

  const selectedEntityId = selection?.kind === "entity" ? selection.id : null;
  const selectedEdgeId = selection?.kind === "edge" ? selection.id : null;
  const selectedChunkId = selection?.kind === "chunk" ? selection.id : null;

  function position(id: string): { x: number; y: number } {
    const override = overrides[id];
    if (override) return override;
    return graph?.positions.get(id) ?? { x: WIDTH / 2, y: HEIGHT / 2 };
  }

  function handlePointerDown(event: ReactPointerEvent<SVGSVGElement>) {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = {
      kind: "pan",
      startX: event.clientX,
      startY: event.clientY,
      originX: view.x,
      originY: view.y,
      moved: false,
    };
  }

  function handleNodePointerDown(
    event: ReactPointerEvent<SVGGElement>,
    node: GraphNodeView,
  ) {
    if (event.button !== 0) return;
    event.stopPropagation();
    const point = position(node.id);
    svgRef.current?.setPointerCapture(event.pointerId);
    drag.current = {
      kind: "node",
      startX: event.clientX,
      startY: event.clientY,
      originX: point.x,
      originY: point.y,
      moved: false,
      nodeId: node.id,
    };
  }

  function handlePointerMove(event: ReactPointerEvent<SVGSVGElement>) {
    const current = drag.current;
    if (!current) return;
    const dx = event.clientX - current.startX;
    const dy = event.clientY - current.startY;
    if (Math.abs(dx) + Math.abs(dy) > 3) current.moved = true;
    if (current.kind === "pan") {
      setView((viewState) => ({
        ...viewState,
        x: current.originX + dx,
        y: current.originY + dy,
      }));
      return;
    }
    if (!current.nodeId) return;
    setOverrides((existing) => ({
      ...existing,
      [current.nodeId as string]: {
        x: current.originX + dx / view.k,
        y: current.originY + dy / view.k,
      },
    }));
  }

  function handlePointerUp(event: ReactPointerEvent<SVGSVGElement>) {
    const current = drag.current;
    drag.current = null;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    if (!current || current.moved) return;
    if (current.kind === "pan") {
      onSelect(null);
      return;
    }
    const node = current.nodeId ? graph?.byId.get(current.nodeId) : undefined;
    if (!node) return;
    if (node.kind === "chunk" && node.chunkId) {
      onSelect({ kind: "chunk", id: node.chunkId });
    } else if (node.entityId) {
      onSelect({ kind: "entity", id: node.entityId });
    }
  }

  if (!result) {
    return (
      <Panel title="Concept graph" className="graph-panel" bodyClassName="graph-body">
        <EmptyState title="No graph yet">
          Capture a document, choose a strategy and run the analysis to project entities
          and relations here.
        </EmptyState>
      </Panel>
    );
  }

  if (!graph || graph.nodes.length === 0) {
    return (
      <Panel
        title="Concept graph"
        className="graph-panel"
        bodyClassName="graph-body"
        actions={<Badge tone="neutral">0 nodes</Badge>}
      >
        <EmptyState title="Nothing to draw">
          No entities survived the current schema and class filters.
        </EmptyState>
      </Panel>
    );
  }

  const hoveredLink = hovered ? graph.links.find((link) => link.id === hovered) : undefined;

  return (
    <Panel
      title="Concept graph"
      subtitle="Resolved clusters as nodes; predicates as edges."
      className="graph-panel"
      bodyClassName="graph-body"
      actions={
        <div className="graph-actions">
          <Badge tone="neutral">
            {graph.nodes.length} nodes · {graph.links.length} edges
          </Badge>
          <label className="inline-check">
            <input
              type="checkbox"
              checked={showChunks}
              onChange={(event) => setShowChunks(event.target.checked)}
            />
            chunks
          </label>
          <button type="button" className="icon-button" title="Zoom in" onClick={() => zoomBy(1.2)}>
            +
          </button>
          <button type="button" className="icon-button" title="Zoom out" onClick={() => zoomBy(0.83)}>
            −
          </button>
          <button
            type="button"
            className="icon-button"
            title="Reset view"
            onClick={() => setView({ x: 0, y: 0, k: 1 })}
          >
            ⌂
          </button>
        </div>
      }
    >
      <div className="graph-canvas">
        <svg
          ref={svgRef}
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          className="graph-svg"
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
        >
          <defs>
            <marker
              id="arrow"
              viewBox="0 0 10 10"
              refX="9"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 0 L 10 5 L 0 10 z" fill="#64748b" />
            </marker>
            <marker
              id="arrow-accent"
              viewBox="0 0 10 10"
              refX="9"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 0 L 10 5 L 0 10 z" fill="#5eead4" />
            </marker>
          </defs>
          <g transform={`translate(${view.x} ${view.y}) scale(${view.k})`}>
            {graph.links.map((link) => {
              const source = position(link.source);
              const target = position(link.target);
              const isSelected = selectedEdgeId === link.id;
              const adjacency =
                !selectedEntityId ||
                link.source === selectedEntityId ||
                link.target === selectedEntityId;
              const dim = selectedEdgeId
                ? !isSelected
                : selectedEntityId
                  ? !adjacency
                  : false;
              const showLabel =
                isSelected || hovered === link.id || (adjacency && selectedEntityId !== null);
              return (
                <g
                  key={link.id}
                  className={`graph-link ${isSelected ? "selected" : ""}`}
                  opacity={dim ? 0.16 : 1}
                  onMouseEnter={() => setHovered(link.id)}
                  onMouseLeave={() => setHovered(null)}
                  onClick={(event) => {
                    event.stopPropagation();
                    if (link.kind === "chunk" && link.chunkId) {
                      onSelect({ kind: "chunk", id: link.chunkId });
                    } else {
                      onSelect({ kind: "edge", id: link.id });
                    }
                  }}
                >
                  <line
                    x1={source.x}
                    y1={source.y}
                    x2={target.x}
                    y2={target.y}
                    stroke={isSelected ? "#5eead4" : link.color}
                    strokeWidth={Math.min(4, 1.1 + link.evidenceCount * 0.5)}
                    strokeDasharray={link.kind === "chunk" || link.manual ? "4 3" : undefined}
                    markerEnd={`url(#${isSelected ? "arrow-accent" : "arrow"})`}
                  />
                  {showLabel ? (
                    <text
                      x={(source.x + target.x) / 2}
                      y={(source.y + target.y) / 2 - 4}
                      textAnchor="middle"
                      className="graph-edge-label"
                    >
                      {truncate(link.label, 22)}
                    </text>
                  ) : null}
                  <title>
                    {link.label}
                    {link.kind === "relation"
                      ? ` · ${link.evidenceCount} evidence span${link.evidenceCount === 1 ? "" : "s"}`
                      : ""}
                  </title>
                </g>
              );
            })}
            {graph.nodes.map((node) => {
              const point = position(node.id);
              const isSelected = node.entityId
                ? node.entityId === selectedEntityId
                : node.chunkId === selectedChunkId;
              const connected =
                !selectedEntityId ||
                node.entityId === selectedEntityId ||
                graph.links.some(
                  (link) =>
                    (link.source === selectedEntityId && link.target === node.id) ||
                    (link.target === selectedEntityId && link.source === node.id),
                );
              const dim = Boolean(selectedEntityId) && !connected;
              return (
                <g
                  key={node.id}
                  className={`graph-node ${node.kind} ${isSelected ? "selected" : ""}`}
                  opacity={dim ? 0.28 : 1}
                  transform={`translate(${point.x} ${point.y})`}
                  onPointerDown={(event) => handleNodePointerDown(event, node)}
                >
                  {node.kind === "chunk" ? (
                    <rect
                      x={-node.radius}
                      y={-node.radius}
                      width={node.radius * 2}
                      height={node.radius * 2}
                      rx={2}
                      fill={isSelected ? "#94a3b8" : node.color}
                    />
                  ) : (
                    <circle
                      r={node.radius}
                      fill={node.color}
                      stroke={isSelected ? "#f8fafc" : "rgba(8, 15, 30, 0.85)"}
                      strokeWidth={isSelected ? 3 : 1.5}
                    />
                  )}
                  <text
                    y={node.radius + 12}
                    textAnchor="middle"
                    className="graph-node-label"
                  >
                    {truncate(node.name, 20)}
                  </text>
                  <title>
                    {node.name} · {node.subtitle}
                  </title>
                </g>
              );
            })}
          </g>
        </svg>
        {hoveredLink && hoveredLink.kind === "relation" ? (
          <div className="graph-hint">
            <strong>{hoveredLink.label}</strong>
            <span>
              {graph.byId.get(hoveredLink.source)?.name} →{" "}
              {graph.byId.get(hoveredLink.target)?.name}
            </span>
          </div>
        ) : null}
        <div className="graph-legend">
          {result.schema.classes
            .filter((item) => !hiddenClasses.has(item.id))
            .slice(0, 8)
            .map((item) => (
              <span key={item.id}>
                <span className="dot" style={{ background: item.color }} />
                {item.name}
              </span>
            ))}
        </div>
      </div>
    </Panel>
  );
}
