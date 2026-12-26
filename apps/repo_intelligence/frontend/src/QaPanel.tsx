import { useState, type FormEvent, type ReactNode } from "react";
import { useMutation } from "@tanstack/react-query";
import { api, type Context, type Snapshot, type ToolCall } from "./api";

const QUESTIONS = [
  "Where is GraphNetMLP defined, and which documentation sections describe how to use it?",
  "How is degree normalization computed in SparseGCNConv? Cite the implementation.",
];

function Json({ value }: { value: unknown }) {
  return <pre className="tool-json"><code>{JSON.stringify(value, null, 2)}</code></pre>;
}

function ToolDetails({ call, renderGraph, graphOpen, toggleGraph }: { call: ToolCall; renderGraph: (context: Context) => ReactNode; graphOpen: boolean; toggleGraph: () => void }) {
  const result = call.result;
  const graph = result.subgraph ?? result as Context;
  const citations = (graph.citations ?? []).filter((citation) => citation.source);
  const rows = result.rows ?? [];
  const columns = Object.keys(rows[0] ?? {}).filter((column) => !column.endsWith("_id"));
  return <article className="tool-card">
    <header><strong className="mono">{call.name}</strong><span className={call.status === "error" ? "error" : "tag"}>{call.status}</span></header>
    <details><summary>Arguments</summary><Json value={call.arguments} /></details>
    {result.error && <p className="status error">{result.error}</p>}
    {result.cypher && <details><summary>Cypher and parameters</summary><pre className="tool-json">{result.cypher}</pre><Json value={result.parameters} /></details>}
    {result.rows && <details open><summary>{rows.length} matching rows</summary>{rows.length > 0 && <div className="tool-table"><table>
      <thead><tr>{columns.map((column) => <th key={column}>{column}</th>)}</tr></thead>
      <tbody>{rows.map((row, i) => <tr key={i}>{columns.map((column) => <td key={column}>{String(row[column] ?? "")}</td>)}</tr>)}</tbody>
    </table></div>}</details>}
    {graph.relations?.length > 0 && <>
      <button type="button" className="graph-toggle tag" aria-expanded={graphOpen} onClick={toggleGraph}>Subgraph · {graph.relations.length} links</button>
      {graphOpen && renderGraph(graph)}
    </>}
    {(citations.length > 0 || result.url) && <ul className="tool-citations">
      {citations.slice(0, 8).map(({ source, evidence_id }) => <li key={evidence_id}><a className="mono" href={source!.url} target="_blank" rel="noreferrer">{source!.path}:{source!.start_line}</a></li>)}
      {result.url && <li><a className="mono" href={result.url} target="_blank" rel="noreferrer">{result.path ?? "Pinned source"}</a></li>}
    </ul>}
    <details><summary>Structured result</summary><Json value={result} /></details>
  </article>;
}

export function QaPanel({ snapshot, samples, renderGraph }: { snapshot: Snapshot; samples: boolean; renderGraph: (context: Context) => ReactNode }) {
  const [question, setQuestion] = useState("");
  const [graphId, setGraphId] = useState<string>();
  const request = useMutation({ mutationFn: api.qa });
  function submit(event: FormEvent) {
    event.preventDefault();
    if (question.trim() && !request.isPending) {
      setGraphId(undefined);
      request.mutate(question.trim());
    }
  }
  return <section className="qa-workspace">
    <div className="intro"><p className="kicker">Grounded in {snapshot.commit.slice(0, 8)}</p>
      <h1>Ask the repository.</h1>
      <p className="subtitle">Inspect the evidence and read-only tool calls behind an answer.</p>
      {!snapshot.qa_enabled && <p className="status" role="status">QA is off. Start the server with a rebuilt snapshot and <code>--chat-model</code>.</p>}
      {snapshot.qa_enabled && <form className="qa-form" onSubmit={submit}>
        <textarea aria-label="Repository question" placeholder="Ask about a symbol, workflow, or documented feature" value={question} maxLength={2000} required onChange={(event) => setQuestion(event.target.value)} />
        <button type="submit" className="primary" disabled={request.isPending}>{request.isPending ? "Working…" : "Ask"}</button>
      </form>}
      {snapshot.qa_enabled && samples && <div className="examples">{QUESTIONS.map((item) => <button type="button" key={item} onClick={() => setQuestion(item)}>{item}</button>)}</div>}
    </div>
    <div className="qa-grid">
      <section className="panel" aria-label="Agent answer"><div className="panel-head"><span className="kicker">Answer</span><h2>Repository QA</h2></div>
        <div className="panel-body">
          {request.isPending && <p className="status" role="status">Retrieving evidence. The tool trace appears with the answer.</p>}
          {request.error && <p className="status error" role="alert">{request.error.message}</p>}
          {request.data && <p className="qa-answer">{request.data.answer}</p>}
          {!request.data && !request.isPending && !request.error && <p className="status">Ask a question to get an evidence-backed answer.</p>}
        </div>
      </section>
      <section className="panel" aria-label="Tool trace"><div className="panel-head"><span className="kicker">Trace</span><h2>Tool calls and results</h2></div>
        <div className="panel-body">{request.data?.tool_calls.map((call) => <ToolDetails key={call.id} call={call} renderGraph={renderGraph}
          graphOpen={graphId === call.id} toggleGraph={() => setGraphId(graphId === call.id ? undefined : call.id)} />)}
          {!request.data?.tool_calls.length && <p className="status">No tool results yet.</p>}
        </div>
      </section>
    </div>
  </section>;
}
