import { useQuery } from "@tanstack/react-query";
import { ArrowDownRight, FileCode2 } from "lucide-react";
import { api, type Citation, type SearchParams, type SearchResponse } from "../api";
import { Hint } from "./Tooltip";

type Props = {
  request: SearchParams | null;
  onOpenEntity: (id: string) => void;
  onOpenPassage: (passage: SearchResponse["passages"][number], citations: Citation[]) => void;
};

export function SearchPanel({ request, onOpenEntity, onOpenPassage }: Props) {
  const search = useQuery({
    queryKey: ["search", request],
    enabled: !!request?.q,
    queryFn: ({ signal }) => api.search(request!, signal),
  });
  const citations = new Map((search.data?.citations ?? []).map((c) => [c.evidence_id, c] as const));
  const gaps = search.data?.diagnostics?.gaps ?? [];

  return (
    <section className="panel" aria-label="Search results">
      <div className="panel-head">
        <h2>Matches</h2>
        {search.data && (
          <span className="tag">
            {search.data.mode} · {search.data.status}
          </span>
        )}
      </div>
      <div className="panel-body scroll-body" aria-live="polite">
        {search.isFetching && <p className="status">Searching the snapshot…</p>}
        {search.error && <p className="status error">{search.error.message}</p>}
        {!request?.q && <p className="status">Search a symbol, docstring phrase, path, or code term.</p>}
        {search.data?.status === "empty" && (
          <p className="status">No matches. Try a shorter phrase, or relax the label/kind filters.</p>
        )}
        {gaps.map((gap) => (
          <p key={gap} className="notice">{gap}</p>
        ))}
        {search.data?.entities.map((entity) => (
          <button type="button" key={entity.id} className="result" onClick={() => onOpenEntity(entity.id)}>
            <span className="tag">{entity.labels.join(" · ") || "Node"}</span>
            <span className="result-name">{entity.name || entity.id.slice(0, 24)}</span>
            {entity.score !== null && <span className="score">{entity.score.toFixed(3)}</span>}
            <ArrowDownRight size={14} className="result-icon" />
            {entity.why.length > 0 && <span className="why">{entity.why.join(" · ")}</span>}
          </button>
        ))}
        {search.data?.passages.map((passage) => (
          <button
            type="button"
            key={passage.id}
            className="result"
            onClick={() => onOpenPassage(passage, passage.citation_ids.flatMap((id) => citations.get(id) ?? []))}
          >
            <span className="tag">
              {passage.metadata.kind ?? "passage"}
              {passage.metadata.path ? ` · ${passage.metadata.path}` : ""}
              <Hint title={"Indexed text (Chunk). Click to read the exact source lines it was captured from."} />
            </span>
            <span className="excerpt">{passage.text.trim()}</span>
            {passage.score !== null && <span className="score">{passage.score.toFixed(3)}</span>}
          </button>
        ))}
        {search.data && search.data.entities.length + search.data.passages.length > 0 && (
          <p className="status">
            <FileCode2 size={12} /> {search.data.citations.length} pinned citations available — select a passage
            to read its exact lines.
          </p>
        )}
      </div>
    </section>
  );
}
