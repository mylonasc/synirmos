import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { BookOpen, Network, Search, Terminal } from "lucide-react";
import { api, graphParams, type CypherResponse, type SearchParams } from "./api";
import { CypherPanel } from "./components/CypherPanel";
import { GraphPanel, type GraphData } from "./components/GraphPanel";
import { Inspector } from "./components/Inspector";
import { SchemaPanel } from "./components/SchemaPanel";
import { SearchPanel } from "./components/SearchPanel";
import { Hint } from "./components/Tooltip";
import { truncate } from "./components/display";
import type { Citation, SourceLocation, Summary } from "./api";
import { directView, openViewLink, viewLink, type SavedView } from "./viewLinks";
import { emptyPlotFilters, filterPlot, hasPlotFilters, type PlotFilters } from "./plotFilters";

type View = SavedView | { kind: "projection"; title: string; data: GraphData; plot?: PlotFilters };

const overview: View = {
  kind: "query",
  search: new URLSearchParams([["label", "Folder"], ["label", "File"]]).toString(),
  title: "Repository structure · Folder and File",
};

const buildSearch = (init: {
  seeds?: string[];
  labels?: string[];
  predicates?: string[];
  hops?: number;
  fanout?: number;
  limit?: number;
  cursor?: string;
}) => {
  const params = new URLSearchParams();
  for (const seed of init.seeds ?? []) params.append("seed", seed);
  for (const label of init.labels ?? []) params.append("label", label);
  for (const predicate of init.predicates ?? []) params.append("predicate", predicate);
  if (init.hops) params.set("hops", String(init.hops));
  if (init.fanout) params.set("fanout", String(init.fanout));
  if (init.limit) params.set("limit", String(init.limit));
  if (init.cursor) params.set("cursor", init.cursor);
  return params.toString();
};

