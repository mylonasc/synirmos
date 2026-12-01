/** Deterministic text geometry, highlight marks and graph layout helpers. */

import type {
  Annotation,
  Mention,
  ResolvedEntity,
  RunResult,
  StudioDocument,
} from "../api/types";

export interface LineSpan {
  index: number;
  start: number;
  end: number;
  text: string;
}

/** Split text into renderable lines while keeping absolute character offsets. */
export function buildLines(text: string): LineSpan[] {
  const lines: LineSpan[] = [];
  let start = 0;
  const parts = text.split("\n");
  for (let index = 0; index < parts.length; index += 1) {
    const value = parts[index] ?? "";
    lines.push({ index, start, end: start + value.length, text: value });
    start += value.length + 1;
  }
  return lines;
}

/** Binary search for the line containing a character offset. */
export function lineIndexFor(lines: LineSpan[], char: number): number {
  if (lines.length === 0) return 0;
  let low = 0;
  let high = lines.length - 1;
  while (low < high) {
    const mid = Math.floor((low + high + 1) / 2);
    const line = lines[mid];
    if (line && line.start <= char) low = mid;
    else high = mid - 1;
  }
  return low;
}

export function chunkIndexFor(document: StudioDocument, char: number): number {
  for (let index = 0; index < document.chunks.length; index += 1) {
    const chunk = document.chunks[index];
    if (chunk && chunk.char_start <= char && char < chunk.char_end) return index;
  }
  return Math.max(0, document.chunks.length - 1);
}

export interface TextMark {
  id: string;
  start: number;
  end: number;
  classId: string;
  entityId?: string;
  manual: boolean;
  label: string;
  /** Extracted at the latest run, a manual annotation, or both. */
  origin: "extracted" | "manual" | "mixed";
}

interface MarkSource {
  id: string;
  start: number;
  end: number;
  classId: string;
  label: string;
  manual: boolean;
  entityId?: string;
  origin: TextMark["origin"];
}

function dedupe(markers: MarkSource[]): TextMark[] {
  const seen = new Map<string, MarkSource>();
  for (const marker of markers) {
    const key = `${marker.start}:${marker.end}:${marker.classId}`;
    const existing = seen.get(key);
    if (!existing) {
      seen.set(key, marker);
      continue;
    }
    // A run-applied mark is more informative than a pending annotation.
    if (existing.origin === "manual" && marker.origin !== "manual") {
      seen.set(key, marker);
    }
  }
  return [...seen.values()]
    .sort((left, right) => left.start - right.start || left.end - right.end)
    .map((marker) => ({ ...marker }));
}

/**
 * Merge run mentions with annotations captured after that run. Manual
 * annotations that are already reflected in the result are deduplicated so
 * highlights never stack twice on the same span.
 */
export function buildMarks(
  result: RunResult | null,
  annotations: Annotation[],
  mentionToEntity: Map<string, string>,
): TextMark[] {
  const markers: MarkSource[] = [];
  const annotationEntity = new Map<string, string>();
  if (result) {
    for (const entity of result.entities) {
      for (const mention of entity.mentions) {
        for (const annotationId of mention.annotation_ids) {
          annotationEntity.set(annotationId, entity.id);
        }
      }
    }
  }
  const seenAnnotationIds = new Set<string>();
  if (result) {
    for (const mention of result.mentions) {
      for (const annotationId of mention.annotation_ids) {
        seenAnnotationIds.add(annotationId);
      }
      markers.push(mentionMark(mention, mentionToEntity, annotationEntity));
    }
  }
  for (const annotation of annotations) {
    if (annotation.action !== "add_mention") continue;
    markers.push({
      id: `annotation:${annotation.id}`,
      start: annotation.char_start,
      end: annotation.char_end,
      classId: annotation.class_id,
      label: annotation.name,
      manual: true,
      entityId:
        annotationEntity.get(annotation.id) ??
        findEntityAtMention(result, annotation.char_start, annotation.char_end),
      origin: seenAnnotationIds.has(annotation.id) ? "mixed" : "manual",
    });
  }
  return dedupe(markers);
}

