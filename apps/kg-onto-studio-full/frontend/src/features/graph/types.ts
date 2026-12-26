import type { ComponentType } from "react";
import type {
  SimpleGraphPayload,
  SubgraphEdge,
  SubgraphEvidence,
  SubgraphNode,
} from "../../api/types";
import { classColor } from "../../lib/utils";

export type GraphLayoutMode = "force" | "radial" | "grid";

export interface GraphCanvasNode {
  id: string;
  label: string;
  primaryClass: string;
  labels: string[];
  colorHex: string;
  degree: number;
  isSeed: boolean;
  approval: string;
  evidenceCount: number;
  isStructural?: boolean;
}

export interface GraphCanvasEdge {
  id: string;
  sourceId: string;
  targetId: string;
  predicate: string;
  evidenceCount: number;
  isStructural?: boolean;
}

/**
 * Renderer-agnostic graph canvas contract.
 *
 * Any custom React/JS graph visualization library (SVG, Canvas 2D, WebGL,
 * React Flow, Cytoscape, D3, Sigma, etc.) can implement this component
 * interface and be swapped into GraphExplorer without touching subgraph
 * scoping, cursor pagination, filtering, or UTF-8 source evidence reading.
 */
export interface GraphCanvasProps {
  nodes: GraphCanvasNode[];
  edges: GraphCanvasEdge[];
  selectedNodeId: string | null;
  selectedEdgeId: string | null;
  highlightedNodeIds?: ReadonlySet<string>;
  layout: GraphLayoutMode;
  spread: number;
  onSelectNode: (nodeId: string | null) => void;
  onSelectEdge: (edgeId: string | null) => void;
  onDoubleClickNode?: (nodeId: string) => void;
}

export type GraphRendererComponent = ComponentType<GraphCanvasProps>;

export interface MergedSubgraph {
  entities: SubgraphNode[];
  supports: SubgraphEdge[];
  evidence: SubgraphEvidence[];
  structureNodes: Array<Record<string, unknown>>;
  structureEdges: Array<[string, string, string]>;
  structureMentions: Array<[string, string]>;
  sources: SimpleGraphPayload["sources"];
}

export function mergeSubgraphPages(pages: SimpleGraphPayload[]): MergedSubgraph {
  const entityMap = new Map<string, SubgraphNode>();
  const edgeMap = new Map<string, SubgraphEdge>();
  const evidenceMap = new Map<string, SubgraphEvidence>();
  const structNodeMap = new Map<string, Record<string, unknown>>();
  const structEdgeSet = new Set<string>();
  const structureEdges: Array<[string, string, string]> = [];
  const mentionSet = new Set<string>();
  const structureMentions: Array<[string, string]> = [];
  const sourceMap = new Map<string, SimpleGraphPayload["sources"][number]>();

  for (const page of pages) {
    for (const ent of page.entities) entityMap.set(ent.entity_id, ent);
    for (const sup of page.supports) edgeMap.set(sup.relationship_id, sup);
    for (const ev of page.evidence) evidenceMap.set(ev.evidence_id, ev);
    for (const sNode of page.structure?.nodes ?? []) {
      const id = String(sNode.id ?? "");
      if (id) structNodeMap.set(id, sNode);
    }
    for (const edge of page.structure?.edges ?? []) {
      const key = `${edge[0]}::${edge[1]}::${edge[2]}`;
      if (!structEdgeSet.has(key)) {
        structEdgeSet.add(key);
        structureEdges.push(edge);
      }
    }
    for (const pair of page.structure?.mentions ?? []) {
      const key = `${pair[0]}::${pair[1]}`;
      if (!mentionSet.has(key)) {
        mentionSet.add(key);
        structureMentions.push(pair);
      }
    }
    for (const src of page.sources ?? []) {
      sourceMap.set(src.id, src);
    }
  }

  return {
    entities: [...entityMap.values()],
    supports: [...edgeMap.values()],
    evidence: [...evidenceMap.values()],
    structureNodes: [...structNodeMap.values()],
    structureEdges,
    structureMentions,
    sources: [...sourceMap.values()],
  };
}

