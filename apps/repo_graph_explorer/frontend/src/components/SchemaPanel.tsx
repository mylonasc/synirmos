import { useState, type MouseEvent } from "react";
import type { Schema, VocabTerm } from "../api";
import { compatiblePredicates, emptyPlotFilters, hasPlotFilters, selectType, type PlotFilters } from "../plotFilters";
import { Hint } from "./Tooltip";

// The browse API allows 16 query fields; reserve four for traversal and paging controls.
const BROWSE_LABEL_LIMIT = 12;

type Props = {
  schema: Schema;
  filters: PlotFilters;
  onChange: (filters: PlotFilters) => void;
  onBrowse: () => void;
};

export function SchemaPanel({ schema, filters, onChange, onBrowse }: Props) {
  const [additive, setAdditive] = useState(false);
  const canBrowse = filters.labels.length > 0 && filters.labels.length <= BROWSE_LABEL_LIMIT;
  const append = (event: MouseEvent) => additive || event.ctrlKey || event.metaKey;

  return (
    <section className="panel" aria-label="Graph schema">
      <div className="panel-head">
        <h2>Schema</h2>
        <Hint title="Counts are for the whole snapshot. These chips filter only the current plot or page." />
      </div>
      <div className="panel-body scroll-body">
        <p className="status">Filter the current plot. Ctrl/Cmd-click to add or remove types.</p>
        <div className="chips">
          <label className="chip">
            <input type="checkbox" checked={additive} onChange={(event) => setAdditive(event.target.checked)} /> Add to selection
          </label>
          <button type="button" className="chip" disabled={!hasPlotFilters(filters)} onClick={() => onChange(emptyPlotFilters)}>
            Clear plot filters
          </button>
        </div>

        <p className="kicker">Node labels</p>
        <div className="chips" role="group" aria-label="Node labels">
          {schema.labels.map((term) => (
            <FilterChip key={term.name} term={term} active={filters.labels.includes(term.name)}
              onClick={(event) => onChange({ ...filters, labels: selectType(filters.labels, term.name, append(event)) })} />
          ))}
        </div>
        <button type="button" className="chip" disabled={!canBrowse} onClick={onBrowse}>Browse selected labels</button>
        {filters.labels.length > BROWSE_LABEL_LIMIT && <p className="status">Browse up to {BROWSE_LABEL_LIMIT} labels at a time.</p>}

        <p className="kicker schema-relationships">Relationships</p>
        <button type="button" className="chip" disabled={!filters.labels.length}
          onClick={() => onChange({ ...filters, predicates: compatiblePredicates(schema.predicates, filters.labels) })}>
          Filter compatible relations
        </button>
        <p className="status" aria-live="polite">
          {filters.predicates === null ? "Any relationship type" : filters.predicates.length
            ? `${filters.predicates.length} relationship types selected` : "No relationship types selected · edges hidden"}
        </p>
        <div className="chips" role="group" aria-label="Relationships">
          {schema.predicates.map((term) => (
            <FilterChip key={term.name} term={term} active={filters.predicates?.includes(term.name) ?? false} relationship
              onClick={(event) => {
                const next = selectType(filters.predicates ?? [], term.name, append(event));
                onChange({ ...filters, predicates: next.length ? next : null });
              }} />
          ))}
        </div>
      </div>
    </section>
  );
}

function FilterChip({ term, active, relationship, onClick }: {
  term: VocabTerm; active: boolean; relationship?: boolean; onClick: (event: MouseEvent) => void;
}) {
  return (
    <span className={`chip${active ? " active" : ""}`}>
      <button type="button" aria-pressed={active} onClick={onClick}>
        {term.name} <span className="count">{term.count}</span>
      </button>
      <Hint title={
        <>
          {term.definition || "Present in the snapshot."}
          {relationship && (term.compatible
            ? <span className="range">{term.domains.join(", ") || "any"} → {term.ranges.join(", ") || "any"}</span>
            : <span className="range">No declared compatibility constraints; select manually.</span>)}
        </>
      } />
    </span>
  );
}
