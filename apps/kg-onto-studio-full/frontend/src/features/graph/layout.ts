import type { GraphCanvasEdge, GraphCanvasNode, GraphLayoutMode } from "./types";

export interface Point2D {
  x: number;
  y: number;
}

function hashSeed(input: string): number {
  let h = 2166136261;
  for (let i = 0; i < input.length; i += 1) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0) / 4294967295;
}

/**
 * Pure deterministic layout engine for the built-in SVG fallback renderer.
 * Supports force-directed, radial (seed/hub-centered), and grid arrangements.
 */
export function computeGraphLayout(
  nodes: GraphCanvasNode[],
  edges: GraphCanvasEdge[],
  mode: GraphLayoutMode,
  spread: number,
  width = 960,
  height = 620,
): Map<string, Point2D> {
  const positions = new Map<string, Point2D>();
  const n = nodes.length;
  if (n === 0) return positions;

  const cx = width / 2;
  const cy = height / 2;
  const scale = Math.max(0.5, Math.min(2.2, spread));

  if (mode === "grid") {
    const cols = Math.max(1, Math.ceil(Math.sqrt(n * (width / height))));
    const rows = Math.ceil(n / cols);
    const stepX = 145 * scale;
    const stepY = 105 * scale;
    const startX = cx - ((cols - 1) * stepX) / 2;
    const startY = cy - ((rows - 1) * stepY) / 2;
    const sorted = [...nodes].sort((a, b) =>
      a.primaryClass === b.primaryClass
        ? a.label.localeCompare(b.label)
        : a.primaryClass.localeCompare(b.primaryClass),
    );
    sorted.forEach((node, idx) => {
      const col = idx % cols;
      const row = Math.floor(idx / cols);
      positions.set(node.id, { x: startX + col * stepX, y: startY + row * stepY });
    });
    return positions;
  }

  if (mode === "radial") {
    const seeds = nodes.filter((nd) => nd.isSeed);
    const ordered = [...nodes].sort((a, b) => {
      if (a.isSeed !== b.isSeed) return a.isSeed ? -1 : 1;
      if (a.isStructural !== b.isStructural) return a.isStructural ? 1 : -1;
      return b.degree - a.degree || a.label.localeCompare(b.label);
    });
    const centerCount = Math.min(seeds.length || 1, ordered.length);
    const innerRing = ordered.slice(0, centerCount);
    const outer = ordered.slice(centerCount);

    innerRing.forEach((node, idx) => {
      if (centerCount === 1) {
        positions.set(node.id, { x: cx, y: cy });
      } else {
        const angle = (idx / centerCount) * Math.PI * 2;
        const r = 68 * scale;
        positions.set(node.id, { x: cx + Math.cos(angle) * r, y: cy + Math.sin(angle) * r });
      }
    });

    const ringCapacity = 14;
    outer.forEach((node, idx) => {
      const ring = Math.floor(idx / ringCapacity) + 1;
      const posInRing = idx % ringCapacity;
      const countInRing = Math.min(ringCapacity, outer.length - (ring - 1) * ringCapacity);
      const angle = (posInRing / Math.max(1, countInRing)) * Math.PI * 2 - Math.PI / 2;
      const radius = (155 + (ring - 1) * 110) * scale;
      positions.set(node.id, {
        x: cx + Math.cos(angle) * radius,
        y: cy + Math.sin(angle) * radius,
      });
    });
    return positions;
  }

  // Force-directed (Fruchterman-Reingold style, deterministic initial circle)
  const xs = new Float64Array(n);
  const ys = new Float64Array(n);
  const dx = new Float64Array(n);
  const dy = new Float64Array(n);
  const idxMap = new Map<string, number>();

  const initRadius = Math.max(120, Math.min(280, n * 16)) * scale;
  nodes.forEach((node, i) => {
    idxMap.set(node.id, i);
    const angle = (i / n) * Math.PI * 2 + hashSeed(node.id) * 0.25;
    const jitter = 0.85 + hashSeed(`${node.id}:r`) * 0.3;
    xs[i] = cx + Math.cos(angle) * initRadius * jitter;
    ys[i] = cy + Math.sin(angle) * initRadius * jitter;
  });

  const edgePairs: Array<[number, number, boolean]> = [];
  for (const edge of edges) {
    const s = idxMap.get(edge.sourceId);
    const t = idxMap.get(edge.targetId);
    if (s !== undefined && t !== undefined && s !== t) {
      edgePairs.push([s, t, Boolean(edge.isStructural)]);
    }
  }

  const area = width * height * scale * scale;
  const k = Math.max(55, Math.sqrt(area / Math.max(1, n)) * 0.65);
  const iterations = n > 120 ? 55 : 95;
  let temp = Math.min(width, height) * 0.18 * scale;

  for (let iter = 0; iter < iterations; iter += 1) {
    dx.fill(0);
    dy.fill(0);

    // Pairwise repulsion
    for (let i = 0; i < n; i += 1) {
      for (let j = i + 1; j < n; j += 1) {
        const vx = xs[i] - xs[j];
        const vy = ys[i] - ys[j];
        const distSq = vx * vx + vy * vy + 0.01;
        const dist = Math.sqrt(distSq);
        const force = (k * k) / dist;
        const fx = (vx / dist) * force;
        const fy = (vy / dist) * force;
        dx[i] += fx;
        dy[i] += fy;
        dx[j] -= fx;
        dy[j] -= fy;
      }
    }

    // Spring attraction along edges
    for (const [s, t, isStruct] of edgePairs) {
      const vx = xs[s] - xs[t];
      const vy = ys[s] - ys[t];
      const dist = Math.sqrt(vx * vx + vy * vy) + 0.01;
      const ideal = isStruct ? k * 1.15 : k * 0.9;
      const force = ((dist * dist) / ideal) * (isStruct ? 0.55 : 1.0);
      const fx = (vx / dist) * force;
      const fy = (vy / dist) * force;
      dx[s] -= fx;
      dy[s] -= fy;
      dx[t] += fx;
      dy[t] += fy;
    }

    // Gentle centering gravity
    for (let i = 0; i < n; i += 1) {
      dx[i] += (cx - xs[i]) * 0.06;
      dy[i] += (cy - ys[i]) * 0.06;

      const disp = Math.sqrt(dx[i] * dx[i] + dy[i] * dy[i]) + 0.01;
      const step = Math.min(disp, temp);
      xs[i] += (dx[i] / disp) * step;
      ys[i] += (dy[i] / disp) * step;
    }
    temp *= 0.94;
  }

  nodes.forEach((node, i) => {
    positions.set(node.id, { x: xs[i], y: ys[i] });
  });
  return positions;
}
