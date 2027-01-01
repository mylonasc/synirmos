import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ExternalLink, FileCode2, X } from "lucide-react";
import { api } from "../api";
import type { SourceLocation, Summary } from "../api";
import { nodeHandoff, type OpenSource } from "../handoff";
import { CopyAction } from "./CopyAction";
import { cellText } from "./display";
import { Hint } from "./Tooltip";

const INTERNAL_KEYS = /^(prov_|evidence|source_key|_)/;

type Props = {
  nodeId: string | null;
  source: OpenSource | null;
  snapshot: Summary;
  nodeLink?: string;
  onCloseLocation: () => void;
  onOpenNode: (id: string, name?: string) => void;
  onOpenSource: (location: SourceLocation) => void;
};

export function Inspector({ nodeId, source, snapshot, nodeLink, onCloseLocation, onOpenNode, onOpenSource }: Props) {
  const node = useQuery({
    queryKey: ["node", nodeId],
    enabled: !!nodeId,
    queryFn: ({ signal }) => api.node(nodeId!, signal),
  });

  const fileSource = node.data?.source_preview;
  const properties = node.data?.properties;
  const detail = node.data;
  const name = [properties?.name, properties?.path, properties?.qualname].find((value) => typeof value === "string" && value);

  return (
    <section className="panel inspector" aria-label="Inspector">
      <div className="panel-head">
        <h2>Inspector</h2>
        {node.data && <span className="tag">{node.data.labels.join(" · ")}</span>}
      </div>
      <div className="panel-body scroll-body">
        {source && (
          <SourceReader key={JSON.stringify(source)} {...source} onClose={onCloseLocation} />
        )}
        {nodeId && node.isFetching && <p className="status">Reading node detail…</p>}
        {node.error && <p className="status error">{node.error.message}</p>}
        {detail && (
          <>
            {typeof name === "string" && <h3 className="inspector-name">{name}</h3>}
            {nodeLink && (
              <CopyAction key={`${nodeLink}/${JSON.stringify(source)}`} label="Copy agent handoff"
                prepare={() => nodeHandoff(snapshot, detail, nodeLink, source)} />
            )}
            <table className="kv">
              <tbody>
                {Object.entries(node.data.properties)
                  .filter(([key]) => !INTERNAL_KEYS.test(key))
                  .slice(0, 20)
                  .map(([key, value]) => (
                    <tr key={key}>
                      <td>{key}</td>
                      <td>{cellText(value)}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
            <div className="chips">
              <Hint title={"Stable graph id. Cypher can address it with MATCH (n {id: $id})."} >
                <code className="mono" style={{ fontSize: ".62rem", color: "var(--muted)" }}>{node.data.id}</code>
              </Hint>
            </div>
            {fileSource && !source && (
              <button
                type="button"
                className="citation"
                style={{ marginBottom: ".6rem" }}
                onClick={() => onOpenSource(fileSource)}
              >
                <FileCode2 size={16} />
                <span className="mono">
                  Preview {fileSource.path} from line {fileSource.start_line}
                </span>
              </button>
            )}
            {(["outgoing", "incoming"] as const).map((direction) => (
              <div key={direction}>
                <p className="kicker" style={{ marginTop: ".5rem" }}>
                  {direction === "outgoing" ? "Outgoing links" : "Incoming links"} ({node.data![direction].length === 60 ? "60+" : node.data![direction].length})
                </p>
                <div className="link-list">
                  {node.data![direction].map((link, index) => (
                    <button key={`${link.predicate}:${link.id}:${index}`} type="button" onClick={() => onOpenNode(link.id, link.name ?? undefined)}>
                      <span className="mono tag">{direction === "outgoing" ? "→" : "←"} {link.predicate}</span>
                      <span>{link.name || link.id.slice(0, 20)}</span>
                      <span className="count tag">{link.labels.join(",")}</span>
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </>
        )}
        {!nodeId && !source && (
          <p className="status">
            Select a node, run a search, or execute Cypher. The inspector shows ontology-grounded properties,
            links, and the exact source lines behind the selection.
          </p>
        )}
      </div>
    </section>
  );
}

function SourceReader({ location, preview, onClose }: { location: SourceLocation; preview: boolean; onClose: () => void }) {
  const [start, setStart] = useState(location.start_line);
  const end = Math.min(location.end_line, start + 199);
  const source = useQuery({
    queryKey: ["source", location.path, start, end, preview],
    queryFn: ({ signal }) => api.source(location.path, start, end, preview, signal),
  });
  const data = source.data;
  const lines = data?.text.split(/\r\n|\n|\r/) ?? [];
  if (lines.length > 1 && lines.at(-1) === "") lines.pop();
  return (
    <div className="reader" aria-label="Pinned source reader">
      <div className="reader-heading">
        <div>
          <span className="kicker">Captured source</span>
          <p className="mono">{location.path}</p>
        </div>
        <span style={{ display: "flex", gap: ".4rem" }}>
          {data?.url && (
            <a className="icon-link" href={data.url} target="_blank" rel="noreferrer" aria-label="Open on GitHub">
              <ExternalLink size={15} />
            </a>
          )}
          <button type="button" className="edge-open" aria-label="Close source reader" onClick={onClose}>
            <X size={14} />
          </button>
        </span>
      </div>
      {source.isFetching && <p className="status">Reading stored bytes…</p>}
      {source.error && <p className="status error">{source.error.message}</p>}
      {data && (
        <>
          <p className="reader-range mono">
            Lines {data.start_line}–{data.end_line}
            {data.commit ? ` · commit ${data.commit.slice(0, 8)}` : ""}
          </p>
          <pre aria-label="Source lines">
            <code>
              {lines.map((line, index) => (
                <span className="source-line" key={index}>
                  <span aria-hidden="true" className="line-no">{data.start_line + index}</span>
                  {line}
                  {"\n"}
                </span>
              ))}
            </code>
          </pre>
          {data.truncated && <p className="status">Source display capped at 24,000 characters.</p>}
          {!preview && location.end_line - location.start_line >= 200 && (
            <div className="pager">
              <button type="button" disabled={start === location.start_line}
                onClick={() => setStart(start - 200)}>Previous lines</button>
              <button type="button" disabled={end === location.end_line}
                onClick={() => setStart(end + 1)}>Next lines</button>
              <span>Citation: lines {location.start_line}–{location.end_line}</span>
            </div>
          )}
        </>
      )}
    </div>
  );
}
