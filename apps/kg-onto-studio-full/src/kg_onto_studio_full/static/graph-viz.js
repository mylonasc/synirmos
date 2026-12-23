/** Interactive Graph + Sources visualization with transparent entity types.
 *
 * Pure ES module (zero external dependencies, strict CSP safe). Adapts the
 * deterministic force-directed SVG layout, pan/zoom, class-filter chips, and
 * synchronized UTF-8-accurate source reader + minimap from KG Studio for
 * KG Onto Studio Full's approved graph + document structure view.
 */

const SVG_NS = "http://www.w3.org/2000/svg";
const WIDTH = 920;
const HEIGHT = 480;
const MIN_ZOOM = 0.35;
const MAX_ZOOM = 3.0;

const CLASS_PALETTE = [
  "#7dd3fc", // sky
  "#86efac", // mint
  "#fbbf24", // amber
  "#c4b5fd", // violet
  "#fda4af", // rose
  "#67e8f9", // cyan
  "#fdba74", // orange
  "#f0abfc", // orchid
  "#a3e635", // lime
  "#93c5fd", // periwinkle
];

const STRUCTURAL_COLORS = {
  Document: "#60a5fa",
  Section: "#a78bfa",
  Chunk: "#94a3b8",
};

function h(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v != null) node.setAttribute(k, String(v));
  }
  return node;
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function truncate(text, limit) {
  if (!text || text.length <= limit) return text || "";
  return `${text.slice(0, Math.max(0, limit - 1))}\u2026`;
}

function hashNumber(text) {
  let hash = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

function hashAngle(text) {
  return (hashNumber(text) % 10000) / 10000;
}

/** Build deterministic entity-type metadata (name, id, definition, color). */
export function buildClassPalette(graph) {
  const byId = new Map();
  const ordered = [];
  for (const item of graph.classes ?? []) {
    if (byId.has(item.id)) continue;
    const entry = {
      id: item.id,
      name: item.name || item.id,
      definition: item.definition || "",
      color: CLASS_PALETTE[ordered.length % CLASS_PALETTE.length],
    };
    byId.set(item.id, entry);
    ordered.push(entry);
  }
  for (const entity of graph.entities ?? []) {
    const classId = entity.properties?.class_id || "untyped";
    if (byId.has(classId)) continue;
    const shortName = classId.includes(":") ? classId.split(":").slice(1).join(":") : classId;
    const entry = {
      id: classId,
      name: shortName,
      definition: "",
      color: CLASS_PALETTE[ordered.length % CLASS_PALETTE.length],
    };
    byId.set(classId, entry);
    ordered.push(entry);
  }
  return { byId, ordered };
}

/** Map UTF-8 byte offsets [0..byteLength] to UTF-16 JS string character offsets. */
function utf8ByteToCharMap(text) {
  const encoder = new TextEncoder();
  const totalBytes = encoder.encode(text).length;
  const map = new Int32Array(totalBytes + 1);
  let bytePos = 0;
  let charPos = 0;
  for (const ch of text) {
    const byteLen = encoder.encode(ch).length;
    for (let b = 0; b < byteLen; b += 1) {
      map[bytePos + b] = charPos;
    }
    bytePos += byteLen;
    charPos += ch.length;
  }
  map[totalBytes] = charPos;
  return { map, totalBytes };
}

function byteSpanToCharRange(byteMap, startByte, endByte) {
  const clampedStart = clamp(startByte ?? 0, 0, byteMap.totalBytes);
  const clampedEnd = clamp(endByte ?? clampedStart, clampedStart, byteMap.totalBytes);
  return {
    start: byteMap.map[clampedStart] ?? 0,
    end: byteMap.map[clampedEnd] ?? 0,
  };
}

function isWordChar(ch) {
  return Boolean(ch && /[A-Za-z0-9_]/.test(ch));
}

/**
 * When a verified entity evidence span covers a full sentence containing the
 * entity's surface name, narrow the visual highlight to each exact token-bounded
 * occurrence of the name inside that verified range. Falls back to the full
 * verified range when the name does not appear literally (e.g., aliases/pronouns).
 */
function refineEntityRanges(text, range, entityName) {
  const name = (entityName || "").trim();
  if (!name || range.end - range.start <= name.length) return [range];
  const slice = text.slice(range.start, range.end);
  const needle = name.toLowerCase();
  const hay = slice.toLowerCase();
  const hits = [];
  let cursor = 0;
  while (cursor <= hay.length - needle.length) {
    const idx = hay.indexOf(needle, cursor);
    if (idx < 0) break;
    const before = idx > 0 ? slice[idx - 1] : "";
    const after = idx + needle.length < slice.length ? slice[idx + needle.length] : "";
    if (!isWordChar(before) && !isWordChar(after)) {
      hits.push({ start: range.start + idx, end: range.start + idx + name.length });
    }
    cursor = idx + Math.max(1, needle.length);
  }
  return hits.length ? hits : [range];
}

/** Deterministic initial + flexible force-directed layout in unconstrained 2D space. */
function layoutGraph(nodes, links, { width = WIDTH, height = HEIGHT, spacing = 1 } = {}) {
  const positions = new Map();
  if (!nodes.length) return positions;
  const cx = width / 2;
  const cy = height / 2;
  const entityNodes = nodes.filter((n) => n.kind === "entity");
  const sourceNodes = nodes.filter((n) => n.kind !== "entity");

  const entitySpread = Math.max(120, Math.sqrt(Math.max(1, entityNodes.length)) * 75) * spacing;
  entityNodes.forEach((node, idx) => {
    const angle = (idx / Math.max(1, entityNodes.length)) * Math.PI * 2 - Math.PI / 2;
    positions.set(node.id, {
      x: cx + Math.cos(angle) * entitySpread,
      y: cy + Math.sin(angle) * entitySpread,
    });
  });

  const sourceSpread = (entitySpread + 135) * spacing;
  sourceNodes.forEach((node, idx) => {
    const angle = (idx / Math.max(1, sourceNodes.length)) * Math.PI * 2 + 0.35;
    const tier = node.kind === "Document" ? 1.25 : node.kind === "Section" ? 1.05 : 0.85;
    positions.set(node.id, {
      x: cx + Math.cos(angle) * sourceSpread * tier,
      y: cy + Math.sin(angle) * sourceSpread * tier,
    });
  });

  const velocities = new Map();
  const bodies = nodes.map((n) => ({ id: n.id, radius: n.radius, pinned: false }));
  for (let i = 0; i < 40; i += 1) {
    const alpha = Math.pow(0.96, i);
    forceTick(positions, velocities, bodies, links, { width, height, alpha, spacing });
  }
  return positions;
}

function forceTick(positions, velocities, bodies, links, { width, height, alpha, spacing = 1 }) {
  if (alpha <= 0 || !bodies.length) return;
  const gravity = 0.014 / Math.max(0.6, spacing);
  const damping = 0.82;
  const maxStep = 18 * spacing * alpha + 0.8;
  const repulsionScale = 3400 * spacing * spacing;
  const radii = new Map(bodies.map((b) => [b.id, b.radius]));
  const force = new Map(bodies.map((b) => [b.id, { x: 0, y: 0 }]));

  // Pairwise inverse-square repulsion + label-aware soft collision separation
  for (let i = 0; i < bodies.length; i += 1) {
    const left = bodies[i];
    const pa = positions.get(left.id);
    if (!pa) continue;
    for (let j = i + 1; j < bodies.length; j += 1) {
      const right = bodies[j];
      const pb = positions.get(right.id);
      if (!pb) continue;
      let dx = pa.x - pb.x;
      let dy = pa.y - pb.y;
      let dist = Math.hypot(dx, dy);
      if (dist < 0.5) {
        const angle = hashAngle(`${left.id}|${right.id}`) * Math.PI * 2;
        dx = Math.cos(angle) * 0.5;
        dy = Math.sin(angle) * 0.5;
        dist = 0.5;
      }
      const minSep = (left.radius + right.radius + 48) * Math.max(0.85, spacing);
      let mag = repulsionScale / (dist * dist + 140);
      if (dist < minSep) mag += (minSep - dist) * 0.55;
      const fx = (dx / dist) * mag * alpha;
      const fy = (dy / dist) * mag * alpha;
      force.get(left.id).x += fx;
      force.get(left.id).y += fy;
      force.get(right.id).x -= fx;
      force.get(right.id).y -= fy;
    }
  }

  // Elastic springs with per-kind rest lengths (domain vs mentions vs structure)
  for (const edge of links) {
    const pa = positions.get(edge.source);
    const pb = positions.get(edge.target);
    const fa = force.get(edge.source);
    const fb = force.get(edge.target);
    if (!pa || !pb || !fa || !fb) continue;
    const dx = pa.x - pb.x;
    const dy = pa.y - pb.y;
    const dist = Math.max(0.5, Math.hypot(dx, dy));
    const baseRest =
      edge.kind === "relation"
        ? 145
        : edge.kind === "mentions"
          ? 120
          : edge.kind === "sameas"
            ? 95
            : 88;
    const natural =
      baseRest * spacing + ((radii.get(edge.source) ?? 12) + (radii.get(edge.target) ?? 12)) * 0.6;
    const stiffness = edge.kind === "relation" ? 0.042 : edge.kind === "structure" ? 0.048 : 0.026;
    const mag = (dist - natural) * stiffness * alpha;
    const fx = (dx / dist) * mag;
    const fy = (dy / dist) * mag;
    fa.x -= fx;
    fa.y -= fy;
    fb.x += fx;
    fb.y += fy;
  }

  const cx = width / 2;
  const cy = height / 2;
  for (const body of bodies) {
    if (body.pinned) {
      velocities.set(body.id, { x: 0, y: 0 });
      continue;
    }
    const p = positions.get(body.id);
    const f = force.get(body.id);
    const v = velocities.get(body.id) ?? { x: 0, y: 0 };
    // Gentle centering pull keeps disconnected components near center without hard walls
    f.x += (cx - p.x) * gravity;
    f.y += (cy - p.y) * gravity;
    let vx = (v.x + f.x) * damping;
    let vy = (v.y + f.y) * damping;
    const speed = Math.hypot(vx, vy);
    if (speed > maxStep) {
      vx = (vx / speed) * maxStep;
      vy = (vy / speed) * maxStep;
    }
    velocities.set(body.id, { x: vx, y: vy });
    p.x += vx;
    p.y += vy;
  }
}

function fitView(positions, width = WIDTH, height = HEIGHT, padding = 76) {
  const pts = [...positions.values()];
  if (!pts.length) return { x: 0, y: 0, k: 1 };
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const p of pts) {
    if (p.x < minX) minX = p.x;
    if (p.y < minY) minY = p.y;
    if (p.x > maxX) maxX = p.x;
    if (p.y > maxY) maxY = p.y;
  }
  const bw = Math.max(80, maxX - minX + padding * 2);
  const bh = Math.max(80, maxY - minY + padding * 2);
  const k = clamp(Math.min(width / bw, height / bh), MIN_ZOOM, 1.9);
  return {
    k,
    x: width / 2 - ((minX + maxX) / 2) * k,
    y: height / 2 - ((minY + maxY) / 2) * k,
  };
}

