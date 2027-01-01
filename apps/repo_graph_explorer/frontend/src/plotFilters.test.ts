import { expect, test } from "vitest";
import type { VocabTerm } from "./api";
import { compatiblePredicates, filterPlot, selectType } from "./plotFilters";

test("compatible relationships require both an allowed domain and an allowed range", () => {
  const term: VocabTerm = { name: "LINK", definition: "", domains: [], ranges: [], count: 0 };
  const terms = [
    { ...term, compatible: { domains: ["Folder"], ranges: ["File", "Section"] } },
    { ...term, name: "UNKNOWN" },
  ];
  expect(compatiblePredicates(terms, ["Folder"])).toEqual([]);
  expect(compatiblePredicates(terms, ["File", "Section"])).toEqual([]);
  expect(compatiblePredicates(terms, ["Folder", "Section"])).toEqual(["LINK"]);
});

test("plot filtering keeps selected nodes, filters edge types and removes dangling endpoints", () => {
  const graph = {
    nodes: [
      { id: "a", labels: ["Folder"], name: "a" },
      { id: "b", labels: ["Artifact", "File"], name: "b" },
      { id: "c", labels: ["Section"], name: "c" },
    ],
    edges: [
      { id: "ab", source_id: "a", target_id: "b", predicate: "CONTAINS" },
      { id: "bc", source_id: "b", target_id: "c", predicate: "CONTAINS" },
      { id: "ba", source_id: "b", target_id: "a", predicate: "REFERENCES" },
    ],
  };
  const labels = selectType(selectType([], "Folder", false), "File", true);
  const subset = filterPlot(graph, { labels, predicates: ["CONTAINS"] });
  expect(subset.nodes.map((node) => node.id)).toEqual(["a", "b"]);
  expect(subset.edges.map((edge) => edge.id)).toEqual(["ab"]);
  expect(filterPlot(graph, { labels, predicates: null }).edges).toHaveLength(2);
  expect(filterPlot(graph, { labels, predicates: [] }).edges).toEqual([]);
  expect(selectType(labels, "Folder", true)).toEqual(["File"]);
  expect(selectType(labels, "Folder", false)).toEqual(["Folder"]);
});
