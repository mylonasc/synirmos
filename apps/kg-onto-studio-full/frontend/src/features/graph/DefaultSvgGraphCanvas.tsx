import { useEffect, useMemo, useRef, useState } from "react";
import { Download, Maximize2, RotateCcw, ZoomIn, ZoomOut } from "lucide-react";
import { cn } from "../../lib/utils";
import { computeGraphLayout, type Point2D } from "./layout";
import type { GraphCanvasEdge, GraphCanvasProps } from "./types";

const CANVAS_W = 960;
const CANVAS_H = 620;

export function DefaultSvgGraphCanvas({
  nodes,
  edges,
  selectedNodeId,
  selectedEdgeId,
  highlightedNodeIds,
  layout,
  spread,
  onSelectNode,
  onSelectEdge,
  onDoubleClickNode,
}: GraphCanvasProps) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [pinnedPositions, setPinnedPositions] = useState<Map<string, Point2D>>(() => new Map());
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null);

  // Pan & zoom transform
  const [view, setView] = useState({ x: 0, y: 0, scale: 1 });
  const dragRef = useRef<
    | { kind: "pan"; startX: number; startY: number; origX: number; origY: number }
    | {
        kind: "node";
        nodeId: string;
        startX: number;
        startY: number;
        origX: number;
        origY: number;
        moved: boolean;
      }
    | null
  >(null);

  const computedPositions = useMemo(
    () => computeGraphLayout(nodes, edges, layout, spread, CANVAS_W, CANVAS_H),
    [nodes, edges, layout, spread],
  );

  // Clear manual node pins when layout mode or spread changes
  useEffect(() => {
    setPinnedPositions(new Map());
  }, [layout, spread]);

  const positions = useMemo(() => {
    const merged = new Map(computedPositions);
    for (const [id, pt] of pinnedPositions.entries()) {
      if (merged.has(id)) merged.set(id, pt);
    }
    return merged;
  }, [computedPositions, pinnedPositions]);

  function fitToView() {
    if (positions.size === 0) {
      setView({ x: 0, y: 0, scale: 1 });
      return;
    }
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const p of positions.values()) {
      if (p.x < minX) minX = p.x;
      if (p.x > maxX) maxX = p.x;
      if (p.y < minY) minY = p.y;
      if (p.y > maxY) maxY = p.y;
    }
    const pad = 90;
    const spanX = Math.max(120, maxX - minX + pad * 2);
    const spanY = Math.max(120, maxY - minY + pad * 2);
    const scale = Math.max(0.28, Math.min(1.6, Math.min(CANVAS_W / spanX, CANVAS_H / spanY)));
    const midX = (minX + maxX) / 2;
    const midY = (minY + maxY) / 2;
    setView({
      scale,
      x: CANVAS_W / 2 - midX * scale,
      y: CANVAS_H / 2 - midY * scale,
    });
  }

  // Auto-fit when node set changes cleanly
  const nodeSignature = useMemo(() => nodes.map((n) => n.id).join(","), [nodes]);
  useEffect(() => {
    fitToView();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodeSignature, layout]);

  // Neighborhood spotlight: selected node locks its 1-hop neighborhood for easy navigation;
  // hovering previews a neighborhood only when nothing is selected.
  const focusNodeId = selectedNodeId ?? hoveredNodeId;
  const activeNeighborIds = useMemo(() => {
    if (highlightedNodeIds && highlightedNodeIds.size > 0) return highlightedNodeIds;
    if (focusNodeId) {
      const set = new Set<string>([focusNodeId]);
      for (const e of edges) {
        if (e.sourceId === focusNodeId) set.add(e.targetId);
        if (e.targetId === focusNodeId) set.add(e.sourceId);
      }
      return set;
    }
    if (selectedEdgeId) {
      const edge = edges.find((e) => e.id === selectedEdgeId);
      if (edge) return new Set<string>([edge.sourceId, edge.targetId]);
    }
    return null;
  }, [edges, focusNodeId, highlightedNodeIds, selectedEdgeId]);

  // Group parallel edges between same node pair so curves separate cleanly
  const edgeGroups = useMemo(() => {
    const map = new Map<string, GraphCanvasEdge[]>();
    for (const e of edges) {
      const key = e.sourceId <= e.targetId ? `${e.sourceId}::${e.targetId}` : `${e.targetId}::${e.sourceId}`;
      const list = map.get(key) ?? [];
      list.push(e);
      map.set(key, list);
    }
    return map;
  }, [edges]);

  function clientToSvg(clientX: number, clientY: number): Point2D {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect || rect.width === 0 || rect.height === 0) return { x: 0, y: 0 };
    return {
      x: ((clientX - rect.left) / rect.width) * CANVAS_W,
      y: ((clientY - rect.top) / rect.height) * CANVAS_H,
    };
  }

  function handlePointerDownCanvas(e: React.PointerEvent<SVGSVGElement>) {
    if (e.button !== 0) return;
    if ((e.target as Element).closest("[data-graph-interactive='true']")) return;
    onSelectNode(null);
    onSelectEdge(null);
    const pt = clientToSvg(e.clientX, e.clientY);
    dragRef.current = { kind: "pan", startX: pt.x, startY: pt.y, origX: view.x, origY: view.y };
    e.currentTarget.setPointerCapture(e.pointerId);
  }

  function handlePointerDownNode(e: React.PointerEvent, nodeId: string) {
    e.stopPropagation();
    if (e.button !== 0) return;
    const pos = positions.get(nodeId);
    if (!pos) return;
    const pt = clientToSvg(e.clientX, e.clientY);
    dragRef.current = {
      kind: "node",
      nodeId,
      startX: pt.x,
      startY: pt.y,
      origX: pos.x,
      origY: pos.y,
      moved: false,
    };
  }

  function handlePointerMove(e: React.PointerEvent<SVGSVGElement>) {
    const drag = dragRef.current;
    if (!drag) return;
    const pt = clientToSvg(e.clientX, e.clientY);
    const dx = pt.x - drag.startX;
    const dy = pt.y - drag.startY;
    if (drag.kind === "pan") {
      setView((prev) => ({ ...prev, x: drag.origX + dx, y: drag.origY + dy }));
    } else {
      if (!drag.moved && Math.hypot(dx, dy) < 4) return;
      if (!drag.moved) {
        drag.moved = true;
        if (!e.currentTarget.hasPointerCapture(e.pointerId)) {
          e.currentTarget.setPointerCapture(e.pointerId);
        }
      }
      setPinnedPositions((prev) => {
        const next = new Map(prev);
        next.set(drag.nodeId, {
          x: drag.origX + dx / view.scale,
          y: drag.origY + dy / view.scale,
        });
        return next;
      });
    }
  }

  function handlePointerUp(e: React.PointerEvent<SVGSVGElement>) {
    const drag = dragRef.current;
    if (drag) {
      dragRef.current = null;
      if (e.currentTarget.hasPointerCapture(e.pointerId)) {
        e.currentTarget.releasePointerCapture(e.pointerId);
      }
      if (drag.kind === "node" && !drag.moved) {
        onSelectNode(drag.nodeId);
      }
    }
  }

  const hasNodes = nodes.length > 0;

  // Attach a non-passive native wheel listener so scrolling over the graph zooms
  // without simultaneously scrolling the outer page (React's onWheel is passive).
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const onNativeWheel = (e: WheelEvent) => {
      e.preventDefault();
      e.stopPropagation();
      const factor = e.deltaY < 0 ? 1.12 : 0.89;
      const rect = svg.getBoundingClientRect();
      const pt =
        !rect.width || !rect.height
          ? { x: CANVAS_W / 2, y: CANVAS_H / 2 }
          : {
              x: ((e.clientX - rect.left) / rect.width) * CANVAS_W,
              y: ((e.clientY - rect.top) / rect.height) * CANVAS_H,
            };
      setView((prev) => {
        const nextScale = Math.max(0.2, Math.min(3.5, prev.scale * factor));
        const ratio = nextScale / prev.scale;
        return {
          scale: nextScale,
          x: pt.x - (pt.x - prev.x) * ratio,
          y: pt.y - (pt.y - prev.y) * ratio,
        };
      });
    };
    svg.addEventListener("wheel", onNativeWheel, { passive: false });
    return () => svg.removeEventListener("wheel", onNativeWheel);
  }, [hasNodes]);

  function exportSvg() {
    if (!svgRef.current) return;
    const blob = new Blob([svgRef.current.outerHTML], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "synirmos-subgraph.svg";
    link.click();
    URL.revokeObjectURL(url);
  }

  if (nodes.length === 0) {
    return (
      <div className="flex h-[540px] flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/60 px-6 text-center">
        <p className="text-sm font-medium text-slate-300">No graph nodes in current scope</p>
        <p className="mt-1 max-w-md text-xs text-slate-500">
          Ingest a document or sample in Step 2, or relax the document/class/project filters above.
        </p>
      </div>
    );
  }

  return (
    <div className="relative overflow-hidden overscroll-contain rounded-xl border border-slate-800 bg-slate-950">
      {/* Floating canvas controls */}
      <div className="absolute right-3 top-3 z-10 flex items-center gap-1 rounded-lg border border-slate-800 bg-slate-900/90 p-1 shadow-lg backdrop-blur">
        <button
          type="button"
          onClick={() => setView((v) => ({ ...v, scale: Math.min(3.5, v.scale * 1.2) }))}
          title="Zoom in"
          aria-label="Zoom in graph"
          className="rounded p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
        >
          <ZoomIn className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={() => setView((v) => ({ ...v, scale: Math.max(0.2, v.scale * 0.82) }))}
          title="Zoom out"
          aria-label="Zoom out graph"
          className="rounded p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
        >
          <ZoomOut className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={fitToView}
          title="Fit graph to view"
          aria-label="Fit graph to view"
          className="rounded p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
        >
          <Maximize2 className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={() => {
            setPinnedPositions(new Map());
            fitToView();
          }}
          title="Reset pinned node positions"
          aria-label="Reset graph layout"
          className="rounded p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
        >
          <RotateCcw className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={exportSvg}
          title="Export SVG"
          aria-label="Export graph as SVG"
          className="rounded p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
        >
          <Download className="h-3.5 w-3.5" />
        </button>
      </div>

      {/* Subtle helper hint */}
      <div className="pointer-events-none absolute bottom-2.5 left-3 z-10 rounded-md bg-slate-900/80 px-2 py-1 text-[10px] text-slate-400 backdrop-blur">
        Drag background to pan · Scroll to zoom · Drag node to pin · Double-click node to expand ego
      </div>

      <svg
        ref={svgRef}
        viewBox={`0 0 ${CANVAS_W} ${CANVAS_H}`}
        className="block h-[540px] w-full cursor-grab select-none touch-none overscroll-contain active:cursor-grabbing"
        role="img"
        aria-label="Interactive knowledge graph canvas"
        onPointerDown={handlePointerDownCanvas}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
      >
        <defs>
          <marker
            id="kg-arrow"
            viewBox="0 0 10 10"
            refX="8.5"
            refY="5"
            markerWidth="5.5"
            markerHeight="5.5"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b" />
          </marker>
          <marker
            id="kg-arrow-active"
            viewBox="0 0 10 10"
            refX="8.5"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#818cf8" />
          </marker>
        </defs>

        <g transform={`translate(${view.x}, ${view.y}) scale(${view.scale})`}>
          {/* Edges */}
          {[...edgeGroups.entries()].flatMap(([, group]) =>
            group.map((edge, idx) => {
              const from = positions.get(edge.sourceId);
              const to = positions.get(edge.targetId);
              if (!from || !to) return null;

              const isSelected = selectedEdgeId === edge.id;
              const touchesFocus =
                focusNodeId !== null &&
                (edge.sourceId === focusNodeId || edge.targetId === focusNodeId) &&
                (!highlightedNodeIds?.size ||
                  (highlightedNodeIds.has(edge.sourceId) && highlightedNodeIds.has(edge.targetId)));
              const active = isSelected || touchesFocus;
              const dimmed =
                focusNodeId !== null
                  ? !touchesFocus && !isSelected
                  : activeNeighborIds !== null &&
                    !isSelected &&
                    !(activeNeighborIds.has(edge.sourceId) && activeNeighborIds.has(edge.targetId));

              const stroke = active
                ? "#38bdf8"
                : edge.isStructural
                  ? "#475569"
                  : "#64748b";
              const marker = active ? "url(#kg-arrow-active)" : "url(#kg-arrow)";

              // Self-loop
              if (edge.sourceId === edge.targetId) {
                const loop = 28 + idx * 18;
                const d = `M ${from.x + 12} ${from.y - 12} C ${from.x + loop + 20} ${from.y - loop - 20}, ${from.x + loop + 20} ${from.y + loop}, ${from.x + 16} ${from.y + 8}`;
                return (
                  <g
                    key={edge.id}
                    data-graph-interactive="true"
                    className="cursor-pointer"
                    opacity={dimmed ? 0.16 : 0.95}
                    onClick={(ev) => {
                      ev.stopPropagation();
                      onSelectEdge(edge.id);
                    }}
                  >
                    <path
                      d={d}
                      fill="none"
                      stroke={stroke}
                      strokeWidth={active ? 2.2 : 1.4}
                      strokeDasharray={edge.isStructural ? "4 3" : undefined}
                      markerEnd={marker}
                    />
                    <text
                      x={from.x + loop + 22}
                      y={from.y - idx * 12}
                      className="fill-slate-300 text-[9px] font-medium"
                    >
                      {edge.predicate}
                    </text>
                  </g>
                );
              }

              const dx = to.x - from.x;
              const dy = to.y - from.y;
              const dist = Math.hypot(dx, dy) || 1;
              const ux = dx / dist;
              const uy = dy / dist;
              const sx = from.x + ux * 20;
              const sy = from.y + uy * 20;
              const ex = to.x - ux * 22;
              const ey = to.y - uy * 22;

              const spreadCurve =
                group.length === 1 ? 0 : (idx - (group.length - 1) / 2) * 34;
              const cx = (sx + ex) / 2 - uy * spreadCurve;
              const cy = (sy + ey) / 2 + ux * spreadCurve;
              const lx = 0.25 * sx + 0.5 * cx + 0.25 * ex;
              const ly = 0.25 * sy + 0.5 * cy + 0.25 * ey;
              const showLabel = active || edges.length <= 45;

              return (
                <g
                  key={edge.id}
                  data-graph-interactive="true"
                  className="cursor-pointer"
                  opacity={dimmed ? 0.14 : edge.isStructural ? 0.65 : 0.95}
                  onClick={(ev) => {
                    ev.stopPropagation();
                    onSelectEdge(edge.id);
                  }}
                >
                  {/* Wider invisible hit target for easy edge selection */}
                  <path
                    d={`M ${sx} ${sy} Q ${cx} ${cy} ${ex} ${ey}`}
                    fill="none"
                    stroke="transparent"
                    strokeWidth={12}
                  />
                  <path
                    d={`M ${sx} ${sy} Q ${cx} ${cy} ${ex} ${ey}`}
                    fill="none"
                    stroke={stroke}
                    strokeWidth={active ? 2.3 : 1.4}
                    strokeDasharray={edge.isStructural ? "4 3" : undefined}
                    markerEnd={marker}
                  />
                  {showLabel && (
                    <g>
                      <rect
                        x={lx - edge.predicate.length * 2.8 - 5}
                        y={ly - 7.5}
                        width={edge.predicate.length * 5.6 + 10}
                        height="14"
                        rx="3.5"
                        fill="#020617"
                        fillOpacity="0.88"
                        stroke={active ? "#6366f1" : "#334155"}
                        strokeWidth="0.8"
                      />
                      <text
                        x={lx}
                        y={ly + 2.5}
                        textAnchor="middle"
                        className={cn(
                          "text-[8.5px] font-medium",
                          active ? "fill-indigo-200 font-semibold" : "fill-slate-300",
                        )}
                      >
                        {edge.predicate}
                      </text>
                    </g>
                  )}
                </g>
              );
            }),
          )}

          {/* Nodes (paint dimmed background first, then 1-hop neighbors, then selected on top) */}
          {[...nodes]
            .sort((a, b) => {
              const rank = (id: string) =>
                id === selectedNodeId
                  ? 3
                  : focusNodeId !== null && activeNeighborIds?.has(id)
                    ? 2
                    : 1;
              return rank(a.id) - rank(b.id);
            })
            .map((node) => {
              const pos = positions.get(node.id);
              if (!pos) return null;
              const isSelected = selectedNodeId === node.id;
              const isNeighbor =
                !isSelected &&
                focusNodeId !== null &&
                activeNeighborIds !== null &&
                activeNeighborIds.has(node.id);
              const dimmed = activeNeighborIds !== null && !activeNeighborIds.has(node.id);
              const r = node.isStructural
                ? 11
                : Math.min(24, 13 + Math.sqrt(Math.max(0, node.degree)) * 2.4);

              return (
                <g
                  key={node.id}
                  data-graph-interactive="true"
                  data-node-id={node.id}
                  data-selected={isSelected ? "true" : undefined}
                  data-neighbor={isNeighbor ? "true" : undefined}
                  transform={`translate(${pos.x}, ${pos.y})`}
                  className="cursor-pointer"
                  opacity={dimmed ? 0.18 : 1}
                  onPointerDown={(e) => handlePointerDownNode(e, node.id)}
                  onMouseEnter={() => setHoveredNodeId(node.id)}
                  onMouseLeave={() => setHoveredNodeId((prev) => (prev === node.id ? null : prev))}
                  onClick={(e) => {
                    e.stopPropagation();
                    onSelectNode(node.id);
                  }}
                  onDoubleClick={(e) => {
                    e.stopPropagation();
                    onDoubleClickNode?.(node.id);
                  }}
                >
                  {isSelected && (
                    <circle
                      r={r + 6}
                      fill="#f59e0b"
                      fillOpacity="0.14"
                      stroke="#f59e0b"
                      strokeWidth="2.2"
                    />
                  )}
                  {isNeighbor && (
                    <circle
                      r={r + 4}
                      fill="#38bdf8"
                      fillOpacity="0.1"
                      stroke="#38bdf8"
                      strokeOpacity="0.8"
                      strokeWidth="1.6"
                    />
                  )}
                  {node.isSeed && !isSelected && (
                    <circle
                      r={r + 5}
                      fill="none"
                      stroke="#f59e0b"
                      strokeWidth="2"
                      strokeDasharray="3 2"
                    />
                  )}
                  {node.isStructural ? (
                    <rect
                      x={-r}
                      y={-r * 0.8}
                      width={r * 2}
                      height={r * 1.6}
                      rx="4"
                      fill="#0f172a"
                      stroke={isSelected ? "#ffffff" : isNeighbor ? "#38bdf8" : "#64748b"}
                      strokeWidth={isSelected ? 2.6 : isNeighbor ? 2 : 1.5}
                    />
                  ) : (
                    <circle
                      r={r}
                      fill={node.colorHex}
                      fillOpacity={isSelected ? 0.42 : isNeighbor ? 0.34 : 0.22}
                      stroke={isSelected ? "#ffffff" : isNeighbor ? "#e0f2fe" : node.colorHex}
                      strokeWidth={isSelected ? 3 : isNeighbor ? 2.3 : 2}
                    />
                  )}
                  <circle r="3.5" fill={node.colorHex} />
                  <text
                    y={r + 13}
                    textAnchor="middle"
                    className={cn(
                      "text-[10.5px] font-medium",
                      isSelected
                        ? "fill-white font-semibold"
                        : isNeighbor
                          ? "fill-sky-100 font-semibold"
                          : "fill-slate-200",
                    )}
                  >
                    {node.label.length > 22 ? `${node.label.slice(0, 21)}…` : node.label}
                  </text>
                </g>
              );
            })}
        </g>
      </svg>
    </div>
  );
}