function mentionMark(
  mention: Mention,
  mentionToEntity: Map<string, string>,
  annotationEntity: Map<string, string>,
): MarkSource {
  const manual = mention.source.includes("manual");
  const entityId =
    mentionToEntity.get(mention.id) ??
    [...mention.annotation_ids]
      .map((annotationId) => annotationEntity.get(annotationId))
      .find((value): value is string => Boolean(value));
  return {
    id: `mention:${mention.id}`,
    start: mention.char_start,
    end: mention.char_end,
    classId: mention.class_id,
    label: mention.name,
    manual,
    entityId,
    origin: manual ? "mixed" : "extracted",
  };
}

function findEntityAtMention(
  result: RunResult | null,
  charStart: number,
  charEnd: number,
): string | undefined {
  if (!result) return undefined;
  for (const entity of result.entities) {
    for (const mention of entity.mentions) {
      if (mention.char_start === charStart && mention.char_end === charEnd) {
        return entity.id;
      }
    }
  }
  return undefined;
}

export interface TextSegment {
  start: number;
  end: number;
  text: string;
  mark?: TextMark;
}

export interface SegmentOptions {
  line: LineSpan;
  marks: TextMark[];
  hiddenClasses: Set<string>;
  selectedEntityId?: string;
  evidenceRanges: Array<{ start: number; end: number }>;
  activeEntityId?: string;
}

function overlaps(start: number, end: number, range: { start: number; end: number }): boolean {
  return start < range.end && end > range.start;
}

/**
 * Cut one line at every mark boundary and attach the highest-priority mark to
 * each slice. Crossing highlights therefore render without nesting or losing
 * character offsets.
 */
export function buildSegments(options: SegmentOptions): TextSegment[] {
  const { line, marks, hiddenClasses, selectedEntityId, evidenceRanges, activeEntityId } =
    options;
  const covering = marks.filter(
    (mark) =>
      !hiddenClasses.has(mark.classId) && mark.start < line.end && mark.end > line.start,
  );
  if (covering.length === 0) {
    return line.start === line.end
      ? []
      : [{ start: line.start, end: line.end, text: line.text }];
  }
  const boundaries = new Set<number>([line.start, line.end]);
  for (const mark of covering) {
    boundaries.add(Math.max(line.start, mark.start));
    boundaries.add(Math.min(line.end, mark.end));
  }
  const cuts = [...boundaries].sort((left, right) => left - right);
  const segments: TextSegment[] = [];
  for (let index = 0; index < cuts.length - 1; index += 1) {
    const start = cuts[index] ?? 0;
    const end = cuts[index + 1] ?? 0;
    if (end <= start) continue;
    const candidates = covering.filter((mark) => mark.start <= start && mark.end >= end);
    let best: TextMark | undefined;
    let bestScore = -1;
    for (const mark of candidates) {
      let score = 1;
      if (mark.manual) score += 1;
      if (mark.entityId && mark.entityId === activeEntityId) score += 2;
      if (mark.entityId && mark.entityId === selectedEntityId) score += 6;
      if (evidenceRanges.some((range) => overlaps(start, end, range))) score += 4;
      if (score > bestScore) {
        best = mark;
        bestScore = score;
      }
    }
    segments.push({
      start,
      end,
      text: line.text.slice(start - line.start, end - line.start),
      mark: best,
    });
  }
  return segments;
}

/** Resolved-entity lookup keyed by every member mention id. */
export function mentionEntityMap(entities: ResolvedEntity[]): Map<string, string> {
  const mapping = new Map<string, string>();
  for (const entity of entities) {
    for (const mentionId of entity.mention_ids) mapping.set(mentionId, entity.id);
    for (const memberId of entity.member_ids) mapping.set(memberId, entity.id);
  }
  return mapping;
}

