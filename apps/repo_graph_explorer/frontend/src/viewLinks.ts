import { hasPlotFilters, type PlotFilters } from "./plotFilters";

type Browse = { kind: "query"; search: string; title: string };
type Direct = {
  kind: "neighbors"; id: string; title: string; label: string;
  predicate: string; direction: string; cursor?: string;
};
export type SavedView = (Browse | Direct) & { plot?: PlotFilters };
type OpenLink = { view: SavedView; node: string | null } | { error: string } | null;

const idPattern = /^[a-z0-9:_.-]{1,256}$/i;
const selectorPattern = /^[a-z0-9:_.-]{1,128}$/i;
const cursorPattern = /^[a-z0-9_:.-]{1,512}={0,2}$/i;
const invalid = { error: "This saved Explorer link is invalid. No saved view was opened." };

export function directView(id: string, name?: string): Direct {
  return { kind: "neighbors", id, title: name ? `Direct connections of ${name}` : "Direct connections · saved view", label: "", predicate: "", direction: "both" };
}

export function viewLink(base: string, snapshot: string, view: SavedView, node: string | null): string {
  const url = new URL(base);
  url.search = "";
  const params = new URLSearchParams({ explore: "1", snapshot, view: view.kind });
  if (node) params.set("node", node);
  if (view.plot && hasPlotFilters(view.plot)) {
    for (const label of view.plot.labels) params.append("plot-label", label);
    if (view.plot.predicates !== null) {
      params.set("plot-edges", "selected");
      for (const predicate of view.plot.predicates) params.append("plot-predicate", predicate);
    }
  }
  if (view.kind === "query") {
    params.set("scope", view.search);
  } else {
    for (const key of ["id", "label", "predicate", "direction", "cursor"] as const) {
      if (view[key]) params.set(key, view[key]);
    }
  }
  url.hash = params.toString();
  return url.href;
}

function validBrowse(scope: URLSearchParams): boolean {
  if (scope.size > 16) return false;
  const numericBounds = new Map([["hops", [0, 3]], ["fanout", [1, 60]], ["limit", [1, 120]]]);
  for (const [key, value] of scope) {
    if (key === "seed" || key === "label" || key === "predicate") {
      if (!selectorPattern.test(value)) return false;
    } else {
      if (scope.getAll(key).length !== 1) return false;
      if (key === "cursor") {
        if (!cursorPattern.test(value)) return false;
      } else {
        const bounds = numericBounds.get(key);
        if (!bounds || !/^\d{1,3}$/.test(value) || Number(value) < bounds[0] || Number(value) > bounds[1]) return false;
      }
    }
  }
  return true;
}

export function openViewLink(hash: string, snapshot: string): OpenLink {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  if (!params.has("explore")) return null;
  if (hash.length > 4096 || params.get("explore") !== "1" || !params.get("snapshot")) return invalid;
  if (params.get("snapshot") !== snapshot) {
    return { error: "This link belongs to a different snapshot. Serve that snapshot to open the saved view." };
  }
  const node = params.get("node");
  if (node !== null && !idPattern.test(node)) return invalid;
  const labels = [...new Set(params.getAll("plot-label"))];
  const predicates = [...new Set(params.getAll("plot-predicate"))];
  const edges = params.get("plot-edges");
  if ([...labels, ...predicates].some((value) => !selectorPattern.test(value)) ||
      (edges !== "selected" && (edges !== null || predicates.length > 0))) return invalid;
  const plot = labels.length || edges ? { plot: { labels, predicates: edges ? predicates : null } } : {};
  if (params.get("view") === "query") {
    const scope = new URLSearchParams(params.get("scope") ?? "");
    if (!validBrowse(scope)) return invalid;
    const browseLabels = scope.getAll("label");
    return { view: { kind: "query", search: scope.toString(), title: browseLabels.length ? `Browsing ${browseLabels.join(", ")}` : "Saved traversal", ...plot }, node };
  }
  if (params.get("view") === "neighbors") {
    const id = params.get("id") ?? "";
    const label = params.get("label") ?? "";
    const predicate = params.get("predicate") ?? "";
    const direction = params.get("direction") ?? "both";
    const cursor = params.get("cursor") ?? undefined;
    if (!idPattern.test(id) || (label && !selectorPattern.test(label)) || (predicate && !selectorPattern.test(predicate))
      || !["both", "in", "out"].includes(direction) || (cursor && !idPattern.test(cursor))) return invalid;
    return { view: { ...directView(id), label, predicate, direction, cursor, ...plot }, node };
  }
  return invalid;
}
