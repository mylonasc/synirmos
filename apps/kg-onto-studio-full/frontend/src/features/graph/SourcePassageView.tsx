import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  BookOpen,
  ChevronLeft,
  ChevronRight,
  FileText,
  GitBranch,
  Layers,
  Loader2,
  Tag,
} from "lucide-react";
import type {
  EntityCitationsResponse,
  SubgraphEdge,
  SubgraphEvidence,
  SubgraphNode,
} from "../../api/types";
import { classColor, cn } from "../../lib/utils";
import { SourceSpanReader } from "./SourceSpanReader";
import { primaryClassOf, type MergedSubgraph } from "./types";

export interface AnnotatedPassage {
  id: string;
  kind: string;
  title: string;
  documentTitle: string | null;
  pages: number[];
  sourceKey: string | null;
  locatorRef: string | null;
  revisionId: string | null;
  spanStart: number | null;
  spanEnd: number | null;
  text: string;
  entities: SubgraphNode[];
  relations: SubgraphEdge[];
}

export interface PassageHighlightSegment {
  text: string;
  entity: SubgraphNode | null;
  isActive: boolean;
  isRelationEndpoint: boolean;
}

function extractLocatorRef(raw: string | null | undefined): string | null {
  if (!raw) return null;
  // Matches "#/texts/14" inside either "document:<hash>:#/texts/14" or "#/texts/14@page:2:bbox:..."
  const hashIdx = raw.indexOf("#/");
  if (hashIdx < 0) return null;
  const tail = raw.slice(hashIdx);
  const atIdx = tail.indexOf("@");
  return atIdx >= 0 ? tail.slice(0, atIdx) : tail;
}

function formatPages(pages: number[]): string | null {
  if (!pages.length) return null;
  const sorted = [...new Set(pages)].sort((a, b) => a - b);
  if (sorted.length === 1) return `p. ${sorted[0]}`;
  return `pp. ${sorted[0]}–${sorted[sorted.length - 1]}`;
}