export function entityColor(result: RunResult | null, classId: string, fallback: string): string {
  if (!result) return fallback;
  const found = result.schema.classes.find((item) => item.id === classId);
  return found?.color ?? fallback;
}

export function predicateColor(
  result: RunResult | null,
  predicateId: string,
  fallback: string,
): string {
  if (!result) return fallback;
  const found = result.schema.predicates.find((item) => item.id === predicateId);
  return found?.color ?? fallback;
}

// -- graph layout -----------------------------------------------------------

export interface LayoutNodeInput {
  id: string;
  kind: "entity" | "chunk";
  radius: number;
}

export interface LayoutEdgeInput {
  source: string;
  target: string;
}

export interface Point {
  x: number;
  y: number;
}

export interface LayoutOptions {
  width: number;
  height: number;
  iterations?: number;
}

function hashAngle(id: string): number {
  let hash = 2166136261;
  for (let index = 0; index < id.length; index += 1) {
    hash ^= id.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return ((hash >>> 0) % 100000) / 100000;
}

/**
 * Small deterministic Fruchterman-Reingold layout. It runs synchronously on
 * result changes: the graph is review evidence, not a live physics toy.
 */
export function layoutGraph(
  nodes: LayoutNodeInput[],
  edges: LayoutEdgeInput[],
  options: LayoutOptions,
): Map<string, Point> {
  const positions = new Map<string, Point>();
  const count = nodes.length;
  if (count === 0) return positions;
  const width = options.width;
  const height = options.height;
  const centre = { x: width / 2, y: height / 2 };
  const iterations =
    options.iterations ?? (count > 500 ? 120 : count > 220 ? 200 : 420);
  const area = width * height;
  const k = Math.sqrt(area / count);
  const padding = 46;

  const order = [...nodes].sort((left, right) => left.id.localeCompare(right.id));
  const radius = Math.min(width, height) * 0.34;
  const state = new Map<string, Point & { vx: number; vy: number }>();
  order.forEach((node, index) => {
    const angle =
      (index / Math.max(1, count)) * Math.PI * 2 + hashAngle(node.id) * 0.9;
    const ring = node.kind === "chunk" ? radius * 1.42 : radius;
    state.set(node.id, {
      x: centre.x + Math.cos(angle) * ring * (0.72 + hashAngle(node.id) * 0.5),
      y: centre.y + Math.sin(angle) * ring * (0.72 + hashAngle(node.id) * 0.5),
      vx: 0,
      vy: 0,
    });
  });

  const ids = order.map((node) => node.id);
  const degree = new Map<string, number>();
  for (const edge of edges) {
    if (!state.has(edge.source) || !state.has(edge.target)) continue;
    degree.set(edge.source, (degree.get(edge.source) ?? 0) + 1);
    degree.set(edge.target, (degree.get(edge.target) ?? 0) + 1);
  }

  for (let iteration = 0; iteration < iterations; iteration += 1) {
    const temperature = Math.max(0.6, (1 - iteration / iterations) * (k * 0.14));
    const delta = new Map<string, Point>();
    for (const id of ids) delta.set(id, { x: 0, y: 0 });

    for (let i = 0; i < ids.length; i += 1) {
      const leftId = ids[i] ?? "";
      for (let j = i + 1; j < ids.length; j += 1) {
        const rightId = ids[j] ?? "";
        const a = state.get(leftId);
        const b = state.get(rightId);
        if (!a || !b) continue;
        let dx = a.x - b.x;
        let dy = a.y - b.y;
        let distance = Math.hypot(dx, dy);
        if (distance < 0.01) {
          dx = 0.01 + hashAngle(leftId) * 0.02;
          dy = 0.01 + hashAngle(rightId) * 0.02;
          distance = Math.hypot(dx, dy);
        }
        const force = (k * k) / distance;
        const fx = (dx / distance) * force;
        const fy = (dy / distance) * force;
        const da = delta.get(leftId);
        const db = delta.get(rightId);
        if (da) {
          da.x += fx;
          da.y += fy;
        }
        if (db) {
          db.x -= fx;
          db.y -= fy;
        }
      }
    }

    for (const edge of edges) {
      const a = state.get(edge.source);
      const b = state.get(edge.target);
      if (!a || !b) continue;
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const distance = Math.max(0.01, Math.hypot(dx, dy));
      const force = (distance * distance) / k;
      const fx = (dx / distance) * force * 0.42;
      const fy = (dy / distance) * force * 0.42;
      const da = delta.get(edge.source);
      const db = delta.get(edge.target);
      if (da) {
        da.x -= fx;
        da.y -= fy;
      }
      if (db) {
        db.x += fx;
        db.y += fy;
      }
    }

    for (const id of ids) {
      const point = state.get(id);
      const force = delta.get(id);
      if (!point || !force) continue;
      const weight = 0.06 + Math.min(0.1, (degree.get(id) ?? 0) * 0.004);
      force.x += (centre.x - point.x) * weight;
      force.y += (centre.y - point.y) * weight;
      const magnitude = Math.max(0.001, Math.hypot(force.x, force.y));
      const step = Math.min(temperature, magnitude);
      point.vx = (point.vx + (force.x / magnitude) * step) * 0.62;
      point.vy = (point.vy + (force.y / magnitude) * step) * 0.62;
      point.x = Math.min(
        width - padding,
        Math.max(padding, point.x + point.vx),
      );
      point.y = Math.min(
        height - padding,
        Math.max(padding, point.y + point.vy),
      );
    }
  }

  for (const [id, point] of state) {
    positions.set(id, { x: point.x, y: point.y });
  }
  return positions;
}

/** A live force-directed tick used by the graph to settle after data changes
 * and while the user drags nodes. Deterministic: no randomness, so the same
 * graph always settles the same way.
 */
export interface ForceBody {
  id: string;
  radius: number;
  pinned: boolean;
}

export interface ForceTickOptions {
  width: number;
  height: number;
  /** Energy scale 0..1; multiply every force by it and decay it per frame. */
  alpha: number;
  restLength?: number;
  gravity?: number;
  damping?: number;
  maxStep?: number;
}

export function forceTick(
  positions: Map<string, Point>,
  velocities: Map<string, Point>,
  bodies: ForceBody[],
  edges: LayoutEdgeInput[],
  options: ForceTickOptions,
): void {
  const { width, height, alpha } = options;
  if (alpha <= 0 || bodies.length === 0) return;
  const rest = options.restLength ?? 115;
  const gravity = options.gravity ?? 0.016;
  const damping = options.damping ?? 0.8;
  const maxStep = (options.maxStep ?? 15) * alpha + 0.6;
  const area = width * height;
  const k = Math.sqrt(area / Math.max(1, bodies.length));
  const radii = new Map(bodies.map((body) => [body.id, body.radius]));
  const force = new Map<string, Point>();
  for (const body of bodies) force.set(body.id, { x: 0, y: 0 });

  // Pairwise Coulomb-style repulsion plus a hard collision push so labels
  // never sit on top of each other. O(n^2); fine for studio-scale graphs.
  for (let i = 0; i < bodies.length; i += 1) {
    const left = bodies[i];
    if (!left) continue;
    const pa = positions.get(left.id);
    if (!pa) continue;
    for (let j = i + 1; j < bodies.length; j += 1) {
      const right = bodies[j];
      if (!right) continue;
      const pb = positions.get(right.id);
      if (!pb) continue;
      let dx = pa.x - pb.x;
      let dy = pa.y - pb.y;
      let distance = Math.hypot(dx, dy);
      if (distance < 0.1) {
        const angle = hashAngle(`${left.id}|${right.id}`) * Math.PI * 2;
        dx = Math.cos(angle) * 0.1;
        dy = Math.sin(angle) * 0.1;
        distance = 0.1;
      }
      const minSeparation = left.radius + right.radius + 18;
      let magnitude = ((k * k) / distance) * 0.05;
      if (distance < minSeparation) magnitude += (minSeparation - distance) * 0.8;
      const fx = (dx / distance) * magnitude * alpha;
      const fy = (dy / distance) * magnitude * alpha;
      const fa = force.get(left.id);
      const fb = force.get(right.id);
      if (fa) {
        fa.x += fx;
        fa.y += fy;
      }
      if (fb) {
        fb.x -= fx;
        fb.y -= fy;
      }
    }
  }

  // Hooke-style springs pull linked nodes toward a natural length that grows
  // with the endpoint radii, so large hubs get room for their edges.
  for (const edge of edges) {
    const pa = positions.get(edge.source);
    const pb = positions.get(edge.target);
    const fa = force.get(edge.source);
    const fb = force.get(edge.target);
    if (!pa || !pb || !fa || !fb) continue;
    const dx = pa.x - pb.x;
    const dy = pa.y - pb.y;
    const distance = Math.max(0.1, Math.hypot(dx, dy));
    const natural = rest + ((radii.get(edge.source) ?? 10) + (radii.get(edge.target) ?? 10)) * 0.4;
    const magnitude = (distance - natural) * 0.028 * alpha;
    const fx = (dx / distance) * magnitude;
    const fy = (dy / distance) * magnitude;
    fa.x -= fx;
    fa.y -= fy;
    fb.x += fx;
    fb.y += fy;
  }

  const centreX = width / 2;
  const centreY = height / 2;
  const padding = 40;
  for (const body of bodies) {
    if (body.pinned) {
      velocities.set(body.id, { x: 0, y: 0 });
      continue;
    }
    const point = positions.get(body.id);
    const applied = force.get(body.id);
    const velocity = velocities.get(body.id) ?? { x: 0, y: 0 };
    if (!point || !applied) continue;
    applied.x += (centreX - point.x) * gravity;
    applied.y += (centreY - point.y) * gravity;
    let vx = (velocity.x + applied.x) * damping;
    let vy = (velocity.y + applied.y) * damping;
    const speed = Math.hypot(vx, vy);
    if (speed > maxStep) {
      vx = (vx / speed) * maxStep;
      vy = (vy / speed) * maxStep;
    }
    velocities.set(body.id, { x: vx, y: vy });
    point.x = Math.min(width - padding, Math.max(padding, point.x + vx));
    point.y = Math.min(height - padding, Math.max(padding, point.y + vy));
  }
}

/** View transform that frames every position with breathing room. */
export function fitView(
  positions: Map<string, Point>,
  width: number,
  height: number,
  padding = 80,
): { x: number; y: number; k: number } {
  const points = [...positions.values()];
  if (points.length === 0) return { x: 0, y: 0, k: 1 };
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const point of points) {
    minX = Math.min(minX, point.x);
    minY = Math.min(minY, point.y);
    maxX = Math.max(maxX, point.x);
    maxY = Math.max(maxY, point.y);
  }
  const boxWidth = Math.max(60, maxX - minX + padding * 2);
  const boxHeight = Math.max(60, maxY - minY + padding * 2);
  const k = Math.min(2.2, Math.max(0.35, Math.min(width / boxWidth, height / boxHeight)));
  const centreX = (minX + maxX) / 2;
  const centreY = (minY + maxY) / 2;
  return { x: width / 2 - centreX * k, y: height / 2 - centreY * k, k };
}

/** True when a world point is inside the currently visible viewBox region. */
export function worldVisible(
  view: { x: number; y: number; k: number },
  point: Point,
  width: number,
  height: number,
  margin = 60,
): boolean {
  const left = (0 - view.x) / view.k - margin;
  const top = (0 - view.y) / view.k - margin;
  const right = (width - view.x) / view.k + margin;
  const bottom = (height - view.y) / view.k + margin;
  return point.x >= left && point.x <= right && point.y >= top && point.y <= bottom;
}

export function truncate(value: string, limit: number): string {
  if (value.length <= limit) return value;
  return `${value.slice(0, Math.max(0, limit - 1))}\u2026`;
}
