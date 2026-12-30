import { useState, type FormEvent } from "react";
import { useMutation } from "@tanstack/react-query";
import { BookOpen, Play, Table2 } from "lucide-react";
import { api, type CypherHelp, type CypherResponse, type Example } from "../api";
import { cellText, truncate } from "./display";
import { Hint } from "./Tooltip";

type Props = {
  examples: Example[];
  help: CypherHelp;
  initialQuery: string;
  initialParams: string;
  onGraph: (result: CypherResponse, query: string) => void;
};

export function CypherPanel({ examples, help, initialQuery, initialParams, onGraph }: Props) {
  const [query, setQuery] = useState(initialQuery);
  const [params, setParams] = useState(initialParams);
  const run = useMutation({
    mutationFn: () => {
      let parsed: Record<string, unknown> | undefined;
      if (params.trim()) {
        parsed = JSON.parse(params) as Record<string, unknown>;
      }
      return api.cypher(query, parsed);
    },
    onSuccess: (result) => onGraph(result, query),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    run.mutate();
  }

  const groups = [...new Set(examples.map((example) => example.group))];
  const result = run.data;

  return (
    <section className="panel" aria-label="Cypher query">
      <div className="panel-head">
        <h2>Cypher</h2>
        <Hint title={help.dialect} />
      </div>
      <div className="panel-body">
        <form className="cypher-form" onSubmit={submit}>
          <textarea
            className="cypher-editor mono"
            aria-label="Cypher query"
            spellCheck={false}
            value={query}
            maxLength={8000}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") run.mutate();
            }}
          />
          <div className="cypher-row">
            <label>
              Parameters (JSON, optional)
              <textarea
                className="cypher-params"
                aria-label="Query parameters as JSON"
                rows={3}
                spellCheck={false}
                value={params}
                onChange={(event) => setParams(event.target.value)}
              />
            </label>
            <button className="primary" type="submit" disabled={run.isPending}>
              <Play size={15} /> {run.isPending ? "Running…" : "Run read-only query"}
            </button>
            {result && (
              <span className="status">
                {result.record_count} rows · {result.took_ms} ms{result.truncated ? " · truncated at 500" : ""}
              </span>
            )}
          </div>
          {run.isError && (
            <p className="status error" role="alert">
              {run.error instanceof SyntaxError
                ? "Parameters must be a JSON object."
                : run.error.message}
            </p>
          )}
        </form>

        {result && result.columns.length > 0 && (
          <>
            <p className="status">
              <Table2 size={12} /> Results{result.graph.nodes.length > 0 && " · projected into the graph panel"}.
              Use the projection convention (id(n) AS node_id / id(a) AS src_id … id(b) AS dst_id) to draw more.
            </p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>{result.columns.map((column) => <th key={column}>{column}</th>)}</tr>
                </thead>
                <tbody>
                  {result.records.map((row, index) => (
                    <tr key={index}>
                      {result.columns.map((column) => (
                        <td key={column}>{truncate(cellText(row[column]), 160)}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}

        <h3 className="kicker" style={{ marginTop: "1rem" }}>Example queries</h3>
        <p className="status">Hover a title for what the query proves; click to load it into the editor.</p>
        {groups.map((group) => (
          <div key={group}>
            <p className="group-head">{group}</p>
            {examples
              .filter((example) => example.group === group)
              .map((example) => (
                <div className="example-item" key={example.title}>
                  <button
                    type="button"
                    className="run"
                    onClick={() => {
                      setQuery(example.query);
                      run.reset();
                    }}
                  >
                    <BookOpen size={13} /> {example.title}
                    <Hint title={example.tooltip} />
                  </button>
                  <pre className="example-preview">{example.query.split("\n").slice(0, 2).join(" ")}</pre>
                </div>
              ))}
          </div>
        ))}

        <h3 className="kicker" style={{ marginTop: "1rem" }}>Projection conventions</h3>
        {help.conventions.map((convention) => (
          <p key={convention.title} className="status">
            <b style={{ color: "var(--accent)" }}>{convention.title}:</b>{" "}
            <code className="mono">{convention.detail}</code>
          </p>
        ))}
        <p className="notice">{help.safety}</p>
      </div>
    </section>
  );
}