export function primaryClassOf(node: SubgraphNode): string {
  const nonEntity = node.labels.find((l) => l !== "Entity");
  return nonEntity ?? node.labels[0] ?? "Entity";
}

const STRUCTURAL_COLORS: Record<string, string> = {
  Document: "#38bdf8",
  Section: "#818cf8",
  Table: "#14b8a6",
  Figure: "#c084fc",
  Chunk: "#64748b",
  Note: "#94a3b8",
};

export function projectSubgraphToCanvas(
  merged: MergedSubgraph,
  options: {
    hiddenClasses: ReadonlySet<string>;
    showStructure: boolean;
    showChunks?: boolean;
  },
): { nodes: GraphCanvasNode[]; edges: GraphCanvasEdge[] } {
  const nodes: GraphCanvasNode[] = [];
  const visibleNodeIds = new Set<string>();

  for (const ent of merged.entities) {
    const primary = primaryClassOf(ent);
    if (options.hiddenClasses.has(primary)) continue;
    visibleNodeIds.add(ent.entity_id);
    nodes.push({
      id: ent.entity_id,
      label: ent.properties.name || ent.entity_id,
      primaryClass: primary,
      labels: ent.labels,
      colorHex: classColor(primary).hex,
      degree: ent.degree,
      isSeed: ent.is_seed,
      approval: ent.properties.approval || "proposed",
      evidenceCount: ent.evidence_ids.length,
      isStructural: false,
    });
  }

  const edges: GraphCanvasEdge[] = [];
  for (const sup of merged.supports) {
    if (!visibleNodeIds.has(sup.source_id) || !visibleNodeIds.has(sup.target_id)) continue;
    edges.push({
      id: sup.relationship_id,
      sourceId: sup.source_id,
      targetId: sup.target_id,
      predicate: sup.predicate_id || sup.properties.predicate || "RELATED",
      evidenceCount: sup.evidence_ids.length,
      isStructural: false,
    });
  }

  if (options.showStructure) {
    const includeChunks = options.showChunks ?? true;
    for (const sNode of merged.structureNodes) {
      const id = String(sNode.id ?? "");
      if (!id || visibleNodeIds.has(id)) continue;
      const kind = String(sNode.kind ?? sNode.label ?? "Structure");
      if (kind === "Chunk" && !includeChunks) continue;
      if (options.hiddenClasses.has(kind)) continue;
      const label = String(sNode.heading ?? sNode.title ?? sNode.key ?? kind);
      visibleNodeIds.add(id);
      nodes.push({
        id,
        label,
        primaryClass: kind,
        labels: [kind],
        colorHex: STRUCTURAL_COLORS[kind] ?? "#64748b",
        degree: kind === "Document" ? 4 : kind === "Section" ? 2 : 1,
        isSeed: false,
        approval: "structural",
        evidenceCount: 0,
        isStructural: true,
      });
    }

    for (const [src, rel, dst] of merged.structureEdges) {
      if (!visibleNodeIds.has(src) || !visibleNodeIds.has(dst)) continue;
      edges.push({
        id: `struct:${src}:${rel}:${dst}`,
        sourceId: src,
        targetId: dst,
        predicate: rel,
        evidenceCount: 0,
        isStructural: true,
      });
    }

    for (const [chunkId, entityId] of merged.structureMentions) {
      if (!visibleNodeIds.has(chunkId) || !visibleNodeIds.has(entityId)) continue;
      edges.push({
        id: `mentions:${chunkId}:${entityId}`,
        sourceId: chunkId,
        targetId: entityId,
        predicate: "MENTIONS",
        evidenceCount: 0,
        isStructural: true,
      });
    }
  }

  return { nodes, edges };
}
