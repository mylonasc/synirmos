import { useState, type FormEvent } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowDownRight, BookOpen, CodeXml, ExternalLink, FileCode2, GitCommitHorizontal, Network, Search } from "lucide-react";
import { DefaultSvgGraphCanvas } from "@studio-graph/DefaultSvgGraphCanvas";
import type { GraphCanvasEdge, GraphCanvasNode } from "@studio-graph/types";
import { api, predicates, type Citation, type Context, type Entity, type Kind, type Location, type Predicate, type SearchRequest, type Snapshot } from "./api";
import { QaPanel } from "./QaPanel";

const MODEL_DOCS: SearchRequest = { q: "High-level models", kind: "docs", path: "docs/api/models.rst" };
const NORMALIZATION: SearchRequest = { q: "inverse_sqrt", kind: "code", path: "tf_gnns/models/gcn.py" };
const EMPTY: SearchRequest = { q: "", kind: "", path: "" };
const COLORS: Record<string, string> = { Section: "#fbbf88", FileVersion: "#78d9bb", File: "#78d9bb", Class: "#a6b8ff", Function: "#a6b8ff", Method: "#a6b8ff" };

function canvasData(graph: Context | undefined, seed: string | undefined) {
  const ids = new Set(graph?.entities.map((node) => node.id));
  const degrees = new Map<string, number>();
  const edges: GraphCanvasEdge[] = (graph?.relations ?? [])
    .filter((edge) => ids.has(edge.source_id) && ids.has(edge.target_id))
    .map((edge) => {
      for (const id of [edge.source_id, edge.target_id]) degrees.set(id, (degrees.get(id) ?? 0) + 1);
      return { id: edge.id, sourceId: edge.source_id, targetId: edge.target_id,
        predicate: edge.predicate, evidenceCount: edge.citation_ids.length };
    });
  const nodes: GraphCanvasNode[] = (graph?.entities ?? []).map((node) => {
    const primaryClass = node.labels[0] ?? "Entity";
    return { id: node.id, label: node.name.split("/").pop() || node.name, primaryClass, labels: node.labels,
      colorHex: COLORS[primaryClass] ?? "#9cacbe", degree: degrees.get(node.id) ?? 0,
      isSeed: node.id === seed, approval: node.status, evidenceCount: node.citation_ids.length };
  });
  return { nodes, edges };
}

function defaultSeed(result: Context | undefined, request: SearchRequest) {
  return result?.entities.find((node) => node.name.toLowerCase() === request.q.toLowerCase())
    ?? result?.entities.find((node) => node.id === result.passages[0]?.owner_id)
    ?? result?.entities[0];
}

function Status({ error, loading, label }: { error: Error | null; loading: boolean; label: string }) {
  if (error) return <p className="status error" role="alert">{error.message}</p>;
  return loading ? <p className="status" role="status">{label}</p> : null;
}

function SourceReader({ location }: { location: Location }) {
  const source = useQuery({ queryKey: ["source", location], queryFn: ({ signal }) => api.source(location, signal) });
  const data = source.data;
  const lines = data?.text.split(/\r\n|\n|\r/) ?? [];
  if (lines.length > 1 && lines.at(-1) === "") lines.pop();
  return <section className="reader" aria-label="Pinned source reader">
    <div className="reader-heading">
      <div><span className="kicker">Original source</span><p className="mono">{location.path}</p></div>
      <a className="icon-link" href={location.url} target="_blank" rel="noreferrer" aria-label="Open citation on GitHub"><ExternalLink size={15} /></a>
    </div>
    <Status error={source.error} loading={source.isFetching} label="Reading pinned Git lines…" />
    {data && <>
      <p className="reader-range mono">Lines {data.start_line}–{data.end_line} · {data.commit.slice(0, 8)}</p>
      <pre aria-label="Source lines"><code>{lines.map((line, index) =>
        <span className="source-line" key={index}><span aria-hidden="true" className="line-no">{data.start_line + index}</span>{line}{"\n"}</span>,
      )}</code></pre>
      {(data.truncated || data.end_line < location.end_line) && <p className="status">Preview capped. Open the citation on GitHub for the full range.</p>}
    </>}
  </section>;
}