function escapeRegExp(str: string): string {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Extracts grounded source passages from a merged subgraph (works for both
 * Docling PDF Sections/Tables/Figures and Text/Markdown Chunks).
 */
export function buildAnnotatedPassages(merged: MergedSubgraph): AnnotatedPassage[] {
  const nodeById = new Map(merged.entities.map((e) => [e.entity_id, e]));
  const evidenceById = new Map(merged.evidence.map((ev) => [ev.evidence_id, ev]));

  // Map structural node ID -> mentioned domain entity IDs
  const mentionsByStruct = new Map<string, Set<string>>();
  for (const [src, target] of merged.structureMentions) {
    if (!nodeById.has(target)) continue;
    let bucket = mentionsByStruct.get(src);
    if (!bucket) {
      bucket = new Set();
      mentionsByStruct.set(src, bucket);
    }
    bucket.add(target);
  }

  // Also map locatorRef ("#/texts/14") -> entity IDs & edge IDs via evidence.locator
  const entitiesByLocRef = new Map<string, Set<string>>();
  for (const ent of merged.entities) {
    for (const eid of ent.evidence_ids) {
      const ev = evidenceById.get(eid);
      const ref = extractLocatorRef(
        ev?.locator ?? (typeof ev?.properties?.locator === "string" ? ev.properties.locator : null),
      );
      if (!ref) continue;
      let bucket = entitiesByLocRef.get(ref);
      if (!bucket) {
        bucket = new Set();
        entitiesByLocRef.set(ref, bucket);
      }
      bucket.add(ent.entity_id);
    }
  }

  const edgesByLocRef = new Map<string, Set<string>>();
  for (const edge of merged.supports) {
    for (const eid of edge.evidence_ids) {
      const ev = evidenceById.get(eid);
      const ref = extractLocatorRef(
        ev?.locator ?? (typeof ev?.properties?.locator === "string" ? ev.properties.locator : null),
      );
      if (!ref) continue;
      let bucket = edgesByLocRef.get(ref);
      if (!bucket) {
        bucket = new Set();
        edgesByLocRef.set(ref, bucket);
      }
      bucket.add(edge.relationship_id);
    }
  }

  // Prefer container nodes (Section/Table/Figure) that carry text; fall back to Chunk nodes
  // that aren't already represented by their owner container.
  const ownerWithText = new Set<string>();
  const rawPassages: Array<{
    id: string;
    kind: string;
    title: string;
    documentTitle: string | null;
    pages: number[];
    sourceKey: string | null;
    locatorRef: string | null;
    revisionId: string | null;
    spanStart: number | null;
    spanEnd: number | null;
    text: string;
    childIds: string[];
  }> = [];

  for (const sn of merged.structureNodes) {
    const kind = String(sn.kind ?? "");
    const text = typeof sn.text === "string" ? sn.text.trim() : "";
    if (!text) continue;
    if (kind === "Section" || kind === "Table" || kind === "Figure" || kind === "Note") {
      const id = String(sn.id ?? "");
      ownerWithText.add(id);
      const sourceKey = typeof sn.source_key === "string" ? sn.source_key : null;
      const pagesRaw = Array.isArray(sn.pages) ? sn.pages : [];
      rawPassages.push({
        id,
        kind,
        title: String(sn.heading ?? sn.title ?? sn.key ?? kind),
        documentTitle: typeof sn.document_title === "string" ? sn.document_title : null,
        pages: pagesRaw.filter((p): p is number => typeof p === "number"),
        sourceKey,
        locatorRef: extractLocatorRef(sourceKey),
        revisionId: typeof sn.revision_id === "string" ? sn.revision_id : null,
        spanStart: typeof sn.span_start === "number" ? sn.span_start : null,
        spanEnd: typeof sn.span_end === "number" ? sn.span_end : null,
        text,
        childIds: [],
      });
    }
  }

  const byOwnerId = new Map(rawPassages.map((p) => [p.id, p]));

  for (const sn of merged.structureNodes) {
    const kind = String(sn.kind ?? "");
    if (kind !== "Chunk") continue;
    const id = String(sn.id ?? "");
    const ownerId = typeof sn.owner_id === "string" ? sn.owner_id : null;
    if (ownerId && ownerWithText.has(ownerId)) {
      byOwnerId.get(ownerId)?.childIds.push(id);
      continue;
    }
    const text = typeof sn.text === "string" ? sn.text.trim() : "";
    if (!text) continue;
    const sourceKey = typeof sn.source_key === "string" ? sn.source_key : null;
    const pagesRaw = Array.isArray(sn.pages) ? sn.pages : [];
    rawPassages.push({
      id,
      kind: "Chunk",
      title: String(sn.heading ?? sn.title ?? "Passage"),
      documentTitle: typeof sn.document_title === "string" ? sn.document_title : null,
      pages: pagesRaw.filter((p): p is number => typeof p === "number"),
      sourceKey,
      locatorRef: extractLocatorRef(sourceKey),
      revisionId: typeof sn.revision_id === "string" ? sn.revision_id : null,
      spanStart: typeof sn.span_start === "number" ? sn.span_start : null,
      spanEnd: typeof sn.span_end === "number" ? sn.span_end : null,
      text,
      childIds: [],
    });
  }

  const passages: AnnotatedPassage[] = rawPassages.map((p) => {
    const entIdSet = new Set<string>();
    for (const id of mentionsByStruct.get(p.id) ?? []) entIdSet.add(id);
    for (const cid of p.childIds) {
      for (const id of mentionsByStruct.get(cid) ?? []) entIdSet.add(id);
    }
    if (p.locatorRef) {
      for (const id of entitiesByLocRef.get(p.locatorRef) ?? []) entIdSet.add(id);
    }
    // Also match byte-span evidence that falls within this chunk's [spanStart, spanEnd)
    if (p.revisionId && p.spanStart !== null && p.spanEnd !== null && p.spanEnd > p.spanStart) {
      for (const ent of merged.entities) {
        for (const eid of ent.evidence_ids) {
          const ev = evidenceById.get(eid);
          if (
            ev?.span &&
            ev.span.revision_id === p.revisionId &&
            ev.span.start >= p.spanStart &&
            ev.span.start < p.spanEnd
          ) {
            entIdSet.add(ent.entity_id);
          }
        }
      }
    }

    const entities = [...entIdSet]
      .map((id) => nodeById.get(id))
      .filter((n): n is SubgraphNode => Boolean(n))
      .sort((a, b) => (a.properties.name ?? "").localeCompare(b.properties.name ?? ""));

    // Relations grounded in this passage: explicitly evidenced by this locator/span,
    // OR connecting two entities mentioned in this passage.
    const directEdgeIds = p.locatorRef ? edgesByLocRef.get(p.locatorRef) : undefined;
    const relations = merged.supports.filter((edge) => {
      if (directEdgeIds?.has(edge.relationship_id)) return true;
      if (p.revisionId && p.spanStart !== null && p.spanEnd !== null && p.spanEnd > p.spanStart) {
        const hasSpan = edge.evidence_ids.some((eid) => {
          const ev = evidenceById.get(eid);
          return Boolean(
            ev?.span &&
              ev.span.revision_id === p.revisionId &&
              ev.span.start >= p.spanStart! &&
              ev.span.start < p.spanEnd!,
          );
        });
        if (hasSpan) return true;
      }
      return entIdSet.has(edge.source_id) && entIdSet.has(edge.target_id);
    });

    return {
      id: p.id,
      kind: p.kind,
      title: p.title,
      documentTitle: p.documentTitle,
      pages: p.pages,
      sourceKey: p.sourceKey,
      locatorRef: p.locatorRef,
      revisionId: p.revisionId,
      spanStart: p.spanStart,
      spanEnd: p.spanEnd,
      text: p.text,
      entities,
      relations,
    };
  });

  // Sort: passages with extracted relations/entities first, then by page/offset order
  passages.sort((a, b) => {
    const aHas = a.entities.length > 0 || a.relations.length > 0 ? 1 : 0;
    const bHas = b.entities.length > 0 || b.relations.length > 0 ? 1 : 0;
    if (bHas !== aHas) return bHas - aHas;
    const aRel = a.relations.length > 0 ? 1 : 0;
    const bRel = b.relations.length > 0 ? 1 : 0;
    if (bRel !== aRel) return bRel - aRel;
    const aPage = a.pages[0] ?? Number.MAX_SAFE_INTEGER;
    const bPage = b.pages[0] ?? Number.MAX_SAFE_INTEGER;
    if (aPage !== bPage) return aPage - bPage;
    return b.entities.length - a.entities.length || a.title.localeCompare(b.title);
  });

  return passages;
}

/**
 * Highlights all extracted entity mentions inline inside a passage, longest-match-first,
 * prioritizing the currently selected entity and endpoints of any selected relation.
 */
export function buildAnnotatedPassageSegments(
  text: string,
  entities: SubgraphNode[],
  options: {
    selectedNodeId: string | null;
    selectedEdge: SubgraphEdge | null;
    evidenceById?: Map<string, SubgraphEvidence>;
  },
): PassageHighlightSegment[] {
  if (!text) return [];
  if (entities.length === 0) {
    return [{ text, entity: null, isActive: false, isRelationEndpoint: false }];
  }

  const edgeEndpoints = new Set<string>();
  if (options.selectedEdge) {
    edgeEndpoints.add(options.selectedEdge.source_id);
    edgeEndpoints.add(options.selectedEdge.target_id);
  }

  // Collect candidate surface forms per entity (grounded quote + canonical name)
  const candidates: Array<{ term: string; entity: SubgraphNode; priority: number }> = [];
  for (const ent of entities) {
    const terms = new Set<string>();
    const name = typeof ent.properties.name === "string" ? ent.properties.name.trim() : "";
    if (name.length >= 2) terms.add(name);
    if (options.evidenceById) {
      for (const eid of ent.evidence_ids) {
        const q = options.evidenceById.get(eid)?.quote ?? options.evidenceById.get(eid)?.properties?.quote;
        if (typeof q === "string" && q.trim().length >= 2 && q.trim().length <= 120) {
          terms.add(q.trim());
        }
      }
    }
    const isSel = ent.entity_id === options.selectedNodeId;
    const isEnd = edgeEndpoints.has(ent.entity_id);
    const priority = isSel ? 3 : isEnd ? 2 : 1;
    for (const term of terms) {
      candidates.push({ term, entity: ent, priority });
    }
  }

  // Longest surface forms first, then active priority
  candidates.sort((a, b) => b.term.length - a.term.length || b.priority - a.priority);

  interface SpanMatch {
    start: number;
    end: number;
    entity: SubgraphNode;
    priority: number;
  }

  const matches: SpanMatch[] = [];
  const occupied = new Uint8Array(text.length);

  for (const cand of candidates) {
    const startsWord = /^[A-Za-z0-9]/.test(cand.term);
    const endsWord = /[A-Za-z0-9]$/.test(cand.term);
    // Allow flexible whitespace/hyphen matching so normalized names like "ℓ 2-norm" match "ℓ2-norm"
    const flexible = escapeRegExp(cand.term).replace(/\\?\s+/g, "\\s*");
    const pattern = `${startsWord ? "\\b" : ""}${flexible}${endsWord ? "\\b" : ""}`;
    let regex: RegExp;
    try {
      regex = new RegExp(pattern, "gi");
    } catch {
      continue;
    }
    let m: RegExpExecArray | null;
    while ((m = regex.exec(text)) !== null) {
      const start = m.index;
      const end = start + m[0].length;
      if (end <= start) break;
      let overlaps = false;
      for (let i = start; i < end; i++) {
        if (occupied[i]) {
          overlaps = true;
          break;
        }
      }
      if (!overlaps) {
        for (let i = start; i < end; i++) occupied[i] = 1;
        matches.push({ start, end, entity: cand.entity, priority: cand.priority });
      }
    }
  }

  if (matches.length === 0) {
    return [{ text, entity: null, isActive: false, isRelationEndpoint: false }];
  }

  matches.sort((a, b) => a.start - b.start);
  const segments: PassageHighlightSegment[] = [];
  let cursor = 0;

  for (const m of matches) {
    if (m.start > cursor) {
      segments.push({
        text: text.slice(cursor, m.start),
        entity: null,
        isActive: false,
        isRelationEndpoint: false,
      });
    }
    segments.push({
      text: text.slice(m.start, m.end),
      entity: m.entity,
      isActive: m.entity.entity_id === options.selectedNodeId,
      isRelationEndpoint: edgeEndpoints.has(m.entity.entity_id),
    });
    cursor = m.end;
  }

  if (cursor < text.length) {
    segments.push({
      text: text.slice(cursor),
      entity: null,
      isActive: false,
      isRelationEndpoint: false,
    });
  }

  return segments;
}

interface SourcePassageViewProps {
  merged: MergedSubgraph;
  selectedNodeId: string | null;
  selectedStructureNodeId: string | null;
  selectedEdge: SubgraphEdge | null;
  activeRevisionId: string | null;
  activeEvidenceId: string | null;
  entityCitations?: EntityCitationsResponse | null;
  loadingCitations?: boolean;
  expanded?: boolean;
  onSelectNode: (nodeId: string) => void;
  onSelectEdge: (edgeId: string) => void;
  onSelectEvidence: (evidenceId: string) => void;
}

export function SourcePassageView({
  merged,
  selectedNodeId,
  selectedStructureNodeId,
  selectedEdge,
  activeRevisionId,
  activeEvidenceId,
  entityCitations = null,
  loadingCitations = false,
  expanded = false,
  onSelectNode,
  onSelectEdge,
  onSelectEvidence,
}: SourcePassageViewProps) {
  const basePassages = useMemo(() => buildAnnotatedPassages(merged), [merged]);
  const evidenceById = useMemo(() => {
    const map = new Map(merged.evidence.map((e) => [e.evidence_id, e]));
    for (const ev of entityCitations?.citations ?? []) {
      if (!map.has(ev.evidence_id)) map.set(ev.evidence_id, ev);
    }
    return map;
  }, [merged.evidence, entityCitations]);
  const nodeById = useMemo(() => {
    const map = new Map(merged.entities.map((e) => [e.entity_id, e]));
    for (const p of entityCitations?.passages ?? []) {
      for (const e of p.entities) {
        if (!map.has(e.entity_id)) map.set(e.entity_id, e);
      }
    }
    return map;
  }, [merged.entities, entityCitations]);

  // Merge on-demand GestaltDB citations for the clicked node so every node has guaranteed passages
  const passages = useMemo(() => {
    const remote = entityCitations?.passages ?? [];
    if (remote.length === 0) return basePassages;
    const byId = new Map(basePassages.map((p) => [p.id, p]));
    const extras: AnnotatedPassage[] = [];
    for (const rp of remote) {
      if (byId.has(rp.id)) continue;
      const entIds = new Set(rp.entities.map((e) => e.entity_id));
      const relations = merged.supports.filter(
        (edge) => entIds.has(edge.source_id) && entIds.has(edge.target_id),
      );
      extras.push({
        id: rp.id,
        kind: rp.kind,
        title: rp.title,
        documentTitle: rp.document_title,
        pages: rp.pages,
        sourceKey: rp.source_key,
        locatorRef: extractLocatorRef(rp.source_key),
        revisionId: rp.revision_id,
        spanStart: rp.span_start,
        spanEnd: rp.span_end,
        text: rp.text,
        entities: rp.entities,
        relations,
      });
    }
    return extras.length > 0 ? [...extras, ...basePassages] : basePassages;
  }, [basePassages, entityCitations, merged.supports]);

  const [mode, setMode] = useState<"passages" | "raw">("passages");
  const [activePassageId, setActivePassageId] = useState<string | null>(null);
  const [onlyExtracted, setOnlyExtracted] = useState<boolean>(true);
  const [onlySelectedNodeCitations, setOnlySelectedNodeCitations] = useState<boolean>(false);
  const activeMarkRef = useRef<HTMLElement | null>(null);

  const selectedNodePassages = useMemo(() => {
    if (!selectedNodeId) return [];
    const remoteIds = new Set((entityCitations?.passages ?? []).map((p) => p.id));
    return passages.filter(
      (p) =>
        remoteIds.has(p.id) || p.entities.some((e) => e.entity_id === selectedNodeId),
    );
  }, [passages, selectedNodeId, entityCitations]);

  const visiblePassages = useMemo(() => {
    if (selectedNodeId && onlySelectedNodeCitations && selectedNodePassages.length > 0) {
      return selectedNodePassages;
    }
    if (!onlyExtracted) return passages;
    const withExtractions = passages.filter(
      (p) => p.entities.length > 0 || p.relations.length > 0,
    );
    return withExtractions.length > 0 ? withExtractions : passages;
  }, [passages, onlyExtracted, selectedNodeId, onlySelectedNodeCitations, selectedNodePassages]);

  // Reset node-only filter when deselecting a node
  useEffect(() => {
    if (!selectedNodeId) setOnlySelectedNodeCitations(false);
  }, [selectedNodeId]);

  // Auto-sync passage selection when user clicks a node, edge, structural node, or evidence
  useEffect(() => {
    if (passages.length === 0) return;

    if (selectedStructureNodeId) {
      const direct = passages.find((p) => p.id === selectedStructureNodeId);
      if (direct) {
        setActivePassageId(direct.id);
        setMode("passages");
        return;
      }
    }

    if (selectedNodeId && selectedNodePassages.length > 0) {
      // If an evidence item was explicitly clicked, prefer its passage; otherwise keep current if valid or jump to first citing passage
      if (activeEvidenceId) {
        const ev = evidenceById.get(activeEvidenceId);
        const locRef = extractLocatorRef(
          ev?.locator ??
            (typeof ev?.properties?.locator === "string" ? ev.properties.locator : null),
        );
        if (locRef) {
          const evMatch = selectedNodePassages.find((p) => p.locatorRef === locRef);
          if (evMatch) {
            setActivePassageId(evMatch.id);
            setMode("passages");
            return;
          }
        }
      }
      if (!selectedNodePassages.some((p) => p.id === activePassageId)) {
        setActivePassageId(selectedNodePassages[0].id);
        setMode("passages");
      }
      return;
    }

    if (activeEvidenceId) {
      const ev = evidenceById.get(activeEvidenceId);
      const locRef = extractLocatorRef(
        ev?.locator ?? (typeof ev?.properties?.locator === "string" ? ev.properties.locator : null),
      );
      if (locRef) {
        const match = passages.find((p) => p.locatorRef === locRef);
        if (match) {
          setActivePassageId(match.id);
          setMode("passages");
          return;
        }
      }
    }

    if (selectedEdge) {
      const match = passages.find((p) =>
        p.relations.some((r) => r.relationship_id === selectedEdge.relationship_id),
      );
      if (match) {
        setActivePassageId(match.id);
        setMode("passages");
        return;
      }
    }

    // Default to first visible passage when none is selected or current is no longer present
    if (!activePassageId || !passages.some((p) => p.id === activePassageId)) {
      const first = visiblePassages[0] ?? passages[0];
      if (first) setActivePassageId(first.id);
    }
  }, [
    passages,
    visiblePassages,
    selectedNodePassages,
    selectedNodeId,
    selectedStructureNodeId,
    selectedEdge,
    activeEvidenceId,
    evidenceById,
    activePassageId,
  ]);

  const activePassage = useMemo(() => {
    if (!visiblePassages.length && !passages.length) return null;
    return (
      passages.find((p) => p.id === activePassageId) ??
      visiblePassages[0] ??
      passages[0] ??
      null
    );
  }, [passages, visiblePassages, activePassageId]);

  const activeIdx = activePassage
    ? visiblePassages.findIndex((p) => p.id === activePassage.id)
    : -1;

  const segments = useMemo(() => {
    if (!activePassage) return [];
    return buildAnnotatedPassageSegments(activePassage.text, activePassage.entities, {
      selectedNodeId,
      selectedEdge,
      evidenceById,
    });
  }, [activePassage, selectedNodeId, selectedEdge, evidenceById]);

  useEffect(() => {
    if (activeMarkRef.current && typeof activeMarkRef.current.scrollIntoView === "function") {
      activeMarkRef.current.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }, [selectedNodeId, selectedEdge?.relationship_id, activePassage?.id]);

  // If no structured passages exist (e.g. legacy mock/minimal text subgraph with only revisionId),
  // fall back straight to the synchronized UTF-8 SourceSpanReader.
  const hasRawRevision = Boolean(activeRevisionId);
  const showRaw = mode === "raw" || (passages.length === 0 && hasRawRevision);

  if (showRaw) {
    return (
      <div className="flex flex-col gap-2">
        {passages.length > 0 && (
          <div className="flex items-center justify-between gap-2 text-[11px]">
            <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900 p-0.5">
              <button
                type="button"
                onClick={() => setMode("passages")}
                className="rounded-md px-2 py-0.5 text-slate-400 hover:text-slate-200"
              >
                Annotated Passages ({passages.length})
              </button>
              <button
                type="button"
                onClick={() => setMode("raw")}
                className="rounded-md bg-indigo-600/25 px-2 py-0.5 font-medium text-indigo-200"
              >
                UTF-8 Spans
              </button>
            </div>
          </div>
        )}
        <SourceSpanReader
          revisionId={activeRevisionId}
          evidenceList={merged.evidence}
          activeEvidenceId={activeEvidenceId}
          onSelectEvidence={onSelectEvidence}
        />
      </div>
    );
  }

  if (!activePassage) {
    return (
      <div className="flex h-48 flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/60 px-4 text-center">
        <BookOpen className="h-6 w-6 text-slate-600" />
        <p className="mt-2 text-xs font-medium text-slate-300">Source &amp; Passage View</p>
        <p className="mt-0.5 text-[11px] text-slate-500">
          Ingest a document or select an entity, edge, or evidence citation to inspect the grounded
          source passage with extracted entities and relations highlighted.
        </p>
      </div>
    );
  }

  const pageLabel = formatPages(activePassage.pages);
  let scrolledOnce = false;

  return (
    <section
      aria-label="Source passage viewer"
      className="flex flex-col rounded-xl border border-slate-800 bg-slate-950/85"
    >
      {/* Top header: title + mode switcher + passage navigation */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3 py-2">
        <div className="flex flex-wrap items-center gap-2">
          <BookOpen className="h-4 w-4 shrink-0 text-cyan-400" />
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
            Source View
          </h3>
          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
            {visiblePassages.length} passage{visiblePassages.length === 1 ? "" : "s"}
          </span>
          {loadingCitations && (
            <span className="inline-flex items-center gap-1 text-[10px] text-indigo-300">
              <Loader2 className="h-3 w-3 animate-spin" />
              loading citations…
            </span>
          )}
          {selectedNodeId && selectedNodePassages.length > 0 && (
            <button
              type="button"
              onClick={() => setOnlySelectedNodeCitations((v) => !v)}
              className={cn(
                "rounded-full border px-2 py-0.5 text-[10px] font-medium transition",
                onlySelectedNodeCitations
                  ? "border-amber-400/60 bg-amber-500/20 text-amber-100"
                  : "border-cyan-500/40 bg-cyan-500/10 text-cyan-200 hover:bg-cyan-500/20",
              )}
            >
              {selectedNodePassages.length} citing{" "}
              {nodeById.get(selectedNodeId)?.properties.name || "selected"}
            </button>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          {hasRawRevision && (
            <div className="inline-flex rounded-md border border-slate-800 bg-slate-900 p-0.5">
              <button
                type="button"
                onClick={() => setMode("passages")}
                className="rounded bg-indigo-600/25 px-1.5 py-0.5 text-[10px] font-medium text-indigo-200"
              >
                Passages
              </button>
              <button
                type="button"
                onClick={() => setMode("raw")}
                className="rounded px-1.5 py-0.5 text-[10px] text-slate-400 hover:text-slate-200"
              >
                UTF-8 Spans
              </button>
            </div>
          )}

          {passages.some((p) => p.entities.length === 0 && p.relations.length === 0) && (
            <label className="inline-flex cursor-pointer items-center gap-1 text-[10px] text-slate-400">
              <input
                type="checkbox"
                checked={onlyExtracted}
                onChange={(e) => setOnlyExtracted(e.target.checked)}
                className="rounded border-slate-700 bg-slate-950 accent-indigo-500"
              />
              With extractions
            </label>
          )}

          <div className="flex items-center gap-1 text-slate-400">
            <button
              type="button"
              disabled={visiblePassages.length <= 1}
              onClick={() => {
                const prev =
                  activeIdx <= 0 ? visiblePassages.length - 1 : activeIdx - 1;
                setActivePassageId(visiblePassages[prev].id);
              }}
              aria-label="Previous source passage"
              className="rounded border border-slate-800 p-0.5 text-slate-300 hover:bg-slate-800 disabled:opacity-30"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
            </button>
            <span className="font-mono text-[10px]">
              {activeIdx >= 0 ? activeIdx + 1 : 1}/{visiblePassages.length}
            </span>
            <button
              type="button"
              disabled={visiblePassages.length <= 1}
              onClick={() => {
                const next = (activeIdx + 1) % visiblePassages.length;
                setActivePassageId(visiblePassages[next].id);
              }}
              aria-label="Next source passage"
              className="rounded border border-slate-800 p-0.5 text-slate-300 hover:bg-slate-800 disabled:opacity-30"
            >
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </div>

      {/* Passage selector dropdown + metadata bar */}
      <div className="flex flex-wrap items-center gap-2 border-b border-slate-800/80 bg-slate-900/50 px-3 py-2">
        <select
          aria-label="Select source passage"
          value={activePassage.id}
          onChange={(e) => setActivePassageId(e.target.value)}
          className="min-w-0 flex-1 rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
        >
          {visiblePassages.map((p, idx) => {
            const pg = formatPages(p.pages);
            const summary = `${p.entities.length}E/${p.relations.length}R`;
            return (
              <option key={p.id} value={p.id}>
                {idx + 1}. [{p.kind}] {p.title.slice(0, 48)}
                {pg ? ` (${pg})` : ""} — {summary}
              </option>
            );
          })}
        </select>

        <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
          <span className="inline-flex items-center gap-1 rounded bg-sky-500/15 px-1.5 py-0.5 font-medium text-sky-200">
            <Layers className="h-2.5 w-2.5" />
            {activePassage.kind}
          </span>
          {pageLabel && (
            <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-slate-300">
              {pageLabel}
            </span>
          )}
          {activePassage.documentTitle && (
            <span
              title={activePassage.documentTitle}
              className="inline-flex max-w-[160px] items-center gap-1 truncate rounded bg-slate-900 px-1.5 py-0.5 text-slate-400"
            >
              <FileText className="h-2.5 w-2.5 shrink-0" />
              <span className="truncate">{activePassage.documentTitle}</span>
            </span>
          )}
        </div>
      </div>

      {/* Annotated Passage Text with Inline Entity Mentions */}
      <div
        className={cn(
          "overflow-y-auto px-3.5 py-3 text-xs leading-6 text-slate-200",
          expanded ? "max-h-[420px]" : "max-h-64",
        )}
      >
        <p className="whitespace-pre-wrap break-words">
          {segments.map((seg, idx) => {
            if (!seg.entity) {
              return <span key={idx}>{seg.text}</span>;
            }
            const ent = seg.entity;
            const cls = primaryClassOf(ent);
            const palette = classColor(cls);
            const shouldRef =
              !scrolledOnce && (seg.isActive || seg.isRelationEndpoint);
            if (shouldRef) scrolledOnce = true;

            return (
              <mark
                key={`${ent.entity_id}-${idx}`}
                ref={shouldRef ? activeMarkRef : undefined}
                role="button"
                tabIndex={0}
                title={`${ent.properties.name || ent.entity_id} (${cls}) — click to select in graph`}
                onClick={() => onSelectNode(ent.entity_id)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onSelectNode(ent.entity_id);
                  }
                }}
                className={cn(
                  "mx-0.5 inline-flex cursor-pointer items-baseline gap-1 rounded px-1 py-0.5 align-baseline transition",
                  seg.isActive
                    ? "bg-amber-400/35 text-amber-50 ring-1 ring-amber-400"
                    : seg.isRelationEndpoint
                      ? "bg-cyan-500/30 text-cyan-50 ring-1 ring-cyan-400/80"
                      : cn(palette.bg, palette.text, "border", palette.border, "hover:brightness-125"),
                )}
              >
                <span className="font-medium">{seg.text}</span>
                <span className="rounded bg-slate-950/70 px-1 py-px text-[9px] font-semibold uppercase tracking-wide opacity-85">
                  {cls}
                </span>
              </mark>
            );
          })}
        </p>
      </div>

      {/* Grounded Entities & Relations extracted from this passage */}
      <div className="space-y-2.5 border-t border-slate-800 bg-slate-900/40 px-3 py-2.5">
        {/* Extracted Entities */}
        <div>
          <div className="mb-1.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            <Tag className="h-3 w-3 text-indigo-400" />
            Extracted Entities ({activePassage.entities.length})
          </div>
          {activePassage.entities.length === 0 ? (
            <p className="text-[11px] text-slate-500">
              No domain entities grounded in this passage.
            </p>
          ) : (
            <div className="flex flex-wrap gap-1.5">
              {activePassage.entities.map((ent) => {
                const cls = primaryClassOf(ent);
                const palette = classColor(cls);
                const isSelected = ent.entity_id === selectedNodeId;
                const isEndpoint =
                  selectedEdge !== null &&
                  (selectedEdge.source_id === ent.entity_id ||
                    selectedEdge.target_id === ent.entity_id);
                return (
                  <button
                    key={ent.entity_id}
                    type="button"
                    onClick={() => onSelectNode(ent.entity_id)}
                    className={cn(
                      "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium transition",
                      isSelected
                        ? "border-amber-400 bg-amber-500/20 text-amber-100"
                        : isEndpoint
                          ? "border-cyan-400/70 bg-cyan-500/20 text-cyan-100"
                          : cn(
                              palette.bg,
                              palette.border,
                              palette.text,
                              "hover:brightness-125",
                            ),
                    )}
                  >
                    <span className={cn("h-1.5 w-1.5 rounded-full", palette.dot)} />
                    <span>{ent.properties.name || ent.entity_id}</span>
                    <span className="text-[9px] opacity-75">· {cls}</span>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Extracted Relations */}
        <div>
          <div className="mb-1.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            <GitBranch className="h-3 w-3 text-cyan-400" />
            Extracted Relations ({activePassage.relations.length})
          </div>
          {activePassage.relations.length === 0 ? (
            <p className="text-[11px] text-slate-500">
              No relations extracted within this passage.
            </p>
          ) : (
            <div className="flex max-h-32 flex-col gap-1 overflow-y-auto pr-1">
              {activePassage.relations.map((rel) => {
                const src = nodeById.get(rel.source_id);
                const tgt = nodeById.get(rel.target_id);
                const isActive = selectedEdge?.relationship_id === rel.relationship_id;
                const srcPalette = src ? classColor(primaryClassOf(src)) : null;
                const tgtPalette = tgt ? classColor(primaryClassOf(tgt)) : null;
                return (
                  <button
                    key={rel.relationship_id}
                    type="button"
                    onClick={() => onSelectEdge(rel.relationship_id)}
                    className={cn(
                      "flex flex-wrap items-center gap-1.5 rounded-lg border px-2 py-1 text-left text-[11px] transition",
                      isActive
                        ? "border-amber-400/70 bg-amber-500/15 text-amber-100"
                        : "border-slate-800 bg-slate-950/75 text-slate-200 hover:border-slate-700",
                    )}
                  >
                    <span
                      className={cn(
                        "rounded px-1.5 py-0.5 font-medium",
                        srcPalette
                          ? cn(srcPalette.bg, srcPalette.text)
                          : "bg-slate-800 text-slate-200",
                      )}
                    >
                      {src?.properties.name || rel.source_id}
                    </span>
                    <ArrowRight className="h-3 w-3 shrink-0 text-slate-500" />
                    <span className="rounded bg-indigo-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-indigo-200">
                      {rel.predicate_id}
                    </span>
                    <ArrowRight className="h-3 w-3 shrink-0 text-slate-500" />
                    <span
                      className={cn(
                        "rounded px-1.5 py-0.5 font-medium",
                        tgtPalette
                          ? cn(tgtPalette.bg, tgtPalette.text)
                          : "bg-slate-800 text-slate-200",
                      )}
                    >
                      {tgt?.properties.name || rel.target_id}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
