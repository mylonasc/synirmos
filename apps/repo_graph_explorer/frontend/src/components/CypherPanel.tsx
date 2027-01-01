import { useState, type FormEvent } from "react";
import { useMutation } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { api, type CypherHelp, type CypherResponse, type Example } from "../api";
import { cellText, truncate } from "./display";

type ShowResult = (result: CypherResponse, title: string) => void;
type Props = {
  examples: Example[];
  help: CypherHelp;
  onRun: () => ShowResult;
  onInspect: (result: CypherResponse, title: string, node?: string) => void;
};

const projectionColumns = new Set(["node_id", "node_labels", "src_id", "dst_id"]);

function parseParams(text: string): Record<string, unknown> | undefined {
  if (!text.trim()) return undefined;
  try {
    const parsed: unknown = JSON.parse(text);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed as Record<string, unknown>;
  } catch {
    // Report the same actionable message for invalid JSON and non-objects.
  }
  throw new Error("Parameters must be a JSON object, for example {\"needle\": \"Engine\"}.");
}

export function CypherPanel({ examples, help, onRun, onInspect }: Props) {
  const [query, setQuery] = useState(examples[0]?.query ?? "");
  const [params, setParams] = useState(examples[0]?.params ? JSON.stringify(examples[0].params) : "");
  const [exampleTitle, setExampleTitle] = useState(examples[0]?.title ?? "");
  const run = useMutation({
    mutationFn: ({ query, params }: { query: string; params: string; title: string; show: ShowResult }) =>
      api.cypher(query, parseParams(params)),
    onSuccess: (result, { title, show }) => show(result, title),
  });

  function execute(queryText: string, paramsText: string, title: string) {
    if (run.isPending || !queryText.trim()) return;
    run.mutate({ query: queryText, params: paramsText, title: title || queryText.trim(), show: onRun() });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    execute(query, params, exampleTitle);
  }

  const result = run.data;
  const title = run.variables?.title ?? "query";
  const nodes = new Map(result?.graph.nodes.map((node) => [node.id, node]));
  const displayColumns = result?.columns.filter((column) => !projectionColumns.has(column)) ?? [];
  const columns = displayColumns.length ? displayColumns : result?.columns ?? [];

  return (
    <section className="panel" aria-label="Cypher workbench">
      <div className="panel-head"><h2>Cypher</h2><span className="tag">Read only</span></div>
      <div className="panel-body cypher-workbench">
        {examples.length > 0 && (
          <details open className="example-list">
            <summary>Run an example</summary>
            <div className="chips">
              {examples.map((example) => (
                <button type="button" key={example.title} className="chip" disabled={run.isPending}
                  title={example.tooltip} aria-label={`Run ${example.title}`}
                  onClick={() => {
                    const exampleParams = example.params ? JSON.stringify(example.params) : "";
                    setQuery(example.query);
                    setParams(exampleParams);
                    setExampleTitle(example.title);
                    execute(example.query, exampleParams, example.title);
                  }}>
                  {example.title}
                </button>
              ))}
            </div>
          </details>
        )}
        <form className="cypher-form" onSubmit={submit}>
          <label className="kicker" htmlFor="cypher-query">Query</label>
          <textarea id="cypher-query" className="cypher-editor mono" aria-label="Cypher query"
            spellCheck={false} value={query} maxLength={8000}
            onChange={(event) => { setQuery(event.target.value); setExampleTitle(""); }}
            onKeyDown={(event) => {
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                event.preventDefault();
                execute(query, params, exampleTitle);
              }
            }} />
          <div className="cypher-row">
            <label>Parameters (JSON, optional)
              <textarea className="cypher-params" aria-label="Query parameters as JSON" rows={2}
                spellCheck={false} value={params} onChange={(event) => setParams(event.target.value)} />
            </label>
            <button className="primary" type="submit" disabled={run.isPending || !query.trim()}>
              <Play size={15} /> {run.isPending ? "Running…" : "Run read-only query"}
            </button>
          </div>
          {run.isError && <p className="status error" role="alert">{run.error.message} The graph is unchanged.</p>}
        </form>
        {result && (
          <div className="query-result" aria-label="Cypher results">
            <p className="status" role="status">
              {result.record_count} {result.record_count === 1 ? "row" : "rows"} · {result.took_ms} ms
              {result.truncated ? " · capped at 500" : ""}
              {result.record_count === 0 ? " · No matches" : nodes.size ? " · Graph available" : " · Table only"}
            </p>
            <button type="button" className="chip" onClick={() => onInspect(result, title)}>Show result in graph panel</button>
            {columns.length > 0 && (
              <div className="table-wrap" tabIndex={0} aria-label="Query result table">
                <table>
                  <thead><tr>
                    {columns.map((column) => <th key={column} scope="col">{column}</th>)}
                    {nodes.size > 0 && <th scope="col">Inspect nodes</th>}
                  </tr></thead>
                  <tbody>
                    {result.records.map((row, index) => (
                      <tr key={index}>
                        {columns.map((column) => {
                          const text = cellText(row[column]);
                          return <td key={column} title={text.length > 180 ? text : undefined}>{truncate(text, 180)}</td>;
                        })}
                        {nodes.size > 0 && <td>
                          {[...new Set([row.node_id, row.src_id, row.dst_id])].map((id) => {
                            const node = typeof id === "string" ? nodes.get(id) : undefined;
                            return node && (
                              <button type="button" key={node.id} className="chip" onClick={() => onInspect(result, title, node.id)}>
                                Inspect {node.name} <span className="tag">({node.labels.join(" · ") || "Node"})</span>
                              </button>
                            );
                          })}
                        </td>}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
        <details>
          <summary>Cypher syntax and graph projections</summary>
          <p className="status">{help.dialect}</p>
          {help.conventions.map((convention) => (
            <p key={convention.title} className="status"><b>{convention.title}:</b> <code>{convention.detail}</code></p>
          ))}
          <p className="notice">{help.safety}</p>
        </details>
      </div>
    </section>
  );
}
