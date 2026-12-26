import type { OntologyDict } from "../../api/types";
import { classColor } from "../../lib/utils";
import { computeClassDepths } from "./schemaUtils";

interface SchemaDiagramProps {
  ontology: OntologyDict;
  selectedClass: string | null;
  selectedRelation: string | null;
  onSelectClass: (name: string | null) => void;
  onSelectRelation: (name: string | null) => void;
}

interface NodePos {
  name: string;
  x: number;
  y: number;
  width: number;
  height: number;
}

export function SchemaDiagram({
  ontology,
  selectedClass,
  selectedRelation,
  onSelectClass,
  onSelectRelation,
}: SchemaDiagramProps) {
  const entityNames = Object.keys(ontology.entities);
  if (entityNames.length === 0) {
    return (
      <div className="flex h-64 flex-col items-center justify-center rounded-xl border border-dashed border-slate-700/80 bg-slate-900/40 px-6 text-center">
        <p className="text-sm font-medium text-slate-300">Schema-less mode (no entity classes)</p>
        <p className="mt-1 max-w-md text-xs text-slate-400">
          Add an entity class or pick a preset to visualize inheritance hierarchies and typed
          relation domains/ranges.
        </p>
      </div>
    );
  }

  const depths = computeClassDepths(ontology.entities);
  const byLayer = new Map<number, string[]>();
  for (const name of entityNames) {
    const d = depths[name] ?? 0;
    const list = byLayer.get(d) ?? [];
    list.push(name);
    byLayer.set(d, list);
  }

  const layers = [...byLayer.keys()].sort((a, b) => a - b);
  const maxLayerSize = Math.max(...layers.map((l) => (byLayer.get(l) ?? []).length), 1);

  const nodeWidth = 136;
  const nodeHeight = 40;
  const colGap = 185;
  const rowGap = 110;
  const padX = 95;
  const padY = 64;

  const width = Math.max(520, maxLayerSize * colGap + padX * 2 - (colGap - nodeWidth));
  const height = Math.max(250, layers.length * rowGap + padY * 2);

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

  // Inheritance edges (child -> parent)
  const inheritEdges: Array<{ child: string; parent: string }> = [];
  for (const [child, spec] of Object.entries(ontology.entities)) {
    for (const parent of spec.parents ?? []) {
      if (posMap.has(child) && posMap.has(parent)) {
        inheritEdges.push({ child, parent });
      }
    }
  }

  // Relation edges grouped by (domain, range) so parallel relations curve cleanly without overlap
  const pairGroups = new Map<string, string[]>();
  for (const [relName, spec] of Object.entries(ontology.relations)) {
    if (spec.domain && spec.range && posMap.has(spec.domain) && posMap.has(spec.range)) {
      const pairKey =
        spec.domain <= spec.range
          ? `${spec.domain}::${spec.range}`
          : `${spec.range}::${spec.domain}`;
      const list = pairGroups.get(pairKey) ?? [];
      list.push(relName);
      pairGroups.set(pairKey, list);
    }
  }

  return (
    <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-950/70 p-3">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="mx-auto block h-auto w-full max-w-3xl select-none"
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
        {inheritEdges.map(({ child, parent }) => {
          const from = posMap.get(child)!;
          const to = posMap.get(parent)!;
          const x1 = from.x;
          const y1 = from.y - from.height / 2;
          const x2 = to.x;
          const y2 = to.y + to.height / 2 + 2;
          const midX = (x1 + x2) / 2;
          const midY = (y1 + y2) / 2;
          return (
            <g key={`isa-${child}-${parent}`}>
              <line
                x1={x1}
                y1={y1}
                x2={x2}
                y2={y2}
                stroke="#38bdf8"
                strokeWidth="1.6"
                strokeDasharray="5 4"
                markerEnd="url(#arrow-isa)"
              />
              <rect
                x={midX - 20}
                y={midY - 9}
                width="40"
                height="18"
                rx="4"
                fill="#0f172a"
                stroke="#0284c7"
                strokeOpacity="0.5"
              />
              <text
                x={midX}
                y={midY + 4}
                textAnchor="middle"
                className="fill-sky-300 text-[10px] font-medium"
              >
                is-a
              </text>
            </g>
          );
        })}

        {/* Relation edges */}
        {[...pairGroups.entries()].flatMap(([, relNames]) =>
          relNames.map((relName, idx) => {
            const spec = ontology.relations[relName];
            const from = posMap.get(spec.domain!)!;
            const to = posMap.get(spec.range!)!;
            const isSelected = selectedRelation === relName;
            const stroke = isSelected ? "#818cf8" : "#64748b";
            const marker = isSelected ? "url(#arrow-rel-active)" : "url(#arrow-rel)";

            // Self-loop relation (e.g., Component -> Component)
            if (spec.domain === spec.range) {
              const loopSpan = 34 + idx * 24;
              const startX = from.x + from.width / 2 - 14;
              const startY = from.y - from.height / 2;
              const endX = from.x + from.width / 2;
              const endY = from.y + 4;
              const cp1x = from.x + from.width / 2 + loopSpan;
              const cp1y = from.y - from.height / 2 - loopSpan;
              const cp2x = from.x + from.width / 2 + loopSpan + 16;
              const cp2y = from.y + loopSpan * 0.6;
              const labelX = from.x + from.width / 2 + loopSpan + 8;
              const labelY = from.y - 4 - idx * 14;
              return (
                <g
                  key={`rel-${relName}`}
                  className="cursor-pointer"
                  onClick={() => onSelectRelation(isSelected ? null : relName)}
                >
                  <path
                    d={`M ${startX} ${startY} C ${cp1x} ${cp1y}, ${cp2x} ${cp2y}, ${endX} ${endY}`}
                    fill="none"
                    stroke={stroke}
                    strokeWidth={isSelected ? 2.2 : 1.5}
                    markerEnd={marker}
                  />
                  <text
                    x={labelX}
                    y={labelY}
                    textAnchor="start"
                    className={
                      isSelected
                        ? "fill-indigo-300 text-[10px] font-semibold"
                        : "fill-slate-300 text-[10px] font-medium"
                    }
                  >
                    {relName}
                  </text>
                </g>
              );
            }

            // Curved directed edge between two classes
            const dx = to.x - from.x;
            const dy = to.y - from.y;
            const dist = Math.hypot(dx, dy) || 1;
            const ux = dx / dist;
            const uy = dy / dist;
            const padStart = Math.abs(ux) > Math.abs(uy) ? from.width / 2 + 4 : from.height / 2 + 4;
            const padEnd = Math.abs(ux) > Math.abs(uy) ? to.width / 2 + 6 : to.height / 2 + 6;
            const sx = from.x + ux * padStart;
            const sy = from.y + uy * padStart;
            const ex = to.x - ux * padEnd;
            const ey = to.y - uy * padEnd;

            const spread = (idx - (relNames.length - 1) / 2) * 32;
            const nx = -uy;
            const ny = ux;
            const cx = (sx + ex) / 2 + nx * spread;
            const cy = (sy + ey) / 2 + ny * spread;
            const lx = 0.25 * sx + 0.5 * cx + 0.25 * ex;
            const ly = 0.25 * sy + 0.5 * cy + 0.25 * ey;

            return (
              <g
                key={`rel-${relName}`}
                className="cursor-pointer"
                onClick={() => onSelectRelation(isSelected ? null : relName)}
              >
                <path
                  d={`M ${sx} ${sy} Q ${cx} ${cy} ${ex} ${ey}`}
                  fill="none"
                  stroke={stroke}
                  strokeWidth={isSelected ? 2.2 : 1.5}
                  markerEnd={marker}
                />
                <rect
                  x={lx - relName.length * 3.1 - 6}
                  y={ly - 9}
                  width={relName.length * 6.2 + 12}
                  height="17"
                  rx="4"
                  fill="#0f172a"
                  stroke={isSelected ? "#6366f1" : "#334155"}
                  strokeWidth="1"
                />
                <text
                  x={lx}
                  y={ly + 3}
                  textAnchor="middle"
                  className={
                    isSelected
                      ? "fill-indigo-200 text-[10px] font-semibold"
                      : "fill-slate-300 text-[10px] font-medium"
                  }
                >
                  {relName}
                </text>
              </g>
            );
          }),
        )}

        {/* Entity class nodes */}
        {entityNames.map((name) => {
          const pos = posMap.get(name)!;
          const color = classColor(name);
          const isSelected = selectedClass === name;
          return (
            <g
              key={`cls-${name}`}
              className="cursor-pointer"
              onClick={() => onSelectClass(isSelected ? null : name)}
            >
              <rect
                x={pos.x - pos.width / 2}
                y={pos.y - pos.height / 2}
                width={pos.width}
                height={pos.height}
                rx="10"
                fill="#0f172a"
                stroke={isSelected ? "#ffffff" : color.hex}
                strokeWidth={isSelected ? 2.4 : 1.8}
              />
              <circle cx={pos.x - pos.width / 2 + 16} cy={pos.y} r="5" fill={color.hex} />
              <text
                x={pos.x + 6}
                y={pos.y + 4}
                textAnchor="middle"
                className="fill-slate-100 text-[12px] font-semibold"
              >
                {name}
              </text>
            </g>
          );
        })}
      </svg>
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
        <span>Click any class or relation to highlight in editor</span>
      </div>
    </div>
  );
}
