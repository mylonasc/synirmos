import { useEffect, useMemo, useState } from "react";
import { ZoomIn, ZoomOut } from "lucide-react";
import type { OntologyDict } from "../../api/types";
import { classColor, cn } from "../../lib/utils";
import {
  computeClassDepths,
  formatTermList,
  getAncestors,
  getSubclasses,
  toTermList,
} from "./schemaUtils";

interface SchemaDiagramProps {
  ontology: OntologyDict;
  selectedClass: string | null;
  selectedRelation: string | null;
  onSelectClass: (name: string | null) => void;
  onSelectRelation: (name: string | null) => void;
}

type DiagramMode = "focused" | "all" | "taxonomy";

interface NodePos {
  name: string;
  x: number;
  y: number;
  width: number;
  height: number;
}

interface RelArc {
  relName: string;
  from: string;
  to: string;
}

/** Order nodes within each layer so children cluster beneath their primary parent. */
function orderLayersByTaxonomy(
  entityNames: string[],
  entities: OntologyDict["entities"],
  depths: Record<string, number>,
): Map<number, string[]> {
  const byLayer = new Map<number, string[]>();
  for (const name of entityNames) {
    const d = depths[name] ?? 0;
    const list = byLayer.get(d) ?? [];
    list.push(name);
    byLayer.set(d, list);
  }

  const layers = [...byLayer.keys()].sort((a, b) => a - b);
  const rank = new Map<string, number>();

  for (const layer of layers) {
    const names = byLayer.get(layer) ?? [];
    if (layer === 0) {
      names.sort((a, b) => a.localeCompare(b));
    } else {
      names.sort((a, b) => {
        const pa = (entities[a]?.parents ?? [])[0] ?? "";
        const pb = (entities[b]?.parents ?? [])[0] ?? "";
        const ra = rank.get(pa) ?? 9999;
        const rb = rank.get(pb) ?? 9999;
        if (ra !== rb) return ra - rb;
        return a.localeCompare(b);
      });
    }
    names.forEach((n, idx) => rank.set(n, idx));
    byLayer.set(layer, names);
  }

  return byLayer;
}

