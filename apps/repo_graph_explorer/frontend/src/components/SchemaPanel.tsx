import { Network } from "lucide-react";
import type { Schema } from "../api";
import { Hint } from "./Tooltip";

type Props = {
  schema: Schema;
  activeLabels: string[];
  onBrowse: (labels: string[]) => void;
};

/** Ontology vocabulary with live counts; every term carries a plain-language tooltip. */
export function SchemaPanel({ schema, activeLabels, onBrowse }: Props) {
  return (
    <section className="panel" aria-label="Graph schema">
      <div className="panel-head">
        <h2>Schema</h2>
        <Hint title="Labels and predicates come from the pinned structural ontology plus the live census of this snapshot." />
      </div>
      <div className="panel-body scroll-body">
        <p className="kicker">Node labels</p>
        <div className="chips">
          {schema.labels.map((term) => (
            <span key={term.name} className={`chip ${activeLabels.includes(term.name) ? "active" : ""}`}>
              <button type="button" aria-pressed={activeLabels.includes(term.name)} onClick={() => onBrowse([term.name])}>
                {term.name} <span className="count">{term.count}</span>
              </button>
              <Hint
                title={
                  <>
                    {term.definition || "Ontology class projected into the graph."}
                    <span className="range">Click the chip to browse these nodes.</span>
                  </>
                }
              />
            </span>
          ))}
        </div>
        <p className="kicker" style={{ marginTop: ".8rem" }}>Relationships</p>
        <div className="chips">
          {schema.predicates.map((term) => (
            <span key={term.name} className="chip">
              {term.name} <span className="count">{term.count}</span>
              <Hint
                title={
                  <>
                    {term.definition || "Ontology property projected as a native relationship type."}
                    {(term.domains.length > 0 || term.ranges.length > 0) && (
                      <span className="range">
                        {term.domains.join(", ") || "any"} → {term.ranges.join(", ") || "any"}
                      </span>
                    )}
                  </>
                }
              />
            </span>
          ))}
        </div>
        <p className="status">
          <Network size={12} /> Hover any chip for its ontology definition. The snapshot is immutable: what you
          see is exactly what the pinned capture contained.
        </p>
      </div>
    </section>
  );
}