/**
 * Mount the interactive Graph + Sources visualizer and return its root DOM element.
 *
 * @param {object} options
 * @param {object} options.graph - Payload returned by GET /api/graph.
 * @param {Array<object>} options.sources - Summary list from state.sources.
 * @param {(id: string) => Promise<object>} options.fetchSource - Cached fetcher for GET /api/sources/{id}.
 */
export function mountGraphSourcesViz({ graph, sources, fetchSource }) {
  const palette = buildClassPalette(graph);
  const predicateNames = new Map((graph.predicates ?? []).map((p) => [p.id, p.name || p.id]));
  const evidenceById = new Map((graph.evidence ?? []).map((ev) => [ev.evidence_id, ev]));
  const entityById = new Map((graph.entities ?? []).map((e) => [e.entity_id, e]));
  const sourceTitle = new Map((sources ?? []).map((s) => [s.id, s.title]));

  // Collect all source revision IDs referenced in structure or evidence.
  const referencedRevisions = new Set();
  for (const node of graph.structure?.nodes ?? []) {
    if (node.revision_id) referencedRevisions.add(node.revision_id);
  }
  for (const ev of graph.evidence ?? []) {
    if (ev.span?.revision_id) referencedRevisions.add(ev.span.revision_id);
  }
  const availableSources = (sources ?? []).filter((s) => referencedRevisions.has(s.id));
  for (const revId of referencedRevisions) {
    if (!availableSources.some((s) => s.id === revId)) {
      availableSources.push({ id: revId, title: sourceTitle.get(revId) || revId });
    }
  }

  // Interactive component state
  const hiddenClasses = new Set();
  const hasIdentityMerges = (graph.identity_decisions?.length ?? 0) > 0;
  let collapseMerged = hasIdentityMerges;
  let showSourcesInGraph = true;
  let showTypeLabels = true;
  let showEdgeLabels = false;
  let showRelationMarks = true;
  let spacing = 1.15;
  let selection = null; // { kind: "node" | "edge", id: string }
  let activeSourceId = availableSources[0]?.id ?? null;
  let activeSourceDoc = null;
  let hoveredEdgeId = null;
  let view = { x: 0, y: 0, k: 1 };
  let positions = new Map();
  let velocities = new Map();
  let pinned = new Set();
  let model = { nodes: [], links: [], byId: new Map(), linkById: new Map() };
  let drag = null;
  let rafId = null;
  let alpha = 0;

  const reducedMotion =
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Parse ReviewedSameAs decisions and build deterministic Union-Find equivalence classes.
  const identityLinks = [];
  for (const decision of graph.identity_decisions ?? []) {
    const payload = decision.properties?.decision ?? decision.properties ?? {};
    const left = payload.left_id;
    const right = payload.right_id;
    if (left && right) {
      identityLinks.push({
        id: decision.entity_id,
        left,
        right,
        rationale: payload.rationale || "",
        decision,
      });
    }
  }
  const ufParent = new Map();
  for (const entity of graph.entities ?? []) ufParent.set(entity.entity_id, entity.entity_id);
  function ufFind(id) {
    if (!ufParent.has(id)) ufParent.set(id, id);
    let cur = id;
    while (ufParent.get(cur) !== cur) {
      const p = ufParent.get(cur);
      ufParent.set(cur, ufParent.get(p));
      cur = p;
    }
    return cur;
  }
  for (const item of identityLinks) {
    const ra = ufFind(item.left);
    const rb = ufFind(item.right);
    if (ra !== rb) {
      if (ra < rb) ufParent.set(rb, ra);
      else ufParent.set(ra, rb);
    }
  }
  const repOf = (id) => (collapseMerged ? ufFind(id) : id);

  function buildGraphModel() {
    const nodes = [];
    const links = [];

    const visibleEntities = (graph.entities ?? []).filter(
      (e) => !hiddenClasses.has(e.properties?.class_id || "untyped"),
    );

    // Group visible entities by active representative (1-to-1 in Observed mode, collapsed in Resolved mode).
    const groups = new Map();
    for (const entity of visibleEntities) {
      const repId = repOf(entity.entity_id);
      if (!groups.has(repId)) groups.set(repId, []);
      groups.get(repId).push(entity);
    }
    const visibleRepIds = new Set(groups.keys());
    const memberToVisibleRep = new Map();
    for (const [repId, members] of groups.entries()) {
      for (const m of members) memberToVisibleRep.set(m.entity_id, repId);
    }

    // Re-aggregate supports under the current view mode (Observed vs Resolved).
    const activeSupports = new Map();
    const activeDegree = new Map();
    for (const sup of graph.supports ?? []) {
      const src = memberToVisibleRep.get(sup.source_id);
      const tgt = memberToVisibleRep.get(sup.target_id);
      if (!src || !tgt) continue;
      activeDegree.set(src, (activeDegree.get(src) ?? 0) + 1);
      activeDegree.set(tgt, (activeDegree.get(tgt) ?? 0) + 1);
      const key = `${src}|${sup.predicate_id}|${tgt}`;
      if (!activeSupports.has(key)) {
        activeSupports.set(key, {
          id: `rel:${key}`,
          source: src,
          target: tgt,
          predicateId: sup.predicate_id,
          label: predicateNames.get(sup.predicate_id) || sup.predicate_id,
          supports: [],
          evidenceIds: new Set(),
        });
      }
      const bucket = activeSupports.get(key);
      bucket.supports.push(sup);
      for (const eid of sup.evidence_ids ?? []) bucket.evidenceIds.add(eid);
    }

    for (const [repId, members] of groups.entries()) {
      members.sort((a, b) => a.entity_id.localeCompare(b.entity_id));
      const primary = members.find((m) => m.entity_id === repId) ?? members[0];
      const classId = primary.properties?.class_id || "untyped";
      const cls = palette.byId.get(classId) ?? {
        id: classId,
        name: classId,
        definition: "",
        color: "#7dd3fc",
      };
      const mergedEvidence = [...new Set(members.flatMap((m) => m.evidence_ids ?? []))];
      const aliases = [
        ...new Set(members.map((m) => m.properties?.name || m.entity_id)),
      ];
      const deg = activeDegree.get(repId) ?? 0;
      const evCount = mergedEvidence.length;
      const mergedEntity =
        members.length > 1
          ? {
              ...primary,
              evidence_ids: mergedEvidence,
              properties: {
                ...primary.properties,
                aliases,
                merged_entity_ids: members.map((m) => m.entity_id),
              },
            }
          : primary;
      const displayName =
        members.length > 1
          ? `${primary.properties?.name || repId} (${members.length} merged)`
          : primary.properties?.name || repId;
      nodes.push({
        id: repId,
        kind: "entity",
        name: displayName,
        typeName: cls.name,
        typeId: cls.id,
        definition:
          members.length > 1
            ? `${cls.definition ? `${cls.definition} · ` : ""}Merged aliases: ${aliases.join(", ")}`
            : cls.definition,
        color: cls.color,
        radius: 11 + Math.min(14, Math.sqrt(Math.max(1, deg + evCount)) * 3.8) + (members.length > 1 ? 2 : 0),
        entity: mergedEntity,
        mergedCount: members.length,
        aliases,
      });
    }

    for (const agg of activeSupports.values()) {
      links.push({
        id: agg.id,
        source: agg.source,
        target: agg.target,
        kind: "relation",
        label: agg.label,
        predicateId: agg.predicateId,
        color: "#85dbff",
        evidenceCount: agg.supports.length,
        evidenceIds: [...agg.evidenceIds],
        supports: agg.supports,
      });
    }

    // In Observed view, show dashed ReviewedSameAs edges between merged entities.
    if (!collapseMerged) {
      for (const item of identityLinks) {
        if (visibleRepIds.has(item.left) && visibleRepIds.has(item.right)) {
          links.push({
            id: `sameas:${item.id}`,
            source: item.left,
            target: item.right,
            kind: "sameas",
            label: item.rationale ? `sameAs: ${truncate(item.rationale, 24)}` : "sameAs (reviewed)",
            predicateId: "ReviewedSameAs",
            color: "#facc15",
            evidenceCount: 1,
            evidenceIds: [],
            decision: item.decision,
          });
        }
      }
    }

    if (showSourcesInGraph) {
      const structNodes = graph.structure?.nodes ?? [];
      const structIds = new Set();
      const chunkOrdinals = new Map();
      const chunksByRev = new Map();
      for (const n of structNodes) {
        if (n.kind === "Chunk") {
          const list = chunksByRev.get(n.revision_id) ?? [];
          list.push(n);
          chunksByRev.set(n.revision_id, list);
        }
      }
      for (const list of chunksByRev.values()) {
        list.sort((a, b) => (a.span_start ?? 0) - (b.span_start ?? 0));
        list.forEach((n, idx) => chunkOrdinals.set(n.id, idx + 1));
      }

      for (const sNode of structNodes) {
        structIds.add(sNode.id);
        const docTitle = sNode.title || sourceTitle.get(sNode.revision_id) || "";
        const shortDoc = docTitle ? truncate(docTitle, 14) : "";
        const label =
          sNode.kind === "Document"
            ? docTitle || "Document"
            : sNode.kind === "Section"
              ? sNode.heading || (shortDoc ? `${shortDoc} · Body` : `Section ${(sNode.ordinal ?? 0) + 1}`)
              : shortDoc
                ? `${shortDoc} · §${chunkOrdinals.get(sNode.id) ?? 1}`
                : `Chunk ${chunkOrdinals.get(sNode.id) ?? ""}`.trim();
        nodes.push({
          id: sNode.id,
          kind: sNode.kind,
          name: label,
          typeName: sNode.kind,
          typeId: sNode.kind,
          definition:
            sNode.kind === "Document"
              ? "Captured immutable source document"
              : sNode.kind === "Section"
                ? "Parsed document section / chapter"
                : "Source passage chunk (UTF-8 byte span)",
          color: STRUCTURAL_COLORS[sNode.kind] ?? "#94a3b8",
          radius: sNode.kind === "Document" ? 13 : sNode.kind === "Section" ? 10 : 8,
          struct: sNode,
        });
      }

      for (const [src, pred, tgt] of graph.structure?.edges ?? []) {
        if (!structIds.has(src) || !structIds.has(tgt)) continue;
        links.push({
          id: `struct:${src}:${pred}:${tgt}`,
          source: src,
          target: tgt,
          kind: "structure",
          label: pred,
          predicateId: pred,
          color: "#4d6b7a",
          evidenceCount: 1,
          evidenceIds: [],
        });
      }

      const mentionBuckets = new Map();
      const mentionEvidenceMap = graph.structure?.mention_evidence ?? {};
      for (const [chunkId, entityId] of graph.structure?.mentions ?? []) {
        const mappedEntity = memberToVisibleRep.get(entityId);
        if (!structIds.has(chunkId) || !mappedEntity) continue;
        const mKey = `${chunkId}|${mappedEntity}`;
        if (!mentionBuckets.has(mKey)) {
          mentionBuckets.set(mKey, {
            id: `mentions:${chunkId}:${mappedEntity}`,
            source: chunkId,
            target: mappedEntity,
            kind: "mentions",
            label: "MENTIONS",
            predicateId: "MENTIONS",
            color: "#5eead4",
            evidenceCount: 0,
            evidenceIds: new Set(),
          });
        }
        const bucket = mentionBuckets.get(mKey);
        for (const eid of mentionEvidenceMap[`${chunkId}|${entityId}`] ?? []) {
          bucket.evidenceIds.add(eid);
        }
        bucket.evidenceCount = Math.max(1, bucket.evidenceIds.size);
      }
      for (const bucket of mentionBuckets.values()) {
        links.push({ ...bucket, evidenceIds: [...bucket.evidenceIds] });
      }
    }

    return {
      nodes,
      links,
      byId: new Map(nodes.map((n) => [n.id, n])),
      linkById: new Map(links.map((l) => [l.id, l])),
    };
  }

  // ---- Root DOM structure -------------------------------------------------
  const shell = h("section", null, "card viz-shell");
  const head = h("div", null, "viz-head");
  const headText = h("div");
  headText.append(
    h("h3", "Graph + Sources visualization"),
    h(
      "small",
      "Entity types are color- and shape-coded with explicit ontology labels. Click any node, edge, or highlighted source span to inspect provenance.",
    ),
  );
  const controls = h("div", null, "viz-controls");
  const countBadge = h("span", "", "tag viz-count");
  const zoomBadge = h("span", "100%", "tag viz-zoom");

  function makeToggle(labelText, initial, onChange) {
    const label = h("label", null, "check viz-toggle");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = initial;
    box.addEventListener("change", () => onChange(box.checked));
    label.append(box, document.createTextNode(` ${labelText}`));
    return label;
  }

  const resolvedToggle = makeToggle(
    identityLinks.length ? `Resolved view (${identityLinks.length} merged)` : "Resolved view",
    collapseMerged,
    (checked) => {
      collapseMerged = checked;
      rebuildGraph(true);
      renderSourceReader();
    },
  );
  resolvedToggle.title =
    "When checked, collapses ReviewedSameAs merges into one canonical node; uncheck for Observed view with dashed sameAs edges.";
  const sourcesToggle = makeToggle("Sources in graph", showSourcesInGraph, (checked) => {
    showSourcesInGraph = checked;
    rebuildGraph(true);
  });
  const typeLabelToggle = makeToggle("Type labels", showTypeLabels, (checked) => {
    showTypeLabels = checked;
    renderSvg();
  });
  const edgeLabelToggle = makeToggle("Edge labels", showEdgeLabels, (checked) => {
    showEdgeLabels = checked;
    renderSvg();
  });

  function iconBtn(label, title, onClick) {
    const btn = h("button", label, "viz-icon-btn");
    btn.type = "button";
    btn.dataset.tip = title;
    btn.setAttribute("aria-label", title);
    btn.addEventListener("click", onClick);
    return btn;
  }

  const spacingLabel = h("label", null, "viz-spacing");
  spacingLabel.title = "Adjust force-directed node spacing";
  const spacingRange = document.createElement("input");
  spacingRange.type = "range";
  spacingRange.min = "0.65";
  spacingRange.max = "2.2";
  spacingRange.step = "0.1";
  spacingRange.value = String(spacing);
  spacingRange.setAttribute("aria-label", "Force layout spacing");
  spacingRange.addEventListener("input", () => {
    spacing = Number(spacingRange.value);
    heat(0.85);
  });
  spacingLabel.append(document.createTextNode("Spread"), spacingRange);

  controls.append(
    countBadge,
    zoomBadge,
    ...(identityLinks.length ? [resolvedToggle] : []),
    sourcesToggle,
    typeLabelToggle,
    edgeLabelToggle,
    spacingLabel,
    iconBtn("+", "Zoom in on the knowledge graph canvas", () => zoomBy(1.2)),
    iconBtn("−", "Zoom out on the knowledge graph canvas", () => zoomBy(0.83)),
    iconBtn("⤢", "Fit all visible graph and source nodes into the viewport", () => {
      view = fitView(positions);
      renderSvg();
    }),
    iconBtn("↻", "Unpin dragged nodes and re-run the force-directed layout simulation", () => {
      pinned = new Set();
      rebuildGraph(true);
    }),
    iconBtn("⌂", "Reset pan and zoom to 100%", () => {
      view = { x: 0, y: 0, k: 1 };
      renderSvg();
    }),
  );
  head.append(headText, controls);

  // Transparent entity-type legend & filter bar
  const legendBar = h("div", null, "viz-legend");
  legendBar.setAttribute("role", "region");
  legendBar.setAttribute("aria-label", "Entity types and graph legend");

  // Split view: left SVG graph, right linked Source Evidence Reader
  const split = h("div", null, "viz-split");

  const graphPane = h("div", null, "viz-graph-pane");
  const canvasWrap = h("div", null, "viz-canvas");
  const svg = svgEl("svg", {
    viewBox: `0 0 ${WIDTH} ${HEIGHT}`,
    class: "viz-svg",
    role: "img",
    "aria-label": "Interactive knowledge graph and source structure",
  });
  const defs = svgEl("defs");
  function makeMarker(id, fill) {
    const marker = svgEl("marker", {
      id,
      viewBox: "0 0 10 10",
      refX: "9",
      refY: "5",
      markerWidth: "6",
      markerHeight: "6",
      orient: "auto-start-reverse",
    });
    marker.append(svgEl("path", { d: "M 0 0 L 10 5 L 0 10 z", fill }));
    return marker;
  }
  defs.append(
    makeMarker("viz-arrow-rel", "#85dbff"),
    makeMarker("viz-arrow-mentions", "#5eead4"),
    makeMarker("viz-arrow-struct", "#5e7f8f"),
    makeMarker("viz-arrow-accent", "#99efcd"),
  );
  const viewportG = svgEl("g");
  const linksG = svgEl("g");
  const nodesG = svgEl("g");
  viewportG.append(linksG, nodesG);
  svg.append(defs, viewportG);

  const hoverHint = h("div", null, "viz-hint");
  hoverHint.hidden = true;
  const emptyOverlay = h("p", "No entities or sources visible in this graph read.", "viz-empty");
  emptyOverlay.hidden = true;
  canvasWrap.append(svg, hoverHint, emptyOverlay);
  const inspector = h("div", null, "viz-inspector");
  graphPane.append(canvasWrap, inspector);

  const sourcePane = h("div", null, "viz-source-pane");
  const sourceHead = h("div", null, "viz-source-head");
  const sourceHeadRow = h("div", null, "viz-source-head-row");
  const sourceSelectLabel = h("label", "Linked source");
  const sourceSelect = document.createElement("select");
  sourceSelect.setAttribute("aria-label", "Linked source document");
  for (const src of availableSources) {
    sourceSelect.add(new Option(src.title, src.id));
  }
  sourceSelectLabel.append(sourceSelect);
  const relToggleLabel = h("label", null, "check viz-toggle viz-source-rel-toggle");
  const relToggleBox = document.createElement("input");
  relToggleBox.type = "checkbox";
  relToggleBox.checked = showRelationMarks;
  relToggleBox.addEventListener("change", () => {
    showRelationMarks = relToggleBox.checked;
    renderSourceReader();
  });
  relToggleLabel.dataset.tip =
    "Toggle inline relation evidence underlines and clickable predicate pills in the source text.";
  relToggleLabel.append(relToggleBox, h("span", "Show relations"));
  sourceHeadRow.append(sourceSelectLabel, relToggleLabel);
  const sourceMeta = h("small", "", "viz-source-meta");
  sourceHead.append(sourceHeadRow, sourceMeta);

  const minimapWrap = h("div", null, "viz-minimap-wrap");
  const minimapSvg = svgEl("svg", {
    viewBox: "0 0 400 18",
    preserveAspectRatio: "none",
    class: "viz-minimap",
    role: "img",
    "aria-label": "Source evidence span minimap",
  });
  minimapWrap.append(minimapSvg);

  const readerBox = h("div", null, "viz-reader");
  sourcePane.append(sourceHead, minimapWrap, readerBox);

  split.append(graphPane, sourcePane);
  shell.append(head, legendBar, split);

  // ---- Legend rendering ---------------------------------------------------
  function renderLegend() {
    legendBar.replaceChildren();
    const entityCounts = new Map();
    for (const e of graph.entities ?? []) {
      const cid = e.properties?.class_id || "untyped";
      entityCounts.set(cid, (entityCounts.get(cid) ?? 0) + 1);
    }

    const domainGroup = h("div", null, "viz-legend-group");
    domainGroup.append(h("span", "Entity types (click to filter):", "viz-legend-title"));
    for (const cls of palette.ordered) {
      const count = entityCounts.get(cls.id) ?? 0;
      const hidden = hiddenClasses.has(cls.id);
      const chip = h("button", null, `viz-chip${hidden ? " muted-chip" : ""}`);
      chip.type = "button";
      chip.setAttribute("aria-pressed", String(!hidden));
      chip.dataset.tip = cls.definition
        ? `Toggle ${cls.name} (${cls.id}) nodes in the graph: ${cls.definition}`
        : `Toggle visibility of ${cls.name} (${cls.id}) nodes in the graph.`;
      const dot = h("span", null, "viz-swatch-circle");
      dot.style.background = cls.color;
      chip.append(
        dot,
        h("strong", cls.name),
        h("code", cls.id),
        h("span", String(count), "viz-chip-count"),
      );
      chip.addEventListener("click", () => {
        if (hiddenClasses.has(cls.id)) hiddenClasses.delete(cls.id);
        else hiddenClasses.add(cls.id);
        renderLegend();
        rebuildGraph(false);
        renderSourceReader();
      });
      domainGroup.append(chip);
    }
    legendBar.append(domainGroup);

    const structGroup = h("div", null, "viz-legend-group");
    structGroup.append(h("span", "Source & edge types:", "viz-legend-title"));
    for (const [kind, symbol] of [
      ["Document", "▭"],
      ["Section", "◇"],
      ["Chunk", "▪"],
    ]) {
      const item = h("span", null, "viz-legend-static");
      const icon = h("span", symbol, "viz-shape-icon");
      icon.style.color = STRUCTURAL_COLORS[kind];
      item.append(icon, document.createTextNode(` ${kind}`));
      structGroup.append(item);
    }
    for (const [label, clsName] of [
      ["Domain support", "viz-edge-key-rel"],
      ["MENTIONS", "viz-edge-key-mentions"],
      ["PART_OF / NEXT_CHUNK", "viz-edge-key-struct"],
    ]) {
      const item = h("span", null, `viz-legend-static ${clsName}`);
      item.textContent = label;
      structGroup.append(item);
    }
    legendBar.append(structGroup);
  }

  // ---- Selection & evidence ranges ---------------------------------------
  function selectedEvidenceSpans() {
    if (!selection) return [];
    if (selection.kind === "node") {
      const node = model.byId.get(selection.id);
      if (!node) return [];
      if (node.kind === "entity") {
        const spans = [];
        for (const eid of node.entity.evidence_ids ?? []) {
          const ev = evidenceById.get(eid);
          if (ev?.span) {
            spans.push({
              span: ev.span,
              quote: ev.properties?.quote,
              color: node.color,
              entityNames: node.aliases?.length ? node.aliases : [node.entity.properties?.name],
            });
          }
        }
        return spans;
      }
      if (node.kind === "Chunk" && node.struct?.revision_id && node.struct.span_start != null) {
        return [
          {
            span: {
              revision_id: node.struct.revision_id,
              start: node.struct.span_start,
              end: node.struct.span_end,
            },
            quote: node.name,
            color: node.color,
          },
        ];
      }
      if (node.kind === "Section" && node.struct?.revision_id && node.struct.span_start != null) {
        return [
          {
            span: {
              revision_id: node.struct.revision_id,
              start: node.struct.span_start,
              end: node.struct.span_end,
            },
            quote: node.name,
            color: node.color,
          },
        ];
      }
      if (node.kind === "Document" && node.struct?.revision_id) {
        return [{ span: { revision_id: node.struct.revision_id, start: 0, end: 0 }, color: node.color }];
      }
    }
    if (selection.kind === "edge") {
      const link = model.linkById.get(selection.id);
      if (!link) return [];
      const spans = [];
      for (const eid of link.evidenceIds ?? []) {
        const ev = evidenceById.get(eid);
        if (ev?.span) spans.push({ span: ev.span, quote: ev.properties?.quote, color: "#99efcd" });
      }
      return spans;
    }
    return [];
  }

  function selectItem(nextSelection, { scrollSource = true } = {}) {
    selection = nextSelection;
    renderSvg();
    renderInspector();
    const spans = selectedEvidenceSpans();
    const targetRev = spans.find((s) => s.span?.revision_id)?.span.revision_id;
    if (targetRev && targetRev !== activeSourceId) {
      loadSource(targetRev, { scrollToSelection: scrollSource });
    } else {
      renderSourceReader({ scrollToSelection: scrollSource });
    }
  }

  // ---- Inspector panel ----------------------------------------------------
  function renderInspector() {
    inspector.replaceChildren();
    if (!selection) {
      inspector.append(
        h(
          "small",
          "Select any node or edge in the graph (or click a highlighted span in the source text) to inspect its type, ontology definition, and byte-verified evidence.",
        ),
      );
      return;
    }

    const header = h("div", null, "viz-inspector-head");
    const clearBtn = h("button", "Clear selection", "viz-clear-btn");
    clearBtn.type = "button";
    clearBtn.dataset.tip = "Clears the current node or edge selection and removes highlight focus in the graph and source reader.";
    clearBtn.addEventListener("click", () => selectItem(null, { scrollSource: false }));

    if (selection.kind === "node") {
      const node = model.byId.get(selection.id);
      if (!node) return;
      const badge = h("span", node.typeName, "viz-type-pill");
      badge.style.borderColor = node.color;
      badge.style.color = node.color;
      const titleWrap = h("div", null, "viz-inspector-title");
      titleWrap.append(h("strong", node.name), badge, h("code", node.typeId));
      header.append(titleWrap, clearBtn);
      inspector.append(header);
      if (node.definition) inspector.append(h("small", node.definition));

      const connected = model.links.filter((l) => l.source === node.id || l.target === node.id);
      if (connected.length) {
        const list = h("ul", null, "viz-inspector-links");
        for (const link of connected.slice(0, 12)) {
          const srcName = model.byId.get(link.source)?.name ?? link.source;
          const tgtName = model.byId.get(link.target)?.name ?? link.target;
          list.append(h("li", `${srcName} → ${link.label} → ${tgtName}`));
        }
        inspector.append(list);
      }
      const spans = selectedEvidenceSpans().filter((s) => s.quote);
      for (const item of spans.slice(0, 4)) {
        const q = h("blockquote", item.quote);
        inspector.append(q);
      }
    } else if (selection.kind === "edge") {
      const link = model.linkById.get(selection.id);
      if (!link) return;
      const src = model.byId.get(link.source);
      const tgt = model.byId.get(link.target);
      const badge = h("span", link.kind === "relation" ? "Domain support" : link.kind, "viz-type-pill");
      const titleWrap = h("div", null, "viz-inspector-title");
      titleWrap.append(
        h("strong", `${src?.name ?? link.source} → ${link.label} → ${tgt?.name ?? link.target}`),
        badge,
        h("code", link.predicateId),
      );
      header.append(titleWrap, clearBtn);
      inspector.append(header);
      inspector.append(
        h(
          "small",
          `${src?.typeName ?? ""} → ${tgt?.typeName ?? ""} · ${link.evidenceCount} independent support(s)`,
        ),
      );
      for (const item of selectedEvidenceSpans().slice(0, 4)) {
        if (item.quote) inspector.append(h("blockquote", item.quote));
      }
    }
  }

  // ---- SVG rendering ------------------------------------------------------
  function renderSvg() {
    linksG.replaceChildren();
    nodesG.replaceChildren();
    countBadge.textContent = `${model.nodes.length} nodes · ${model.links.length} edges`;
    zoomBadge.textContent = `${Math.round(view.k * 100)}%`;
    emptyOverlay.hidden = model.nodes.length > 0;
    viewportG.setAttribute("transform", `translate(${view.x} ${view.y}) scale(${view.k})`);

    const selectedNodeId = selection?.kind === "node" ? selection.id : null;
    const selectedEdgeId = selection?.kind === "edge" ? selection.id : null;

    const neighborSet = new Set();
    if (selectedNodeId) {
      neighborSet.add(selectedNodeId);
      for (const link of model.links) {
        if (link.source === selectedNodeId) neighborSet.add(link.target);
        if (link.target === selectedNodeId) neighborSet.add(link.source);
      }
    } else if (selectedEdgeId) {
      const link = model.linkById.get(selectedEdgeId);
      if (link) {
        neighborSet.add(link.source);
        neighborSet.add(link.target);
      }
    }

    for (const link of model.links) {
      const pa = positions.get(link.source);
      const pb = positions.get(link.target);
      if (!pa || !pb) continue;
      const isSelected = selectedEdgeId === link.id;
      const adjacent =
        !selection ||
        isSelected ||
        (selectedNodeId && (link.source === selectedNodeId || link.target === selectedNodeId));
      const dim = Boolean(selection) && !adjacent;

      const srcRadius = model.byId.get(link.source)?.radius ?? 10;
      const tgtRadius = model.byId.get(link.target)?.radius ?? 10;
      const dx = pb.x - pa.x;
      const dy = pb.y - pa.y;
      const dist = Math.hypot(dx, dy) || 1;
      const ux = dx / dist;
      const uy = dy / dist;
      const shorten =
        dist > srcRadius + tgtRadius + 10
          ? { s: srcRadius + 3, t: tgtRadius + 8 }
          : { s: 0, t: 0 };
      const x1 = pa.x + ux * shorten.s;
      const y1 = pa.y + uy * shorten.s;
      const x2 = pb.x - ux * shorten.t;
      const y2 = pb.y - uy * shorten.t;

      const g = svgEl("g", {
        class: `viz-link viz-link-${link.kind}${isSelected ? " selected" : ""}`,
        "data-edge-id": link.id,
        opacity: dim ? "0.15" : "1",
      });
      const markerId = isSelected
        ? "viz-arrow-accent"
        : link.kind === "relation"
          ? "viz-arrow-rel"
          : link.kind === "mentions"
            ? "viz-arrow-mentions"
            : "viz-arrow-struct";
      const dash =
        link.kind === "mentions"
          ? "5 3"
          : link.kind === "structure"
            ? "2 3"
            : link.kind === "sameas"
              ? "7 3"
              : null;

      // Invisible wide hit area so thin edges are effortless to click.
      g.append(
        svgEl("line", {
          x1,
          y1,
          x2,
          y2,
          stroke: "transparent",
          "stroke-width": 12,
        }),
      );
      g.append(
        svgEl("line", {
          x1,
          y1,
          x2,
          y2,
          stroke: isSelected ? "#99efcd" : link.color,
          "stroke-width":
            link.kind === "relation"
              ? Math.min(4.2, 1.5 + link.evidenceCount * 0.55)
              : link.kind === "mentions"
                ? 1.4
                : 1.15,
          "stroke-dasharray": dash,
          "marker-end": link.kind === "sameas" ? null : `url(#${markerId})`,
        }),
      );

      const labelVisible =
        isSelected ||
        hoveredEdgeId === link.id ||
        (showEdgeLabels && (link.kind === "relation" || adjacent)) ||
        (Boolean(selectedNodeId) && adjacent && link.kind === "relation");
      if (labelVisible) {
        const lbl = svgEl("text", {
          x: (x1 + x2) / 2,
          y: (y1 + y2) / 2 - 5,
          "text-anchor": "middle",
          class: "viz-edge-label",
        });
        lbl.textContent = truncate(link.label, 22);
        g.append(lbl);
      }

      const title = svgEl("title");
      title.textContent = `${model.byId.get(link.source)?.name ?? link.source} → ${link.label} → ${model.byId.get(link.target)?.name ?? link.target}`;
      g.append(title);

      g.addEventListener("mouseenter", () => {
        hoveredEdgeId = link.id;
        hoverHint.hidden = false;
        hoverHint.replaceChildren(
          h("strong", link.label),
          h(
            "span",
            ` ${model.byId.get(link.source)?.name ?? ""} → ${model.byId.get(link.target)?.name ?? ""}`,
          ),
        );
      });
      g.addEventListener("mouseleave", () => {
        if (hoveredEdgeId === link.id) hoveredEdgeId = null;
        hoverHint.hidden = true;
      });
      linksG.append(g);
    }

    for (const node of model.nodes) {
      const p = positions.get(node.id);
      if (!p) continue;
      const isSelected = selectedNodeId === node.id;
      const dim = Boolean(selection) && !neighborSet.has(node.id);
      const g = svgEl("g", {
        class: `viz-node viz-node-${node.kind.toLowerCase()}${isSelected ? " selected" : ""}`,
        "data-node-id": node.id,
        opacity: dim ? "0.24" : "1",
        transform: `translate(${p.x} ${p.y})`,
      });

      const stroke = isSelected ? "#ffffff" : "#0b141a";
      const strokeWidth = isSelected ? 2.8 : 1.6;
      if (node.kind === "entity") {
        g.append(
          svgEl("circle", {
            r: node.radius,
            fill: node.color,
            stroke,
            "stroke-width": strokeWidth,
          }),
        );
      } else if (node.kind === "Document") {
        g.append(
          svgEl("rect", {
            x: -16,
            y: -11,
            width: 32,
            height: 22,
            rx: 5,
            fill: "#162a3d",
            stroke: isSelected ? "#ffffff" : node.color,
            "stroke-width": isSelected ? 2.6 : 2,
          }),
        );
      } else if (node.kind === "Section") {
        const r = node.radius + 2;
        g.append(
          svgEl("polygon", {
            points: `0,${-r} ${r},0 0,${r} ${-r},0`,
            fill: "#231d38",
            stroke: isSelected ? "#ffffff" : node.color,
            "stroke-width": isSelected ? 2.6 : 1.8,
          }),
        );
      } else {
        const r = node.radius;
        g.append(
          svgEl("rect", {
            x: -r,
            y: -r,
            width: r * 2,
            height: r * 2,
            rx: 2,
            fill: "#1d2c36",
            stroke: isSelected ? "#ffffff" : node.color,
            "stroke-width": isSelected ? 2.4 : 1.6,
          }),
        );
      }

      const nameText = svgEl("text", {
        y: node.radius + 13,
        "text-anchor": "middle",
        class: "viz-node-label",
      });
      nameText.textContent = truncate(node.name, 22);
      g.append(nameText);

      if (showTypeLabels) {
        const typeText = svgEl("text", {
          y: node.radius + 24,
          "text-anchor": "middle",
          class: "viz-node-type",
          fill: node.color,
        });
        typeText.textContent = truncate(node.typeName, 18);
        g.append(typeText);
      }

      const title = svgEl("title");
      title.textContent = `${node.name} · Type: ${node.typeName} (${node.typeId})${node.definition ? `\n${node.definition}` : ""}`;
      g.append(title);
      nodesG.append(g);
    }
  }

  // ---- Force animation & pointer navigation -------------------------------
  function stepLoop() {
    if (!model.nodes.length || reducedMotion) {
      rafId = null;
      return;
    }
    const bodies = model.nodes.map((n) => ({
      id: n.id,
      radius: n.radius,
      pinned: pinned.has(n.id),
    }));
    for (let i = 0; i < 2; i += 1) {
      forceTick(positions, velocities, bodies, model.links, {
        width: WIDTH,
        height: HEIGHT,
        alpha,
        spacing,
      });
    }
    alpha *= 0.94;
    renderSvg();
    if (alpha > 0.018) {
      rafId = requestAnimationFrame(stepLoop);
    } else {
      alpha = 0;
      rafId = null;
    }
  }

  function heat(level = 0.75) {
    if (reducedMotion) return;
    alpha = Math.max(alpha, level);
    if (rafId === null) rafId = requestAnimationFrame(stepLoop);
  }

  function rebuildGraph(resetLayout) {
    model = buildGraphModel();
    if (resetLayout || !positions.size) {
      positions = layoutGraph(model.nodes, model.links, { spacing });
      velocities = new Map();
      pinned = new Set();
      view = fitView(positions);
    } else {
      const fresh = layoutGraph(model.nodes, model.links, { spacing });
      for (const n of model.nodes) {
        if (!positions.has(n.id)) positions.set(n.id, fresh.get(n.id));
      }
    }
    if (selection) {
      const exists =
        selection.kind === "node"
          ? model.byId.has(selection.id)
          : model.linkById.has(selection.id);
      if (!exists) selection = null;
    }
    renderSvg();
    renderInspector();
    heat(resetLayout ? 0.65 : 0.45);
  }

  function viewBoxPoint(clientX, clientY) {
    const ctm = svg.getScreenCTM();
    if (!ctm) return null;
    const pt = new DOMPoint(clientX, clientY).matrixTransform(ctm.inverse());
    return { x: pt.x, y: pt.y };
  }

  function worldPoint(clientX, clientY) {
    const vb = viewBoxPoint(clientX, clientY);
    if (!vb) return null;
    return { x: (vb.x - view.x) / view.k, y: (vb.y - view.y) / view.k };
  }

  function zoomBy(factor) {
    const nextK = clamp(view.k * factor, MIN_ZOOM, MAX_ZOOM);
    const ratio = nextK / view.k;
    const cx = WIDTH / 2;
    const cy = HEIGHT / 2;
    view = {
      k: nextK,
      x: cx - (cx - view.x) * ratio,
      y: cy - (cy - view.y) * ratio,
    };
    renderSvg();
  }

  canvasWrap.addEventListener(
    "wheel",
    (event) => {
      event.preventDefault();
      const vb = viewBoxPoint(event.clientX, event.clientY);
      if (!vb) return;
      const factor = event.deltaY < 0 ? 1.12 : 0.89;
      const nextK = clamp(view.k * factor, MIN_ZOOM, MAX_ZOOM);
      const ratio = nextK / view.k;
      view = {
        k: nextK,
        x: vb.x - (vb.x - view.x) * ratio,
        y: vb.y - (vb.y - view.y) * ratio,
      };
      renderSvg();
    },
    { passive: false },
  );

  svg.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    const nodeTarget = event.target.closest?.("[data-node-id]");
    const edgeTarget = event.target.closest?.("[data-edge-id]");
    svg.setPointerCapture(event.pointerId);
    if (nodeTarget) {
      drag = { kind: "node", nodeId: nodeTarget.dataset.nodeId, moved: false };
    } else if (edgeTarget) {
      drag = { kind: "edge", edgeId: edgeTarget.dataset.edgeId, moved: false };
    } else {
      const vb = viewBoxPoint(event.clientX, event.clientY);
      if (!vb) return;
      drag = { kind: "pan", startVb: vb, originX: view.x, originY: view.y, moved: false };
    }
  });

  svg.addEventListener("pointermove", (event) => {
    if (!drag) return;
    if (drag.kind === "pan") {
      const vb = viewBoxPoint(event.clientX, event.clientY);
      if (!vb) return;
      const dx = vb.x - drag.startVb.x;
      const dy = vb.y - drag.startVb.y;
      if (Math.hypot(dx, dy) > 3) drag.moved = true;
      view = { ...view, x: drag.originX + dx, y: drag.originY + dy };
      renderSvg();
    } else if (drag.kind === "node") {
      const wp = worldPoint(event.clientX, event.clientY);
      if (!wp) return;
      drag.moved = true;
      pinned.add(drag.nodeId);
      positions.set(drag.nodeId, { x: wp.x, y: wp.y });
      velocities.set(drag.nodeId, { x: 0, y: 0 });
      heat(0.35);
      renderSvg();
    }
  });

  function endDrag(event) {
    if (!drag) return;
    const finished = drag;
    drag = null;
    try {
      svg.releasePointerCapture(event.pointerId);
    } catch {
      // Ignore if pointer capture already released.
    }
    if (finished.moved) return;
    if (finished.kind === "node") {
      const same = selection?.kind === "node" && selection.id === finished.nodeId;
      selectItem(same ? null : { kind: "node", id: finished.nodeId });
    } else if (finished.kind === "edge") {
      const same = selection?.kind === "edge" && selection.id === finished.edgeId;
      selectItem(same ? null : { kind: "edge", id: finished.edgeId });
    } else {
      selectItem(null, { scrollSource: false });
    }
  }

  svg.addEventListener("pointerup", endDrag);
  svg.addEventListener("pointercancel", endDrag);
  svg.addEventListener("dblclick", (event) => {
    const nodeTarget = event.target.closest?.("[data-node-id]");
    if (!nodeTarget) return;
    const nodeId = nodeTarget.dataset.nodeId;
    if (pinned.has(nodeId)) {
      pinned.delete(nodeId);
      heat(0.6);
      return;
    }
    const p = positions.get(nodeId);
    if (!p) return;
    const nextK = clamp(Math.max(view.k, 1.4), MIN_ZOOM, MAX_ZOOM);
    view = { k: nextK, x: WIDTH / 2 - p.x * nextK, y: HEIGHT / 2 - p.y * nextK };
    renderSvg();
  });

  // ---- Synchronized Source Reader & Minimap -------------------------------
  function entityMarksForSource(revisionId, byteMap, text) {
    const marks = [];
    const seen = new Set();
    for (const entity of graph.entities ?? []) {
      const classId = entity.properties?.class_id || "untyped";
      if (hiddenClasses.has(classId)) continue;
      const repId = repOf(entity.entity_id);
      const cls = palette.byId.get(classId);
      const color = cls?.color ?? "#7dd3fc";
      const typeName = cls?.name ?? classId;
      const entityName = entity.properties?.name || entity.entity_id;
      for (const eid of entity.evidence_ids ?? []) {
        const ev = evidenceById.get(eid);
        if (!ev?.span || ev.span.revision_id !== revisionId) continue;
        const baseRange = byteSpanToCharRange(byteMap, ev.span.start, ev.span.end);
        if (baseRange.end <= baseRange.start) continue;
        for (const range of refineEntityRanges(text, baseRange, entityName)) {
          if (range.end <= range.start) continue;
          const dedupeKey = `${range.start}:${range.end}:${repId}`;
          if (seen.has(dedupeKey)) continue;
          seen.add(dedupeKey);
          marks.push({
            start: range.start,
            end: range.end,
            entityId: entity.entity_id,
            repId,
            entityName,
            typeName,
            classId,
            color,
          });
        }
      }
    }
    return marks.sort((a, b) => a.start - b.start || a.end - b.end || a.repId.localeCompare(b.repId));
  }

  function relationMarksForSource(revisionId, byteMap) {
    const marks = [];
    const seen = new Set();
    for (const sup of graph.supports ?? []) {
      const srcEntity = entityById.get(sup.source_id);
      const tgtEntity = entityById.get(sup.target_id);
      const srcClass = srcEntity?.properties?.class_id || "untyped";
      const tgtClass = tgtEntity?.properties?.class_id || "untyped";
      if (hiddenClasses.has(srcClass) || hiddenClasses.has(tgtClass)) continue;
      const srcRep = repOf(sup.source_id);
      const tgtRep = repOf(sup.target_id);
      const edgeId = `rel:${srcRep}|${sup.predicate_id}|${tgtRep}`;
      const label = predicateNames.get(sup.predicate_id) || sup.predicate_id;
      const srcName =
        entityById.get(srcRep)?.properties?.name || srcEntity?.properties?.name || srcRep;
      const tgtName =
        entityById.get(tgtRep)?.properties?.name || tgtEntity?.properties?.name || tgtRep;
      for (const eid of sup.evidence_ids ?? []) {
        const ev = evidenceById.get(eid);
        if (!ev?.span || ev.span.revision_id !== revisionId) continue;
        const range = byteSpanToCharRange(byteMap, ev.span.start, ev.span.end);
        if (range.end <= range.start) continue;
        const dedupeKey = `${range.start}:${range.end}:${edgeId}`;
        if (seen.has(dedupeKey)) continue;
        seen.add(dedupeKey);
        marks.push({
          start: range.start,
          end: range.end,
          edgeId,
          predicateId: sup.predicate_id,
          label,
          srcName,
          tgtName,
          color: "#85dbff",
        });
      }
    }
    return marks.sort(
      (a, b) => a.start - b.start || a.end - b.end || a.edgeId.localeCompare(b.edgeId),
    );
  }

  function renderMinimap(textLength, entityMarks, relationMarks, activeRanges) {
    minimapSvg.replaceChildren();
    if (!textLength) return;
    const scale = (pos) => (pos / Math.max(1, textLength)) * 400;
    minimapSvg.append(svgEl("rect", { x: 0, y: 0, width: 400, height: 18, fill: "#101820", rx: 3 }));
    for (const r of relationMarks) {
      const x = scale(r.start);
      const w = Math.max(2, scale(r.end) - x);
      minimapSvg.append(
        svgEl("rect", { x, y: 12, width: w, height: 4, fill: r.color, opacity: "0.5", rx: 1 }),
      );
    }
    for (const m of entityMarks) {
      const x = scale(m.start);
      const w = Math.max(2, scale(m.end) - x);
      minimapSvg.append(
        svgEl("rect", { x, y: 3, width: w, height: 8, fill: m.color, opacity: "0.75", rx: 1 }),
      );
    }
    for (const r of activeRanges) {
      const x = scale(r.start);
      const w = Math.max(3, scale(r.end) - x);
      minimapSvg.append(
        svgEl("rect", { x, y: 1, width: w, height: 16, fill: "#ffffff", opacity: "0.9", rx: 1 }),
      );
    }
  }

  function focusGraphNode(nodeId) {
    selectItem({ kind: "node", id: nodeId }, { scrollSource: false });
    const p = positions.get(nodeId);
    if (p) {
      const nextK = clamp(Math.max(view.k, 1.25), MIN_ZOOM, MAX_ZOOM);
      view = { k: nextK, x: WIDTH / 2 - p.x * nextK, y: HEIGHT / 2 - p.y * nextK };
      renderSvg();
    }
  }

  function renderSourceReader({ scrollToSelection = false } = {}) {
    readerBox.replaceChildren();
    minimapSvg.replaceChildren();
    if (!activeSourceId) {
      sourceMeta.textContent = "No captured sources in this graph read.";
      readerBox.append(h("p", "Capture a source and publish facts to inspect source provenance."));
      return;
    }
    if (!activeSourceDoc || activeSourceDoc.id !== activeSourceId) {
      sourceMeta.textContent = "Loading source text…";
      return;
    }

    const text = activeSourceDoc.text || "";
    const byteMap = utf8ByteToCharMap(text);
    const entityMarks = entityMarksForSource(activeSourceId, byteMap, text);
    const relationMarks = showRelationMarks ? relationMarksForSource(activeSourceId, byteMap) : [];
    const activeSpans = [];
    for (const item of selectedEvidenceSpans()) {
      if (item.span?.revision_id !== activeSourceId || item.span.end <= item.span.start) continue;
      const baseRange = byteSpanToCharRange(byteMap, item.span.start, item.span.end);
      if (item.entityNames?.length) {
        const refined = item.entityNames.flatMap((n) => refineEntityRanges(text, baseRange, n));
        activeSpans.push(...(refined.length ? refined : [baseRange]));
      } else {
        activeSpans.push(baseRange);
      }
    }

    const relSummary = showRelationMarks ? ` · ${relationMarks.length} relation support(s)` : "";
    sourceMeta.textContent = activeSpans.length
      ? `${activeSpans.length} highlighted span(s) for selection · ${entityMarks.length} entity mention(s)${relSummary}`
      : `${entityMarks.length} entity mention(s)${relSummary} in this source`;

    renderMinimap(text.length, entityMarks, relationMarks, activeSpans);

    // Cut text cleanly at all entity, relation, and active-range boundaries (no nested spans).
    const boundaries = new Set([0, text.length]);
    for (const m of entityMarks) {
      boundaries.add(m.start);
      boundaries.add(m.end);
    }
    for (const r of relationMarks) {
      boundaries.add(r.start);
      boundaries.add(r.end);
    }
    for (const r of activeSpans) {
      boundaries.add(r.start);
      boundaries.add(r.end);
    }
    const cuts = [...boundaries].sort((a, b) => a - b);
    const selectedEntityId =
      selection?.kind === "node" && model.byId.get(selection.id)?.kind === "entity"
        ? selection.id
        : null;
    const selectedEdgeId = selection?.kind === "edge" ? selection.id : null;

    const pre = h("div", null, "viz-doc-text");
    let firstActiveNode = null;
    for (let i = 0; i < cuts.length - 1; i += 1) {
      const start = cuts[i];
      const end = cuts[i + 1];
      if (end <= start) continue;
      const slice = text.slice(start, end);
      const isSelectedRange = activeSpans.some((r) => start < r.end && end > r.start);
      const coveringEntities = entityMarks.filter((m) => m.start <= start && m.end >= end);
      const coveringRelations = relationMarks.filter((r) => r.start <= start && r.end >= end);

      let bestEntity = null;
      for (const m of coveringEntities) {
        if (!bestEntity) bestEntity = m;
        else if (m.repId === selectedEntityId) bestEntity = m;
        else if (
          bestEntity.repId !== selectedEntityId &&
          m.end - m.start < bestEntity.end - bestEntity.start
        ) {
          bestEntity = m;
        }
      }
      const bestRelation =
        coveringRelations.find((r) => r.edgeId === selectedEdgeId) ?? coveringRelations[0] ?? null;

      if (!bestEntity && !bestRelation && !isSelectedRange) {
        pre.append(document.createTextNode(slice));
      } else {
        const classes = ["viz-mark"];
        if (bestEntity) classes.push("viz-mark-entity");
        if (bestRelation) classes.push(bestEntity ? "viz-mark-rel-under" : "viz-mark-relation");
        if (isSelectedRange) classes.push("viz-mark-active");

        const span = h("mark", null, classes.join(" "));
        if (bestEntity) {
          span.style.setProperty("--mark-color", bestEntity.color);
          const relNote = bestRelation
            ? ` · In relation: ${bestRelation.srcName} → ${bestRelation.label} → ${bestRelation.tgtName}`
            : "";
          span.title = `${bestEntity.entityName} · ${bestEntity.typeName} (${bestEntity.classId})${relNote} — click to select in graph`;
          span.addEventListener("click", () => focusGraphNode(bestEntity.repId));
        } else if (bestRelation) {
          span.style.setProperty("--mark-color", bestRelation.color);
          span.title = `${bestRelation.srcName} → ${bestRelation.label} → ${bestRelation.tgtName} — click to select relation in graph`;
          span.addEventListener("click", () => {
            selectItem({ kind: "edge", id: bestRelation.edgeId }, { scrollSource: false });
          });
        }
        span.append(document.createTextNode(slice));
        if (isSelectedRange && !firstActiveNode) firstActiveNode = span;
        pre.append(span);
      }

      // Emit inline type pills for EVERY entity ending at this boundary (never drop co-spanning entities).
      const endingEntities = entityMarks.filter((m) => m.end === end);
      const seenEntityPills = new Set();
      for (const em of endingEntities) {
        if (seenEntityPills.has(em.repId)) continue;
        seenEntityPills.add(em.repId);
        const tag = h("span", em.typeName, "viz-inline-type");
        tag.style.color = em.color;
        tag.style.borderColor = em.color;
        tag.title = `${em.entityName} · ${em.typeName} (${em.classId}) — click to select in graph`;
        tag.addEventListener("click", () => focusGraphNode(em.repId));
        pre.append(tag);
      }

      // Emit clickable relation pills at the end of each relation support span.
      const endingRelations = relationMarks.filter((r) => r.end === end);
      const seenRelPills = new Set();
      for (const rm of endingRelations) {
        if (seenRelPills.has(rm.edgeId)) continue;
        seenRelPills.add(rm.edgeId);
        const isActiveRel = rm.edgeId === selectedEdgeId;
        const pill = h(
          "span",
          `\u2197 ${rm.label}`,
          `viz-inline-rel${isActiveRel ? " viz-inline-rel-active" : ""}`,
        );
        pill.title = `${rm.srcName} → ${rm.label} → ${rm.tgtName} — click to select relation in graph`;
        pill.addEventListener("click", () => {
          selectItem({ kind: "edge", id: rm.edgeId }, { scrollSource: false });
        });
        pre.append(pill);
      }
    }

    readerBox.append(pre);
    if (scrollToSelection && firstActiveNode) {
      firstActiveNode.scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth", block: "center" });
    }
  }

  minimapSvg.addEventListener("click", (event) => {
    if (!activeSourceDoc?.text) return;
    const rect = minimapSvg.getBoundingClientRect();
    const frac = clamp((event.clientX - rect.left) / Math.max(1, rect.width), 0, 1);
    readerBox.scrollTop = frac * Math.max(0, readerBox.scrollHeight - readerBox.clientHeight);
  });

  async function loadSource(id, { scrollToSelection = false } = {}) {
    activeSourceId = id;
    if (id && [...sourceSelect.options].some((o) => o.value === id)) {
      sourceSelect.value = id;
    }
    if (!id) {
      activeSourceDoc = null;
      renderSourceReader();
      return;
    }
    try {
      activeSourceDoc = await fetchSource(id);
      if (activeSourceId === id) renderSourceReader({ scrollToSelection });
    } catch (err) {
      sourceMeta.textContent = err.message || "Could not load source text";
    }
  }

  sourceSelect.addEventListener("change", () => {
    loadSource(sourceSelect.value, { scrollToSelection: false });
  });

  // Initial render
  renderLegend();
  rebuildGraph(true);
  if (activeSourceId) {
    loadSource(activeSourceId, { scrollToSelection: false });
  } else {
    renderSourceReader();
  }

  return shell;
}
