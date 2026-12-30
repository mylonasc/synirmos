import { useMemo, useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { BookOpen, CodeXml, Network, Search, Terminal } from "lucide-react";
import { api, graphParams, type CypherResponse, type SearchParams } from "./api";
import { CypherPanel } from "./components/CypherPanel";
import { GraphPanel, type GraphData } from "./components/GraphPanel";
import { Inspector } from "./components/Inspector";
import { SchemaPanel } from "./components/SchemaPanel";
import { SearchPanel } from "./components/SearchPanel";
import { Hint } from "./components/Tooltip";
import { truncate } from "./components/display";
import type { Citation, SourceLocation } from "./api";

type View =
  | { kind: "query"; search: string; title: string }
  | { kind: "projection"; data: GraphData };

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

function Workspace() {
  const summary = useQuery({ queryKey: ["summary"], queryFn: ({ signal }) => api.summary(signal) });
  const schema = useQuery({ queryKey: ["schema"], queryFn: ({ signal }) => api.schema(signal) });
  const examples = useQuery({ queryKey: ["examples"], queryFn: ({ signal }) => api.examples(signal) });

  const [tab, setTab] = useState<"search" | "cypher">("search");
  const [draft, setDraft] = useState<SearchParams>({ q: "", mode: "", label: "", path_prefix: "", source_kind: "" });
  const [request, setRequest] = useState<SearchParams | null>(null);
  const [cypherSeed, setCypherSeed] = useState({ query: "", params: "" });
  const [view, setView] = useState<View>({
    kind: "query",
    search: buildSearch({ labels: ["Folder", "File"], hops: 1, limit: 40 }),
    title: "Browsing Folder → File structure (click a node to inspect, double-click to expand)",
  });
  const [selectedNode, setSelectedNode] = useState<string | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [location, setLocation] = useState<SourceLocation | null>(null);

  const graph = useQuery({
    queryKey: ["graph", view.kind === "query" ? view.search : null],
    enabled: view.kind === "query",
    queryFn: ({ signal }) => api.subgraph(view.kind === "query" ? view.search : "", signal),
  });

  const graphData: GraphData | undefined = useMemo(() => {
    if (view.kind === "projection") return view.data;
    if (!graph.data) return undefined;
    const active = new URLSearchParams(view.search).getAll("label");
    return {
      nodes: graph.data.nodes,
      edges: graph.data.edges,
      title: `Browsing ${active.join(", ") || "all nodes"} · double-click to expand`,
      total: graph.data.page.total_matched_nodes,
      nextCursor: graph.data.page.next_cursor ?? undefined,
    };
  }, [graph.data, view]);

  function focusNode(id: string) {
    const name = graphData?.nodes.find((node) => node.id === id)?.name;
    setView({
      kind: "query",
      search: buildSearch({ seeds: [id], hops: 2, fanout: 15, limit: 60 }),
      title: `Neighborhood of ${truncate(name || id, 60)}`,
    });
    setSelectedNode(id);
    setSelectedEdge(null);
  }

  function browseLabels(labels: string[]) {
    setView({
      kind: "query",
      search: buildSearch({ labels, hops: 1, limit: 40 }),
      title: `Browsing ${labels.join(", ")}`,
    });
    setSelectedNode(null);
    setSelectedEdge(null);
  }

  function applyFilters(patch: { hops?: number; predicate?: string }) {
    if (view.kind !== "query") return;
    const current = graphParams(view.search);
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

  function showCypher(result: CypherResponse, query: string) {
    const { nodes, edges } = result.graph;
    if (nodes.length + edges.length === 0) return;
    setView({ kind: "projection", data: { nodes, edges, title: `Cypher: ${truncate(query, 70)}` } });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const trimmed = { ...draft, q: draft.q.trim() };
    if (!trimmed.q) return;
    setRequest(trimmed);
    setSelectedNode(null);
    setSelectedEdge(null);
    setLocation(null);
  }

  function openEntity(id: string) {
    focusNode(id);
    setLocation(null);
  }

  function openPassage(passage: { owner_id: string | null }, citations: Citation[]) {
    const source = citations.find((citation) => citation.source)?.source ?? null;
    setLocation(source);
    if (passage.owner_id) {
      setView({
        kind: "query",
        search: buildSearch({ seeds: [passage.owner_id], hops: 1, fanout: 15, limit: 40 }),
        title: `Owner of the matched passage`,
      });
      setSelectedNode(passage.owner_id);
    }
  }

  const s = summary.data;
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
        <nav className="view-tabs" aria-label="Search mode">
          <button type="button" aria-pressed={tab === "search"} onClick={() => setTab("search")}>
            <Search size={14} /> Full-text search
          </button>
          <button type="button" aria-pressed={tab === "cypher"} onClick={() => setTab("cypher")}>
            <Terminal size={14} /> Cypher query
          </button>
        </nav>

        {tab === "search" && (
          <form className="search-form" onSubmit={submit} role="search">
            <label className="searchbox">
              <Search size={18} />
              <input
                aria-label="Search the repository"
                placeholder="Symbol, docstring phrase, path… e.g. “run the engine”"
                maxLength={1000}
                value={draft.q}
                onChange={(event) => setDraft({ ...draft, q: event.target.value })}
                required
              />
            </label>
            <select aria-label="Search mode" value={draft.mode} onChange={(event) => setDraft({ ...draft, mode: event.target.value })}>
              <option value="">Auto (hybrid)</option>
              <option value="hybrid">Hybrid</option>
              <option value="lexical">Lexical</option>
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

        {tab === "cypher" && examples.data && (
          <div style={{ marginBottom: ".8rem", display: "flex", gap: ".45rem", flexWrap: "wrap" }}>
            {examples.data.examples.slice(0, 4).map((example) => (
              <button
                key={example.title}
                type="button"
                className="chip"
                onClick={() => {
                  setCypherSeed({
                    query: example.query,
                    params: example.query.includes("$needle") ? '{"needle": "Engine"}' : "",
                  });
                  setTab("cypher");
                }}
              >
                <CodeXml size={12} /> {example.title} <Hint title={example.tooltip} />
              </button>
            ))}
          </div>
        )}

        <div className="panels">
          {tab === "search" ? (
            <SearchPanel request={request} onOpenEntity={openEntity} onOpenPassage={openPassage} />
          ) : (
            examples.data && (
              <CypherPanel
                key={cypherSeed.query}
                examples={examples.data.examples}
                help={examples.data.help}
                initialQuery={cypherSeed.query || examples.data.examples[0].query}
                initialParams={cypherSeed.params}
                onGraph={showCypher}
              />
            )
          )}

          <GraphPanel
            data={graphData}
            isLoading={view.kind === "query" && graph.isFetching}
            error={view.kind === "query" ? graph.error : null}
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
            selectedNodeId={selectedNode}
            selectedEdgeId={selectedEdge}
            onSelectNode={(id) => { setSelectedNode(id); setSelectedEdge(null); }}
            onSelectEdge={(id) => setSelectedEdge(id)}
            onExpandNode={focusNode}
            onNextPage={() => {
              if (view.kind !== "query" || !graph.data?.page.next_cursor) return;
              const current = graphParams(view.search);
              setView({ ...view, search: buildSearch({ ...current, cursor: graph.data.page.next_cursor! }) });
            }}
            onResetPage={() => {
              if (view.kind !== "query") return;
              const current = graphParams(view.search);
              setView({ ...view, search: buildSearch(current) });
            }}
          />

          <div style={{ display: "grid", gap: ".75rem" }}>
            <Inspector
              nodeId={selectedNode}
              location={location}
              onCloseLocation={() => setLocation(null)}
              onOpenNode={focusNode}
              onOpenSource={(sourceLocation) => setLocation(sourceLocation)}
            />
            {schema.data && (
              <SchemaPanel
                schema={schema.data}
                activeLabels={view.kind === "query" ? graphParams(view.search).labels : []}
                onBrowse={(labels) => { setTab("search"); browseLabels(labels); }}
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
  return <Workspace key={summary.data.built_at} />;
}
