/** Entity/chunk graph: live force-directed layout with mouse navigation. */

import { useEffect, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";

import type { RunResult, Selection } from "../api/types";
import { fitView, forceTick, layoutGraph, truncate, worldVisible } from "../lib/text";
import type { Point } from "../lib/text";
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

type DragState =
  | {
      kind: "pan";
      startClientX: number;
      startClientY: number;
      startVb: Point;
      originX: number;
      originY: number;
      moved: boolean;
    }
  | { kind: "node"; nodeId: string; moved: boolean }
  | { kind: "edge"; edgeId: string; moved: boolean };

function clamp(value: number, minimum: number, maximum: number): number {
  return Math.min(maximum, Math.max(minimum, value));
}

export function GraphView({ result, hiddenClasses, onSelect, selection }: GraphViewProps) {
  const [showChunks, setShowChunks] = useState(false);
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const [overrides, setOverrides] = useState<Record<string, Point>>({});
  const [hovered, setHovered] = useState<string | null>(null);
  const [, setFrame] = useState(0);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const canvasRef = useRef<HTMLDivElement | null>(null);
  const drag = useRef<DragState | null>(null);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const pinch = useRef<{
    startDist: number;
    startMidVb: Point;
    origin: { x: number; y: number; k: number };
  } | null>(null);
  const positionsRef = useRef<Map<string, Point>>(new Map());
  const velocitiesRef = useRef<Map<string, Point>>(new Map());
  const nodesRef = useRef<GraphNodeView[]>([]);
  const linksRef = useRef<GraphLinkView[]>([]);
  const overridesRef = useRef<Record<string, Point>>({});
  const viewRef = useRef(view);
  viewRef.current = view;
  overridesRef.current = overrides;

  const reducedMotion = useMemo(
    () =>
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches,
    [],
  );
  const reducedMotionRef = useRef(reducedMotion);
  reducedMotionRef.current = reducedMotion;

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

    return {
      nodes,
      links,
      byId: new Map(nodes.map((node) => [node.id, node])),
    };
  }, [result, hiddenClasses, showChunks]);

  const rafRef = useRef<number | null>(null);
  const alphaRef = useRef(0);

  function stepLoop() {
    const nodes = nodesRef.current;
    if (nodes.length === 0 || reducedMotionRef.current) {
      rafRef.current = null;
      return;
    }
    const bodies = nodes.map((node) => ({
      id: node.id,
      radius: node.radius,
      pinned: overridesRef.current[node.id] !== undefined,
    }));
    for (let step = 0; step < 2; step += 1) {
      forceTick(positionsRef.current, velocitiesRef.current, bodies, linksRef.current, {
        width: WIDTH,
        height: HEIGHT,
        alpha: alphaRef.current,
      });
    }
    alphaRef.current *= 0.93;
    setFrame((frame) => frame + 1);
    if (alphaRef.current > 0.02) {
      rafRef.current = requestAnimationFrame(stepLoop);
    } else {
      alphaRef.current = 0;
      rafRef.current = null;
    }
  }

  function heat(value = 1) {
    if (reducedMotionRef.current) return;
    alphaRef.current = Math.max(alphaRef.current, value);
    if (rafRef.current === null) {
      rafRef.current = requestAnimationFrame(stepLoop);
    }
  }

  useEffect(() => {
    nodesRef.current = graph?.nodes ?? [];
    linksRef.current = graph?.links ?? [];
    if (!graph || graph.nodes.length === 0) {
      positionsRef.current = new Map();
      setFrame((frame) => frame + 1);
      return;
    }
    positionsRef.current = layoutGraph(
      graph.nodes.map((node) => ({ id: node.id, kind: node.kind, radius: node.radius })),
      graph.links.map((link) => ({ source: link.source, target: link.target })),
      { width: WIDTH, height: HEIGHT },
    );
    velocitiesRef.current = new Map();
    overridesRef.current = {};
    setOverrides({});
    setFrame((frame) => frame + 1);
    if (!reducedMotionRef.current) {
      alphaRef.current = 1;
      if (rafRef.current === null) {
        rafRef.current = requestAnimationFrame(stepLoop);
      }
    }
    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      alphaRef.current = 0;
    };
    // Re-run the deterministic layout only when the graph structure changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [graph]);

  useEffect(() => {
    setView({ x: 0, y: 0, k: 1 });
  }, [result?.run_id]);

  useEffect(
    () => () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    },
    [],
  );

  /** Exact screen-to-viewBox mapping, immune to letterboxing. */
  function viewBoxPoint(clientX: number, clientY: number): Point | null {
    const svg = svgRef.current;
    if (!svg) return null;
    const ctm = svg.getScreenCTM();
    if (!ctm) return null;
    const point = new DOMPoint(clientX, clientY).matrixTransform(ctm.inverse());
    return { x: point.x, y: point.y };
  }

  function worldFromClient(clientX: number, clientY: number): Point | null {
    const vb = viewBoxPoint(clientX, clientY);
    if (!vb) return null;
    const current = viewRef.current;
    return { x: (vb.x - current.x) / current.k, y: (vb.y - current.y) / current.k };
  }

  useEffect(() => {
    // Attached to the canvas wrapper (not just the <svg>) so scrolling
    // anywhere over the graph zooms. Re-attached whenever the graph mounts
    // or rebuilds: on first mount there is no <svg> yet (no result loaded),
    // so an empty-deps effect would silently never attach.
    const canvas = canvasRef.current;
    if (!canvas) return;
    function handleWheel(event: WheelEvent) {
      event.preventDefault();
      const vb = viewBoxPoint(event.clientX, event.clientY);
      if (!vb) return;
      setView((current) => {
        const factor = event.deltaY < 0 ? 1.12 : 0.89;
        const nextK = clamp(current.k * factor, MIN_ZOOM, MAX_ZOOM);
        const ratio = nextK / current.k;
        return {
          k: nextK,
          x: vb.x - (vb.x - current.x) * ratio,
          y: vb.y - (vb.y - current.y) * ratio,
        };
      });
    }
    canvas.addEventListener("wheel", handleWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", handleWheel);
    // viewBoxPoint/setView are ref/stable based.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [graph]);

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

  function focusWorld(point: Point, zoom = Math.max(viewRef.current.k, 1.35)) {
    const nextK = clamp(zoom, MIN_ZOOM, MAX_ZOOM);
    setView({ k: nextK, x: WIDTH / 2 - point.x * nextK, y: HEIGHT / 2 - point.y * nextK });
  }

  function fitAll() {
    if (positionsRef.current.size === 0) {
      setView({ x: 0, y: 0, k: 1 });
      return;
    }
    setView(fitView(positionsRef.current, WIDTH, HEIGHT));
  }

  function replayLayout() {
    const nodes = nodesRef.current;
    const links = linksRef.current;
    if (nodes.length === 0) return;
    positionsRef.current = layoutGraph(
      nodes.map((node) => ({ id: node.id, kind: node.kind, radius: node.radius })),
      links.map((link) => ({ source: link.source, target: link.target })),
      { width: WIDTH, height: HEIGHT },
    );
    velocitiesRef.current = new Map();
    overridesRef.current = {};
    setOverrides({});
    setFrame((frame) => frame + 1);
    alphaRef.current = 1;
    heat(1);
  }

  const selectedEntityId = selection?.kind === "entity" ? selection.id : null;
  const selectedEdgeId = selection?.kind === "edge" ? selection.id : null;
  const selectedChunkId = selection?.kind === "chunk" ? selection.id : null;

  // Keep an externally selected node in view without yanking the camera when
  // the user is already looking at it.
  useEffect(() => {
    if (!selectedEntityId) return;
    const point = positionsRef.current.get(selectedEntityId);
    if (!point) return;
    if (!worldVisible(viewRef.current, point, WIDTH, HEIGHT)) {
      const k = viewRef.current.k;
      setView({ k, x: WIDTH / 2 - point.x * k, y: HEIGHT / 2 - point.y * k });
    }
  }, [selectedEntityId]);

  function position(id: string): Point {
    const override = overrides[id];
    if (override) return override;
    return positionsRef.current.get(id) ?? { x: WIDTH / 2, y: HEIGHT / 2 };
  }

  function handlePointerDown(event: ReactPointerEvent<SVGSVGElement>) {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.current.size === 2) {
      const [first, second] = [...pointers.current.values()];
      if (!first || !second) return;
      const midVb = viewBoxPoint((first.x + second.x) / 2, (first.y + second.y) / 2);
      if (!midVb) return;
      pinch.current = {
        startDist: Math.max(1, Math.hypot(first.x - second.x, first.y - second.y)),
        startMidVb: midVb,
        origin: { ...viewRef.current },
      };
      drag.current = null;
      return;
    }
    if (pointers.current.size > 2) return;
    const target = event.target as Element | null;
    const nodeId = target?.closest?.("[data-node-id]")?.getAttribute("data-node-id");
    if (nodeId) {
      drag.current = { kind: "node", nodeId, moved: false };
      return;
    }
    const edgeId = target?.closest?.("[data-edge-id]")?.getAttribute("data-edge-id");
    if (edgeId) {
      drag.current = { kind: "edge", edgeId, moved: false };
      return;
    }
    const startVb = viewBoxPoint(event.clientX, event.clientY);
    if (!startVb) return;
    drag.current = {
      kind: "pan",
      startClientX: event.clientX,
      startClientY: event.clientY,
      startVb,
      originX: viewRef.current.x,
      originY: viewRef.current.y,
      moved: false,
    };
  }

  function handlePointerMove(event: ReactPointerEvent<SVGSVGElement>) {
    const tracked = pointers.current;
    if (tracked.has(event.pointerId)) {
      tracked.set(event.pointerId, { x: event.clientX, y: event.clientY });
    }
    const activePinch = pinch.current;
    if (tracked.size === 2 && activePinch) {
      const [first, second] = [...tracked.values()];
      if (!first || !second) return;
      const distNow = Math.max(1, Math.hypot(first.x - second.x, first.y - second.y));
      const midNow = viewBoxPoint((first.x + second.x) / 2, (first.y + second.y) / 2);
      if (!midNow) return;
      const nextK = clamp(
        activePinch.origin.k * (distNow / activePinch.startDist),
        MIN_ZOOM,
        MAX_ZOOM,
      );
      const worldX = (activePinch.startMidVb.x - activePinch.origin.x) / activePinch.origin.k;
      const worldY = (activePinch.startMidVb.y - activePinch.origin.y) / activePinch.origin.k;
      setView({ k: nextK, x: midNow.x - worldX * nextK, y: midNow.y - worldY * nextK });
      return;
    }
    const current = drag.current;
    if (!current) return;
    if (current.kind === "pan") {
      const dx = event.clientX - current.startClientX;
      const dy = event.clientY - current.startClientY;
      if (Math.abs(dx) + Math.abs(dy) > 3) current.moved = true;
      const vbNow = viewBoxPoint(event.clientX, event.clientY);
      if (!vbNow) return;
      const originX = current.originX;
      const originY = current.originY;
      const startVb = current.startVb;
      setView((viewState) => ({
        ...viewState,
        x: originX + (vbNow.x - startVb.x),
        y: originY + (vbNow.y - startVb.y),
      }));
      return;
    }
    if (current.kind === "node") {
      if (!tracked.has(event.pointerId)) return;
      current.moved = true;
      const world = worldFromClient(event.clientX, event.clientY);
      if (!world) return;
      setOverrides((existing) => ({ ...existing, [current.nodeId]: world }));
      heat(0.35);
    }
  }

  function handlePointerUp(event: ReactPointerEvent<SVGSVGElement>) {
    pointers.current.delete(event.pointerId);
    if (pinch.current) {
      if (pointers.current.size >= 2) return;
      pinch.current = null;
      if (pointers.current.size === 1) {
        // The remaining finger becomes a fresh pan anchor.
        const remaining = [...pointers.current.values()][0];
        if (remaining) {
          const startVb = viewBoxPoint(remaining.x, remaining.y);
          if (startVb) {
            drag.current = {
              kind: "pan",
              startClientX: remaining.x,
              startClientY: remaining.y,
              startVb,
              originX: viewRef.current.x,
              originY: viewRef.current.y,
              moved: true,
            };
          }
        }
      } else {
        drag.current = null;
      }
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
      return;
    }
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
    if (current.kind === "node") {
      const node = graph?.byId.get(current.nodeId);
      if (!node) return;
      if (node.kind === "chunk" && node.chunkId) {
        onSelect({ kind: "chunk", id: node.chunkId });
      } else if (node.entityId) {
        onSelect({ kind: "entity", id: node.entityId });
      }
      return;
    }
    const link = graph?.links.find((item) => item.id === current.edgeId);
    if (!link) return;
    if (link.kind === "chunk" && link.chunkId) {
      onSelect({ kind: "chunk", id: link.chunkId });
    } else {
      onSelect({ kind: "edge", id: link.id });
    }
  }

  function handleDoubleClick(event: ReactPointerEvent<SVGSVGElement>) {
    const target = event.target as Element | null;
    const nodeId = target?.closest?.("[data-node-id]")?.getAttribute("data-node-id");
    if (nodeId) {
      const point = position(nodeId);
      focusWorld(point);
      return;
    }
    setView({ x: 0, y: 0, k: 1 });
  }

  if (!result) {
    return (
      <Panel title="Concept graph" className="graph-panel" bodyClassName="graph-body">
        <EmptyState title="No graph yet">
          Capture a document, choose a strategy and run the analysis to project entities and
          relations here.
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
      subtitle="Force-directed layout · drag to pan · scroll to zoom · drag nodes to rearrange · double-click to focus."
      className="graph-panel"
      bodyClassName="graph-body"
      actions={
        <div className="graph-actions">
          <Badge tone="neutral">
            {graph.nodes.length} nodes · {graph.links.length} edges
          </Badge>
          <Badge tone="neutral">{Math.round(view.k * 100)}%</Badge>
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
          <button type="button" className="icon-button" title="Fit graph" onClick={fitAll}>
            ⤢
          </button>
          <button
            type="button"
            className="icon-button"
            title="Replay layout"
            onClick={replayLayout}
          >
            ↻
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
      <div className="graph-canvas" ref={canvasRef}>
        <svg
          ref={svgRef}
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          className="graph-svg"
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onPointerCancel={handlePointerUp}
          onDoubleClick={handleDoubleClick}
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
              const sourceRadius = graph.byId.get(link.source)?.radius ?? 10;
              const targetRadius = graph.byId.get(link.target)?.radius ?? 10;
              const dx = target.x - source.x;
              const dy = target.y - source.y;
              const distance = Math.hypot(dx, dy) || 1;
              const ux = dx / distance;
              const uy = dy / distance;
              const shorten =
                distance > sourceRadius + targetRadius + 8
                  ? { source: sourceRadius + 3, target: targetRadius + 7 }
                  : { source: 0, target: 0 };
              const x1 = source.x + ux * shorten.source;
              const y1 = source.y + uy * shorten.source;
              const x2 = target.x - ux * shorten.target;
              const y2 = target.y - uy * shorten.target;
              return (
                <g
                  key={link.id}
                  data-edge-id={link.id}
                  className={`graph-link ${isSelected ? "selected" : ""}`}
                  opacity={dim ? 0.16 : 1}
                  onMouseEnter={() => setHovered(link.id)}
                  onMouseLeave={() => setHovered(null)}
                >
                  <line
                    x1={x1}
                    y1={y1}
                    x2={x2}
                    y2={y2}
                    stroke={isSelected ? "#5eead4" : link.color}
                    strokeWidth={Math.min(4, 1.1 + link.evidenceCount * 0.5)}
                    strokeDasharray={link.kind === "chunk" || link.manual ? "4 3" : undefined}
                    markerEnd={`url(#${isSelected ? "arrow-accent" : "arrow"})`}
                  />
                  {showLabel ? (
                    <text
                      x={(x1 + x2) / 2}
                      y={(y1 + y2) / 2 - 4}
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
                  data-node-id={node.id}
                  className={`graph-node ${node.kind} ${isSelected ? "selected" : ""}`}
                  opacity={dim ? 0.28 : 1}
                  transform={`translate(${point.x} ${point.y})`}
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
                  <text y={node.radius + 12} textAnchor="middle" className="graph-node-label">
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
