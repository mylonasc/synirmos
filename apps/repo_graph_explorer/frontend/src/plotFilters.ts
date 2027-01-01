import type { GraphEdge, GraphNode, VocabTerm } from "./api";

export type PlotFilters = { labels: string[]; predicates: string[] | null };
// null predicates means unrestricted; [] deliberately matches no relationships.
export const emptyPlotFilters: PlotFilters = { labels: [], predicates: null };

export function hasPlotFilters({ labels, predicates }: PlotFilters) {
  return labels.length > 0 || predicates !== null;
}

export function selectType(selected: string[], name: string, additive: boolean): string[] {
  if (!additive) return selected.length === 1 && selected[0] === name ? [] : [name];
  return selected.includes(name) ? selected.filter((value) => value !== name) : [...selected, name];
}

export function compatiblePredicates(terms: VocabTerm[], labels: string[]): string[] {
  const selected = new Set(labels);
  return terms.flatMap(({ name, compatible }) =>
    compatible?.domains.some((label) => selected.has(label)) &&
    compatible.ranges.some((label) => selected.has(label)) ? [name] : [],
  );
}

export function filterPlot(data: { nodes: GraphNode[]; edges: GraphEdge[] }, filters: PlotFilters) {
  const labels = new Set(filters.labels);
  const predicates = filters.predicates === null ? null : new Set(filters.predicates);
  const nodes = labels.size ? data.nodes.filter((node) => node.labels.some((label) => labels.has(label))) : data.nodes;
  const ids = new Set(nodes.map((node) => node.id));
  return {
    nodes,
    edges: data.edges.filter((edge) => (predicates === null || predicates.has(edge.predicate)) &&
      ids.has(edge.source_id) && ids.has(edge.target_id)),
  };
}