function Workspace({ snapshot }: { snapshot: Snapshot }) {
  const isTfGnns = snapshot.repository.toLowerCase().endsWith("/tf_gnns");
  const [draft, setDraft] = useState(isTfGnns ? MODEL_DOCS : EMPTY);
  const [request, setRequest] = useState(draft);
  const [focus, setFocus] = useState<Entity>();
  const [predicate, setPredicate] = useState<Predicate | null>(null);
  const [hops, setHops] = useState<1 | 2>(1);
  const [selection, setSelection] = useState<{ kind: "node" | "edge" | "passage"; id: string }>();
  const [location, setLocation] = useState<Location>();
  const [tab, setTab] = useState<"explore" | "qa">("explore");

  const search = useQuery({ queryKey: ["search", snapshot.commit, request], enabled: tab === "explore" && !!request.q,
    queryFn: ({ signal }) => api.search(request, signal) });
  const first = defaultSeed(search.data, request);
  const seed = focus ?? first;
  const filter = predicate ?? (isTfGnns && seed?.name === MODEL_DOCS.q ? "DOCUMENTS" : "");
  const graph = useQuery({ queryKey: ["graph", snapshot.commit, seed?.id, filter, hops], enabled: tab === "explore" && !!seed,
    queryFn: ({ signal }) => api.related(seed!.id, filter, hops, signal) });
  const { nodes, edges } = canvasData(graph.data, seed?.id);
  const findNode = (id: string) => graph.data?.entities.find((item) => item.id === id)
    ?? search.data?.entities.find((item) => item.id === id);
  const selected = selection?.kind === "node" ? findNode(selection.id)
    : selection?.kind === "edge" ? graph.data?.relations.find((item) => item.id === selection.id)
    : search.data?.passages.find((item) => item.id === selection?.id);
  const allCitations = new Map([
    ...(search.data?.citations ?? []).map((citation) => [citation.evidence_id, citation] as const),
    ...(graph.data?.citations ?? []).map((citation) => [citation.evidence_id, citation] as const),
  ]);
  const evidenceIds = selected?.citation_ids ?? [...new Set([
    ...(graph.data?.relations.flatMap((edge) => edge.citation_ids) ?? []), ...allCitations.keys(),
  ])];
  const citations = evidenceIds.flatMap((id) => allCitations.get(id) ?? []);
  const visibleCitations = citations.slice(0, 16);
  const graphPartial = graph.data?.status === "partial";
  const repository = snapshot.repository.replace("https://github.com/", "");

  function apply(next: SearchRequest) {
    const trimmed = { ...next, q: next.q.trim(), path: next.path.trim() };
    setDraft(trimmed); setRequest(trimmed); setFocus(undefined); setPredicate(null); setHops(1);
    setSelection(undefined); setLocation(undefined);
  }

  function pick(kind: NonNullable<typeof selection>["kind"], id: string | null) {
    setSelection(id === null ? undefined : { kind, id });
    setLocation(undefined);
  }

  function explore(node: Entity) {
    setFocus(node); setPredicate(null); setHops(1); pick("node", node.id);
  }

  function showCitation(citation: Citation) {
    if (citation.source) setLocation(citation.source);
  }

  function submit(event: FormEvent) { event.preventDefault(); apply(draft); }

  return <>
    <header className="topline">
      <div className="brand"><span className="brand-icon"><Network size={19} /></span><span>Synirmos <span className="brand-divider">/</span> Repo Intelligence</span></div>
      <div className="snapshot"><span className="snapshot-dot" /><a href={snapshot.repository} target="_blank" rel="noreferrer">{repository}</a>
        <a className="sha mono" href={`${snapshot.repository}/commit/${snapshot.commit}`} title={snapshot.commit} target="_blank" rel="noreferrer"><GitCommitHorizontal size={15} />{snapshot.commit.slice(0, 8)}</a>
      </div>
    </header>
    <main>
      <nav className="view-tabs" aria-label="Workspace views">
        <button type="button" aria-pressed={tab === "explore"} onClick={() => setTab("explore")}>Explore</button>
        <button type="button" aria-pressed={tab === "qa"} onClick={() => setTab("qa")}>Agentic QA</button>
      </nav>
      {tab === "qa" && <QaPanel snapshot={snapshot} samples={isTfGnns} renderGraph={(context) => {
        const { nodes, edges } = canvasData(context, undefined);
        return <div className="canvas"><DefaultSvgGraphCanvas nodes={nodes} edges={edges}
          selectedNodeId={null} selectedEdgeId={null} layout="radial" spread={0.85}
          onSelectNode={() => {}} onSelectEdge={() => {}} /></div>;
      }} />}
      {tab === "explore" && <div>
      <section className="intro">
        <p className="kicker">Pinned repository explorer</p>
        <h1>From docs to source.</h1>
        <p className="subtitle">Search one Git snapshot, follow its graph, and verify against original lines.</p>
        <form className="search-form" onSubmit={submit}>
          <label className="searchbox"><Search size={18} /><input aria-label="Search repository" placeholder="Find a symbol, heading, or code term" maxLength={1000} value={draft.q}
            onChange={(event) => setDraft({ ...draft, q: event.target.value })} required /></label>
          <select aria-label="Content kind" value={draft.kind} onChange={(event) => setDraft({ ...draft, kind: event.target.value as Kind })}>
            <option value="">All sources</option><option value="docs">Docs</option><option value="code">Code</option>
          </select>
          <input className="path-input mono" aria-label="Exact file path" placeholder="Optional file path" value={draft.path} onChange={(event) => setDraft({ ...draft, path: event.target.value })} />
          <button className="primary" type="submit">Search</button>
        </form>
        {isTfGnns && <div className="examples"><span>Try a walkthrough</span>
          <button type="button" onClick={() => apply(MODEL_DOCS)}><BookOpen size={14} /> Model docs → code</button>
          <button type="button" onClick={() => apply(NORMALIZATION)}><CodeXml size={14} /> Find GCN normalization</button>
        </div>}
      </section>

      <div className="panels">
        <section className="panel" aria-label="Search results">
          <div className="panel-head"><span className="kicker">01 / Search</span><h2>Matches</h2></div>
          <div className="panel-body matches" aria-live="polite">
            <Status error={search.error} loading={search.isFetching} label="Searching snapshot…" />
            {!request.q && <p className="status">Search for a symbol, phrase, or code term.</p>}
            {search.data?.status === "empty" && <p className="status">No matches. Try removing the file filter or using a literal code term.</p>}
            {search.data?.status === "partial" && <p className="notice">Results are bounded; search more narrowly for additional context.</p>}
            {search.data?.entities.map((entity) => <button type="button" key={entity.id} className="result" onClick={() => explore(entity)} aria-pressed={seed?.id === entity.id}>
              <span className="tag">{entity.labels[0] || "Entity"}</span><span className="result-name">{entity.name}</span><ArrowDownRight size={14} className="result-icon" />
            </button>)}
            {search.data?.passages.map((passage) => <button type="button" key={passage.id} className="result passage" onClick={() => {
              pick("passage", passage.id);
              const proof = passage.citation_ids.map((id) => allCitations.get(id)).find((item) => item?.source);
              if (proof) showCitation(proof);
            }} aria-pressed={selection?.id === passage.id}>
              <span className="tag">{passage.metadata.kind ?? "Passage"}</span>
              <span className="result-name mono">{passage.metadata.path ?? passage.metadata.heading ?? "Source excerpt"}</span>
              <span className="excerpt">{passage.text.trim()}</span>
            </button>)}
          </div>
        </section>

        <section className="panel graph-panel" aria-label="Relationship graph">
          <div className="panel-head"><span className="kicker">02 / Navigate</span><h2>Graph</h2></div>
          <div className="panel-body">
            <Status error={graph.error} loading={graph.isFetching} label="Loading neighborhood…" />
            {!seed && <p className="status">Pick a match to see its graph neighborhood.</p>}
            {seed && <>
              <div className="graph-tools"><strong title={seed.name}>{seed.name}</strong>
                {focus && first && first.id !== focus.id && <button type="button" onClick={() => { setFocus(undefined); setPredicate(null); setHops(1); pick("node", null); }}>Back to match</button>}
                <select aria-label="Relationship filter" value={filter} onChange={(event) => { setPredicate(event.target.value as Predicate); pick("edge", null); }}>
                  <option value="">All links</option>{predicates.map((item) => <option key={item}>{item}</option>)}
                </select>
                <select aria-label="Graph depth" value={hops} onChange={(event) => { setHops(Number(event.target.value) === 2 ? 2 : 1); pick("node", null); }}><option value={1}>1 hop</option><option value={2}>2 hops</option></select>
              </div>
              {graphPartial && <p className="notice">Neighborhood clipped to the demo’s context budget.</p>}
              {graph.data && nodes.length > 0 && <div className="canvas"><DefaultSvgGraphCanvas {...{ nodes, edges }}
                selectedNodeId={selection?.kind === "node" ? selection.id : seed.id} selectedEdgeId={selection?.kind === "edge" ? selection.id : null}
                layout="radial" spread={0.85} onSelectNode={(id) => pick("node", id)} onSelectEdge={(id) => pick("edge", id)}
                onDoubleClickNode={(id) => { const node = findNode(id); if (node) explore(node); }} /></div>}
              {graph.data && edges.length === 0 && <p className="status">No links for this filter. Try All links or another match.</p>}
              {edges.length > 0 && <ul className="edge-list" aria-label="Graph links">
                {edges.map((edge) => {
                  const from = findNode(edge.sourceId), to = findNode(edge.targetId);
                  const peer = edge.targetId === seed.id ? from : to;
                  const label = graph.data?.relations.find((relation) => relation.id === edge.id)?.properties.module
                    ?? (peer?.name || "Connected node");
                  return <li key={edge.id}><button className="edge" type="button" onClick={() => pick("edge", edge.id)} aria-pressed={selection?.id === edge.id} title={`${from?.name} → ${to?.name}`}>
                    <span className="mono tag">{edge.predicate}</span><span>{label}</span>
                  </button>{peer && <button type="button" className="edge-open" aria-label={`Explore ${peer.name}`} onClick={() => explore(peer)}><ArrowDownRight size={16} /></button>}</li>;
                })}
              </ul>}
            </>}
          </div>
        </section>

        <section className="panel evidence-panel" aria-label="Evidence and source">
          <div className="panel-head"><span className="kicker">03 / Verify</span><h2>Evidence</h2></div>
          <div className="panel-body">
            {location && <SourceReader location={location} />}
            {selected && <p className="notice">Selected {selection?.kind} · {citations.length} available citation{citations.length === 1 ? "" : "s"}</p>}
            {!citations.length && <p className="status">{selected ? "No citation returned for this record." : "Select a result or graph link to see its evidence."}</p>}
            <div className="citations">{visibleCitations.map((citation) => {
              const src = citation.source;
              const active = !!src && location?.path === src.path && location.start_line === src.start_line && location.end_line === src.end_line;
              return src ? <button key={citation.evidence_id} type="button" className="citation" onClick={() => showCitation(citation)} aria-pressed={active}>
                <FileCode2 size={16} /><span className="mono">{src.path}:{src.start_line}{src.end_line !== src.start_line && `–${src.end_line}`}</span>
                {citation.quote && <span className="excerpt">{citation.quote.trim()}</span>}
              </button> : <div key={citation.evidence_id} className="citation no-source"><span className="tag">No line range</span><span className="excerpt">{citation.locator ?? "Native graph evidence"}</span></div>;
            })}</div>
            {citations.length > visibleCitations.length && <p className="status">Showing the first {visibleCitations.length} citations. Select a record to narrow the list.</p>}
          </div>
        </section>
      </div>
      <footer><span>Read-only demo · lexical retrieval · {snapshot.counts.passages ?? 0} passages</span><span>{Object.keys(snapshot.gaps).length} paths with capture gaps</span></footer>
      </div>}
    </main>
  </>;
}

export function App() {
  const snapshot = useQuery({ queryKey: ["snapshot"], queryFn: ({ signal }) => api.snapshot(signal) });
  return snapshot.data ? <Workspace key={snapshot.data.commit} snapshot={snapshot.data} /> :
    <main className="startup"><h1>Repo Intelligence</h1><Status error={snapshot.error} loading={snapshot.isFetching} label="Opening the pinned snapshot…" />
      {snapshot.error && <p>Start the local app server with a snapshot created by <code>repo_demo build</code>.</p>}
    </main>;
}