function Workspace({ summary: s }: { summary: Summary }) {
  const schema = useQuery({ queryKey: ["schema"], queryFn: ({ signal }) => api.schema(signal) });
  const examples = useQuery({ queryKey: ["examples"], queryFn: ({ signal }) => api.examples(signal) });

  const [tab, setTab] = useState<"search" | "cypher">("search");
  const [draft, setDraft] = useState<SearchParams>({ q: "", mode: "", label: "", path_prefix: "", source_kind: "" });
  const [request, setRequest] = useState<SearchParams | null>(null);
  const [initial] = useState(() => openViewLink(window.location.hash, s.snapshot_id));
  const [view, setView] = useState<View>(initial && "view" in initial ? initial.view : overview);
  const [linkError, setLinkError] = useState(initial && "error" in initial ? initial.error : "");
  const [history, setHistory] = useState<{ view: View; node: string | null }[]>([]);
  const navigationVersion = useRef(0);
  const [selectedNode, setSelectedNode] = useState<string | null>(initial && "node" in initial ? initial.node : null);
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [source, setSource] = useState<{ location: SourceLocation; preview: boolean } | null>(null);

  useEffect(() => {
    function openLink() {
      const linked = openViewLink(window.location.hash, s.snapshot_id);
      setLinkError(linked && "error" in linked ? linked.error : "");
      if (!linked || !("view" in linked)) return;
      navigationVersion.current++;
      setHistory([]);
      setView(linked.view);
      setSelectedNode(linked.node);
      setSelectedEdge(null);
      setSource(null);
      setTab("search");
    }
    window.addEventListener("hashchange", openLink);
    return () => window.removeEventListener("hashchange", openLink);
  }, [s.snapshot_id]);

  const neighborSearch = view.kind === "neighbors" ? new URLSearchParams({
    id: view.id, label: view.label, predicate: view.predicate, direction: view.direction,
    ...(view.cursor ? { cursor: view.cursor } : {}),
  }).toString() : "";

  const graph = useQuery({
    queryKey: ["graph", view.kind, view.kind === "query" ? view.search : neighborSearch],
    enabled: view.kind !== "projection",
    queryFn: ({ signal }) => view.kind === "neighbors" ? api.neighborhood(neighborSearch, signal)
      : api.subgraph(view.kind === "query" ? view.search : "", signal),
  });

  const baseGraph: GraphData | undefined = useMemo(() => {
    if (view.kind === "projection") return view.data;
    if (!graph.data) return undefined;
    return {
      nodes: graph.data.nodes,
      edges: graph.data.edges,
      total: graph.data.page.total_matched_nodes,
      limits: graph.data.page.truncation_reasons,
      nextCursor: graph.data.page.next_cursor ?? undefined,
      firstPage: view.kind === "query" ? !graphParams(view.search).cursor : !view.cursor,
      emptyMessage: view.kind === "neighbors" ? "No direct connections match these filters." : "No nodes match this view.",
    };
  }, [graph.data, view]);
  const plot = view.plot ?? emptyPlotFilters;
  const filtered = hasPlotFilters(plot);
  const graphData = useMemo(() => {
    if (!baseGraph || !filtered) return baseGraph;
    const subset = filterPlot(baseGraph, plot);
    return {
      ...baseGraph, ...subset,
      emptyMessage: baseGraph.nodes.length
        ? "No nodes on this plot match the selected labels." : baseGraph.emptyMessage,
    };
  }, [baseGraph, filtered, plot]);

  function selectNode(id: string | null) {
    navigationVersion.current++;
    setSelectedNode(id);
    setSelectedEdge(null);
    setSource(null);
  }

  function navigate(next: View, node: string | null = null) {
    setHistory((previous) => [...previous.slice(-29), { view, node: selectedNode }]);
    setView(next);
    selectNode(node);
  }

  function goBack() {
    const previous = history.at(-1);
    if (!previous) return;
    setHistory(history.slice(0, -1));
    setView(previous.view);
    selectNode(previous.node);
  }

  function focusNode(id: string, name?: string) {
    const label = name || graphData?.nodes.find((node) => node.id === id)?.name;
    navigate({
      kind: "query",
      search: buildSearch({ seeds: [id], hops: 2, fanout: 15, limit: 60 }),
      title: `Traversal from ${truncate(label || id, 60)}`,
    }, id);
  }

  function showConnections(id: string, name?: string) {
    navigate(directView(id, name || id), id);
  }

  function browseLabels() {
    const { labels } = plot;
    navigate({
      kind: "query",
      search: buildSearch({ labels, hops: 1, limit: 40 }),
      title: `Browsing ${labels.join(", ")}`,
      plot,
    });
  }

  function applyFilters(patch: { hops?: number; predicate?: string }) {
    if (view.kind !== "query") return;
    const current = graphParams(view.search);
    navigationVersion.current++;
    setView({
      ...view,
      search: buildSearch({
        seeds: current.seeds,
        labels: current.labels,
        predicates: patch.predicate !== undefined ? (patch.predicate ? [patch.predicate] : []) : current.predicates,
        hops: patch.hops ?? current.hops,
        fanout: current.fanout,
        limit: current.limit,
      }),
    });
  }

  function showCypher(result: CypherResponse, title: string, node: string | null = null) {
    const { nodes, edges } = result.graph;
    const emptyMessage = result.record_count === 0 ? "The Cypher query matched no rows."
      : "Table-only result. Return node IDs or edge endpoint IDs to draw a graph.";
    if (node && view.kind === "projection" && view.data.nodes === nodes) {
      selectNode(node);
    } else {
      navigate({ kind: "projection", title: `Cypher · ${truncate(title, 70)}`, data: { nodes, edges, emptyMessage } }, node);
    }
  }

  function beginCypher() {
    // Keep a late query response from replacing a view the user has navigated to.
    const version = navigationVersion.current;
    return (result: CypherResponse, title: string) => {
      if (navigationVersion.current === version) showCypher(result, title);
    };
  }

  function pageTo(cursor?: string) {
    if (view.kind === "neighbors") {
      setView({ ...view, cursor });
      selectNode(view.id);
    } else if (view.kind === "query") {
      const current = graphParams(view.search);
      setView({ ...view, search: buildSearch({ ...current, cursor }) });
      selectNode(null);
    }
  }

  function switchTab(next: typeof tab) {
    navigationVersion.current++;
    setTab(next);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const trimmed = { ...draft, q: draft.q.trim() };
    if (!trimmed.q) return;
    setRequest(trimmed);
    selectNode(null);
  }

  function openPassage(passage: { owner_id: string | null }, citations: Citation[]) {
    const source = citations.find((citation) => citation.source)?.source ?? null;
    if (passage.owner_id) {
      navigate({
        kind: "query",
        search: buildSearch({ seeds: [passage.owner_id], hops: 1, fanout: 15, limit: 40 }),
        title: `Owner of the matched passage`,
      }, passage.owner_id);
    } else {
      selectNode(null);
    }
    if (source) setSource({ location: source, preview: false });
  }

  function shareView(saved: SavedView, node: string | null) {
    return viewLink(window.location.href, s.snapshot_id, saved, node);
  }

  const saved = view.kind === "projection" ? selectedNode ? directView(selectedNode) : null : view;
  const savedLink = saved ? shareView(saved, selectedNode) : undefined;
  const repo = s?.github_url ? s.github_url.replace("https://github.com/", "") : s?.repository ?? "";

  return (
    <>
      <header className="topline">
        <div className="brand">
          <span className="brand-icon"><Network size={19} /></span>
          <span>Synirmos <span className="brand-divider">/</span> Repo Graph Explorer</span>
        </div>
        <div className="snapshot">
          <span className="snapshot-dot" />
          {s?.github_url ? (
            <a href={s.github_url} target="_blank" rel="noreferrer">{repo}</a>
          ) : (
            <span>{repo}</span>
          )}
          {s?.commit && (
            <a
              className="sha mono"
              href={`${s.github_url ?? ""}/commit/${s.commit}`}
              title={`${s.ref ?? "HEAD"} · ${s.commit}`}
              target={s.github_url ? "_blank" : undefined}
              rel="noreferrer"
            >
              {s.commit.slice(0, 8)}
            </a>
          )}
          {s && (
            <span className="census">
              <span><b>{s.graph.nodes}</b> nodes</span>
              <span><b>{s.graph.edges}</b> edges</span>
              <span><b>{s.counts.listed ?? 0}</b> files</span>
              {s.commits_ingested > 0 && <span><b>{s.commits_ingested}</b> commits</span>}
              <Hint title={`Snapshot built ${s.built_at}. Hybrid index: ${s.index_ready ? "ready" : "unavailable (Cypher fallback text search)"}. Embeddings: ${s.embeddings ?? "none"}.`} />
            </span>
          )}
        </div>
      </header>
      <main>
        {linkError && <p className="notice" role="alert">{linkError}</p>}
        <nav className="view-tabs" aria-label="Search mode">
          <button type="button" aria-pressed={tab === "search"} onClick={() => switchTab("search")}>
            <Search size={14} /> Full-text search
          </button>
          <button type="button" aria-pressed={tab === "cypher"} onClick={() => switchTab("cypher")}>
            <Terminal size={14} /> Cypher query
          </button>
        </nav>

        {tab === "search" && (
          <form className="search-form" onSubmit={submit} role="search">
            <label className="searchbox">
              <Search size={18} />
              <input
                type="search"
                aria-label="Search the repository"
                placeholder="Symbol, docstring phrase, path… e.g. “run the engine”"
                maxLength={1000}
                value={draft.q}
                onChange={(event) => setDraft({ ...draft, q: event.target.value })}
                required
              />
            </label>
            <select aria-label="Search mode" value={draft.mode} onChange={(event) => setDraft({ ...draft, mode: event.target.value })}>
              <option value="">{s?.index_ready ? "Auto (hybrid)" : "Literal (no index)"}</option>
              {s?.index_ready && <option value="hybrid">Hybrid</option>}
              {s?.index_ready && <option value="lexical">Lexical</option>}
              <option value="graph">Graph only</option>
            </select>
            <select aria-label="Entity label" value={draft.label} onChange={(event) => setDraft({ ...draft, label: event.target.value })}>
              <option value="">Any label</option>
              {(schema.data?.labels ?? []).map((term) => (
                <option key={term.name} value={term.name}>{term.name}</option>
              ))}
            </select>
            <input
              className="path-input mono"
              aria-label="Path prefix filter"
              placeholder="Path prefix, e.g. src/pkg"
              value={draft.path_prefix}
              onChange={(event) => setDraft({ ...draft, path_prefix: event.target.value })}
            />
            <button className="primary" type="submit">Search</button>
          </form>
        )}

        <div className={`panels ${tab === "cypher" ? "query-workspace" : ""}`}>
          <div className="workbench">
            {tab === "search" && <SearchPanel request={request} onOpenEntity={focusNode} onOpenPassage={openPassage} />}
            <div hidden={tab !== "cypher"}>
              {examples.error && <p role="alert" className="status error">{examples.error.message}</p>}
              {examples.isPending && <p role="status" className="status">Loading Cypher examples…</p>}
              {examples.data && (
                <CypherPanel
                  examples={examples.data.examples}
                  help={examples.data.help}
                  onRun={beginCypher}
                  onInspect={showCypher}
                />
              )}
            </div>
          </div>

          <GraphPanel
            data={graphData}
            title={view.title}
            isLoading={view.kind !== "projection" && graph.isFetching}
            error={view.kind !== "projection" ? graph.error : null}
            schema={schema.data ?? { labels: [], predicates: [] }}
            filters={
              view.kind === "query"
                ? {
                    hops: graphParams(view.search).hops,
                    predicate: graphParams(view.search).predicates[0] ?? "",
                    onHops: (hops) => applyFilters({ hops }),
                    onPredicate: (predicate) => applyFilters({ predicate }),
                  }
                : undefined
            }
            neighbors={view.kind === "neighbors" ? {
              label: view.label,
              predicate: view.predicate,
              direction: view.direction,
              onChange: (patch) => {
                setView({ ...view, ...patch, cursor: undefined });
                selectNode(view.id);
              },
            } : undefined}
            selectedNodeId={selectedNode}
            selectedEdgeId={selectedEdge}
            onSelectNode={selectNode}
            onSelectEdge={(id) => { selectNode(null); setSelectedEdge(id); }}
            onExpandNode={focusNode}
            onConnections={showConnections}
            onNextPage={() => pageTo(graphData?.nextCursor)}
            onResetPage={() => pageTo()}
            onBack={history.length ? goBack : undefined}
            onOverview={view === overview ? undefined : () => navigate(overview)}
            shareLink={savedLink}
            shareLabel={view.kind === "projection" ? "Copy selected node link" : "Copy view link"}
            plotFiltered={filtered}
            hiddenSelection={filtered && !!selectedNode && !!baseGraph?.nodes.some((node) => node.id === selectedNode)
              && !graphData?.nodes.some((node) => node.id === selectedNode)}
          />

          <div className="side-panels">
            <Inspector
              nodeId={selectedNode}
              source={source}
              snapshot={s}
              nodeLink={selectedNode ? shareView(directView(selectedNode), selectedNode) : undefined}
              onCloseLocation={() => setSource(null)}
              onOpenNode={showConnections}
              onOpenSource={(location) => setSource({ location, preview: true })}
            />
            {schema.data && (
              <SchemaPanel
                schema={schema.data}
                filters={plot}
                onChange={(plot) => setView((current) => ({ ...current, plot }))}
                onBrowse={browseLabels}
              />
            )}
          </div>
        </div>
        <footer>
          <span>
            <BookOpen size={12} /> Read-only snapshot · Cypher write clauses are blocked at two layers
          </span>
          <span>
            {s && Object.keys(s.gaps ?? {}).length} capture gaps recorded · {s?.embeddings ?? "no"} embeddings
          </span>
        </footer>
      </main>
    </>
  );
}

export function App() {
  const summary = useQuery({ queryKey: ["summary"], queryFn: ({ signal }) => api.summary(signal) });
  if (summary.error) {
    return (
      <main className="startup">
        <h1>Repo Graph Explorer</h1>
        <p className="status error">{summary.error.message}</p>
        <p>Build a snapshot first: <code className="mono">uv run python -m apps.repo_graph_explorer &lt;repo-url-or-path&gt; --workspace &lt;dir&gt;</code></p>
      </main>
    );
  }
  if (!summary.data) {
    return (
      <main className="startup">
        <h1>Repo Graph Explorer</h1>
        <p className="status" role="status">Opening the pinned snapshot…</p>
      </main>
    );
  }
  return <SnapshotWorkspace key={summary.data.snapshot_id} summary={summary.data} />;
}

function SnapshotWorkspace({ summary }: { summary: Summary }) {
  // A different snapshot must not reuse responses cached under the same node ID or path.
  const [client] = useState(() => new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity, retry: false, refetchOnWindowFocus: false } },
  }));
  return <QueryClientProvider client={client}><Workspace summary={summary} /></QueryClientProvider>;
}