export function SchemaDiagram({
  ontology,
  selectedClass,
  selectedRelation,
  onSelectClass,
  onSelectRelation,
}: SchemaDiagramProps) {
  const entityNames = useMemo(() => Object.keys(ontology.entities), [ontology.entities]);
  const relationCount = Object.keys(ontology.relations).length;
  const isLarge = entityNames.length >= 8 || relationCount >= 10;

  const [mode, setMode] = useState<DiagramMode>(() => (isLarge ? "focused" : "all"));
  const [zoom, setZoom] = useState<number>(100);

  // Auto-switch to clean focused mode when loading a large ontology (e.g. Drammar / Biomedical)
  useEffect(() => {
    setMode(isLarge ? "focused" : "all");
    setZoom(100);
  }, [isLarge, entityNames.length]);

  const layout = useMemo(() => {
    if (entityNames.length === 0) return null;

    const depths = computeClassDepths(ontology.entities);
    const byLayer = orderLayersByTaxonomy(entityNames, ontology.entities, depths);
    const layers = [...byLayer.keys()].sort((a, b) => a - b);
    const maxLayerSize = Math.max(...layers.map((l) => (byLayer.get(l) ?? []).length), 1);

    const compact = maxLayerSize >= 6;
    const nodeWidth = compact ? 124 : 138;
    const nodeHeight = compact ? 34 : 40;
    const colGap = compact ? 142 : 185;
    const rowGap = compact ? 92 : 110;
    const padX = 85;
    const padY = 58;

    const width = Math.max(580, maxLayerSize * colGap + padX * 2 - (colGap - nodeWidth));
    const height = Math.max(240, layers.length * rowGap + padY * 2);

    const posMap = new Map<string, NodePos>();
    layers.forEach((layer, rowIdx) => {
      const names = byLayer.get(layer) ?? [];
      const totalW = (names.length - 1) * colGap;
      const startX = width / 2 - totalW / 2;
      const y = padY + rowIdx * rowGap;
      names.forEach((name, colIdx) => {
        posMap.set(name, {
          name,
          x: startX + colIdx * colGap,
          y,
          width: nodeWidth,
          height: nodeHeight,
        });
      });
    });

    const inheritEdges: Array<{ child: string; parent: string }> = [];
    for (const [child, spec] of Object.entries(ontology.entities)) {
      for (const parent of spec.parents ?? []) {
        if (posMap.has(child) && posMap.has(parent)) {
          inheritEdges.push({ child, parent });
        }
      }
    }

    const allRelArcs: RelArc[] = [];
    for (const [relName, spec] of Object.entries(ontology.relations)) {
      const domains = toTermList(spec.domain).filter((d) => posMap.has(d));
      const ranges = toTermList(spec.range).filter((r) => posMap.has(r));
      for (const from of domains) {
        for (const to of ranges) {
          allRelArcs.push({ relName, from, to });
        }
      }
    }

    return { width, height, posMap, inheritEdges, allRelArcs, compact };
  }, [entityNames, ontology]);

  if (!layout) {
    return (
      <div className="flex h-56 flex-col items-center justify-center rounded-xl border border-dashed border-slate-700/80 bg-slate-900/40 px-6 text-center">
        <p className="text-sm font-medium text-slate-300">Schema-less mode (no entity classes)</p>
        <p className="mt-1 max-w-md text-xs text-slate-400">
          Add an entity class or pick a preset to visualize inheritance hierarchies and typed
          relation domains/ranges.
        </p>
      </div>
    );
  }

  // Decide which relation arcs to display in the current mode
  const visibleArcs = layout.allRelArcs.filter((arc) => {
    if (mode === "taxonomy") return false;
    if (mode === "all") return true;
    // Focused mode: show relations touching selectedClass or matching selectedRelation
    if (selectedRelation) return arc.relName === selectedRelation;
    if (selectedClass) return arc.from === selectedClass || arc.to === selectedClass;
    return false;
  });

  // Group visible arcs by undirected node pair so parallel arcs separate cleanly
  const pairGroups = new Map<string, RelArc[]>();
  for (const arc of visibleArcs) {
    const pairKey = arc.from <= arc.to ? `${arc.from}::${arc.to}` : `${arc.to}::${arc.from}`;
    const list = pairGroups.get(pairKey) ?? [];
    list.push(arc);
    pairGroups.set(pairKey, list);
  }

  // Highlighted neighborhood when a class or relation is selected
  const highlightedNodes = new Set<string>();
  if (selectedClass) {
    highlightedNodes.add(selectedClass);
    for (const a of getAncestors(ontology.entities, selectedClass)) highlightedNodes.add(a);
    for (const sub of getSubclasses(ontology.entities, selectedClass)) highlightedNodes.add(sub);
    for (const arc of visibleArcs) {
      if (arc.from === selectedClass || arc.to === selectedClass) {
        highlightedNodes.add(arc.from);
        highlightedNodes.add(arc.to);
      }
    }
  } else if (selectedRelation) {
    const spec = ontology.relations[selectedRelation];
    if (spec) {
      for (const d of toTermList(spec.domain)) highlightedNodes.add(d);
      for (const r of toTermList(spec.range)) highlightedNodes.add(r);
    }
  }

  const selectedClassSpec = selectedClass ? ontology.entities[selectedClass] : null;
  const selectedRelSpec = selectedRelation ? ontology.relations[selectedRelation] : null;

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-950/75 p-3">
      {/* Diagram toolbar */}
      <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-2.5">
        <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5 text-[11px]">
          <button
            type="button"
            onClick={() => setMode("focused")}
            className={cn(
              "rounded-md px-2.5 py-1 font-medium transition",
              mode === "focused"
                ? "bg-indigo-600/25 text-indigo-200"
                : "text-slate-400 hover:text-slate-200",
            )}
          >
            Focused Relations
          </button>
          <button
            type="button"
            onClick={() => setMode("all")}
            className={cn(
              "rounded-md px-2.5 py-1 font-medium transition",
              mode === "all"
                ? "bg-indigo-600/25 text-indigo-200"
                : "text-slate-400 hover:text-slate-200",
            )}
          >
            All Relations ({relationCount})
          </button>
          <button
            type="button"
            onClick={() => setMode("taxonomy")}
            className={cn(
              "rounded-md px-2.5 py-1 font-medium transition",
              mode === "taxonomy"
                ? "bg-indigo-600/25 text-indigo-200"
                : "text-slate-400 hover:text-slate-200",
            )}
          >
            Taxonomy Only
          </button>
        </div>

        <div className="flex items-center gap-1.5 text-[11px] text-slate-400">
          {mode === "focused" && !selectedClass && !selectedRelation && relationCount > 0 && (
            <span className="mr-2 rounded bg-slate-900 px-2 py-0.5 text-slate-300">
              Click a class to reveal its relations
            </span>
          )}
          <button
            type="button"
            onClick={() => setZoom((z) => Math.max(60, z - 15))}
            aria-label="Zoom out schema diagram"
            className="rounded border border-slate-800 bg-slate-900 p-1 text-slate-300 hover:bg-slate-800"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setZoom(100)}
            className="w-11 rounded border border-slate-800 bg-slate-900 py-0.5 text-center font-mono text-[11px] text-slate-300 hover:bg-slate-800"
          >
            {zoom}%
          </button>
          <button
            type="button"
            onClick={() => setZoom((z) => Math.min(175, z + 15))}
            aria-label="Zoom in schema diagram"
            className="rounded border border-slate-800 bg-slate-900 p-1 text-slate-300 hover:bg-slate-800"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Scrollable SVG canvas */}
      <div className="max-h-[430px] overflow-auto rounded-lg bg-slate-950/60 p-1">
        <svg
          viewBox={`0 0 ${layout.width} ${layout.height}`}
          style={{ width: `${zoom}%`, minWidth: `${Math.round(layout.width * (zoom / 100))}px` }}
          className="mx-auto block h-auto select-none"
          role="img"
          aria-label="Ontology schema diagram"
        >
          <defs>
            <marker
              id="arrow-rel"
              viewBox="0 0 10 10"
              refX="8"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#94a3b8" />
            </marker>
            <marker
              id="arrow-rel-active"
              viewBox="0 0 10 10"
              refX="8"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#818cf8" />
            </marker>
            <marker
              id="arrow-isa"
              viewBox="0 0 10 10"
              refX="8"
              refY="5"
              markerWidth="7"
              markerHeight="7"
              orient="auto"
            >
              <path d="M 1 1 L 9 5 L 1 9 z" fill="#0f172a" stroke="#38bdf8" strokeWidth="1.4" />
            </marker>
          </defs>

          {/* Inheritance edges */}
          {layout.inheritEdges.map(({ child, parent }) => {
            const from = layout.posMap.get(child)!;
            const to = layout.posMap.get(parent)!;
            const dimmed =
              highlightedNodes.size > 0 &&
              !(highlightedNodes.has(child) && highlightedNodes.has(parent));
            const x1 = from.x;
            const y1 = from.y - from.height / 2;
            const x2 = to.x;
            const y2 = to.y + to.height / 2 + 2;
            const midY = (y1 + y2) / 2;
            return (
              <g key={`isa-${child}-${parent}`} opacity={dimmed ? 0.22 : 0.95}>
                <path
                  d={`M ${x1} ${y1} C ${x1} ${midY}, ${x2} ${midY}, ${x2} ${y2}`}
                  fill="none"
                  stroke="#38bdf8"
                  strokeWidth="1.5"
                  strokeDasharray="4 3"
                  markerEnd="url(#arrow-isa)"
                />
              </g>
            );
          })}

          {/* Visible relation arcs */}
          {[...pairGroups.entries()].flatMap(([, arcs]) =>
            arcs.map((arc, idx) => {
              const from = layout.posMap.get(arc.from)!;
              const to = layout.posMap.get(arc.to)!;
              const isSelected = selectedRelation === arc.relName;
              const touchesSelectedClass =
                selectedClass !== null && (arc.from === selectedClass || arc.to === selectedClass);
              const active = isSelected || touchesSelectedClass;
              const stroke = active ? "#818cf8" : "#64748b";
              const marker = active ? "url(#arrow-rel-active)" : "url(#arrow-rel)";

              if (arc.from === arc.to) {
                const loopSpan = 28 + idx * 20;
                const startX = from.x + from.width / 2 - 14;
                const startY = from.y - from.height / 2;
                const endX = from.x + from.width / 2;
                const endY = from.y + 4;
                const cp1x = from.x + from.width / 2 + loopSpan;
                const cp1y = from.y - from.height / 2 - loopSpan;
                const cp2x = from.x + from.width / 2 + loopSpan + 14;
                const cp2y = from.y + loopSpan * 0.55;
                const labelX = from.x + from.width / 2 + loopSpan + 6;
                const labelY = from.y - 4 - idx * 14;
                return (
                  <g
                    key={`rel-${arc.relName}-${arc.from}-${arc.to}-${idx}`}
                    className="cursor-pointer"
                    onClick={() => onSelectRelation(isSelected ? null : arc.relName)}
                  >
                    <path
                      d={`M ${startX} ${startY} C ${cp1x} ${cp1y}, ${cp2x} ${cp2y}, ${endX} ${endY}`}
                      fill="none"
                      stroke={stroke}
                      strokeWidth={active ? 2 : 1.4}
                      markerEnd={marker}
                    />
                    <text
                      x={labelX}
                      y={labelY}
                      textAnchor="start"
                      className={
                        active
                          ? "fill-indigo-300 text-[9.5px] font-semibold"
                          : "fill-slate-300 text-[9.5px] font-medium"
                      }
                    >
                      {arc.relName}
                    </text>
                  </g>
                );
              }

              const dx = to.x - from.x;
              const dy = to.y - from.y;
              const dist = Math.hypot(dx, dy) || 1;
              const ux = dx / dist;
              const uy = dy / dist;
              const padStart =
                Math.abs(ux) > Math.abs(uy) ? from.width / 2 + 4 : from.height / 2 + 4;
              const padEnd = Math.abs(ux) > Math.abs(uy) ? to.width / 2 + 6 : to.height / 2 + 6;
              const sx = from.x + ux * padStart;
              const sy = from.y + uy * padStart;
              const ex = to.x - ux * padEnd;
              const ey = to.y - uy * padEnd;

              const spread = (idx - (arcs.length - 1) / 2) * 28 + (arcs.length === 1 ? 16 : 0);
              const nx = -uy;
              const ny = ux;
              const cx = (sx + ex) / 2 + nx * spread;
              const cy = (sy + ey) / 2 + ny * spread;
              const lx = 0.25 * sx + 0.5 * cx + 0.25 * ex;
              const ly = 0.25 * sy + 0.5 * cy + 0.25 * ey;
              const labelW = arc.relName.length * 5.6 + 10;

              return (
                <g
                  key={`rel-${arc.relName}-${arc.from}-${arc.to}-${idx}`}
                  className="cursor-pointer"
                  onClick={() => onSelectRelation(isSelected ? null : arc.relName)}
                >
                  <path
                    d={`M ${sx} ${sy} Q ${cx} ${cy} ${ex} ${ey}`}
                    fill="none"
                    stroke={stroke}
                    strokeWidth={active ? 2 : 1.3}
                    markerEnd={marker}
                  />
                  <rect
                    x={lx - labelW / 2}
                    y={ly - 8}
                    width={labelW}
                    height="15"
                    rx="4"
                    fill="#0f172a"
                    stroke={active ? "#6366f1" : "#334155"}
                    strokeWidth="1"
                  />
                  <text
                    x={lx}
                    y={ly + 3}
                    textAnchor="middle"
                    className={
                      active
                        ? "fill-indigo-200 text-[9px] font-semibold"
                        : "fill-slate-300 text-[9px] font-medium"
                    }
                  >
                    {arc.relName}
                  </text>
                </g>
              );
            }),
          )}

          {/* Entity class nodes */}
          {entityNames.map((name) => {
            const pos = layout.posMap.get(name)!;
            const color = classColor(name);
            const isSelected = selectedClass === name;
            const dimmed = highlightedNodes.size > 0 && !highlightedNodes.has(name);
            return (
              <g
                key={`cls-${name}`}
                className="cursor-pointer"
                opacity={dimmed ? 0.35 : 1}
                onClick={() => {
                  onSelectRelation(null);
                  onSelectClass(isSelected ? null : name);
                }}
              >
                <rect
                  x={pos.x - pos.width / 2}
                  y={pos.y - pos.height / 2}
                  width={pos.width}
                  height={pos.height}
                  rx="9"
                  fill="#0f172a"
                  stroke={isSelected ? "#ffffff" : color.hex}
                  strokeWidth={isSelected ? 2.4 : 1.7}
                />
                <circle cx={pos.x - pos.width / 2 + 13} cy={pos.y} r="4.5" fill={color.hex} />
                <text
                  x={pos.x + 6}
                  y={pos.y + 3.5}
                  textAnchor="middle"
                  className={cn(
                    "fill-slate-100 font-semibold",
                    layout.compact ? "text-[10.5px]" : "text-[11.5px]",
                  )}
                >
                  {name.length > 15 ? `${name.slice(0, 14)}…` : name}
                </text>
              </g>
            );
          })}
        </svg>
      </div>

      {/* Selected term inspector strip */}
      {(selectedClassSpec || selectedRelSpec) && (
        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-indigo-500/30 bg-indigo-500/10 px-3 py-2 text-xs">
          {selectedClass && selectedClassSpec ? (
            <div className="space-y-0.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-white">{selectedClass}</span>
                {selectedClassSpec.parents && selectedClassSpec.parents.length > 0 && (
                  <span className="rounded bg-sky-500/20 px-1.5 py-0.5 text-[11px] text-sky-200">
                    ↳ {selectedClassSpec.parents.join(", ")}
                  </span>
                )}
                {getSubclasses(ontology.entities, selectedClass).length > 0 && (
                  <span className="text-[11px] text-slate-300">
                    Subclasses: {getSubclasses(ontology.entities, selectedClass).join(", ")}
                  </span>
                )}
              </div>
              {(selectedClassSpec.definition || selectedClassSpec.description) && (
                <p className="text-[11px] text-slate-300">
                  {selectedClassSpec.definition ?? selectedClassSpec.description}
                </p>
              )}
            </div>
          ) : selectedRelation && selectedRelSpec ? (
            <div className="space-y-0.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono font-semibold text-indigo-200">{selectedRelation}</span>
                <span className="text-[11px] text-slate-300">
                  {formatTermList(selectedRelSpec.domain)} → {formatTermList(selectedRelSpec.range)}
                </span>
                {selectedRelSpec.inverse_of && (
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] text-indigo-200">
                    inverse: {selectedRelSpec.inverse_of}
                  </span>
                )}
                {selectedRelSpec.symmetric && (
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] text-emerald-300">
                    symmetric
                  </span>
                )}
                {selectedRelSpec.transitive && (
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] text-amber-300">
                    transitive
                  </span>
                )}
              </div>
              {(selectedRelSpec.definition || selectedRelSpec.description) && (
                <p className="text-[11px] text-slate-300">
                  {selectedRelSpec.definition ?? selectedRelSpec.description}
                </p>
              )}
            </div>
          ) : null}
          <button
            type="button"
            onClick={() => {
              onSelectClass(null);
              onSelectRelation(null);
            }}
            className="text-[11px] font-medium text-indigo-300 hover:text-white"
          >
            Clear selection
          </button>
        </div>
      )}

      {/* Legend */}
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-2 text-[11px] text-slate-400">
        <div className="flex items-center gap-4">
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-0.5 w-4 border-t border-dashed border-sky-400" />
            Subclass (`is-a`)
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-0.5 w-4 bg-slate-400" />
            Typed relation (`domain → range`)
          </span>
        </div>
        <span>
          {entityNames.length} classes · {layout.inheritEdges.length} subclass links ·{" "}
          {visibleArcs.length}/{layout.allRelArcs.length} relation arcs shown
        </span>
      </div>
    </div>
  );
}
