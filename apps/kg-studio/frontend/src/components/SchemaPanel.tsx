/** Schema editor for classes, predicate constraints and starter presets. */

import type { ClassSpec, PredicateSpec, Preset } from "../api/types";
import { Badge, Button, Panel } from "./primitives";

const PALETTE = [
  "#7dd3fc",
  "#f9a8d4",
  "#86efac",
  "#fde68a",
  "#c4b5fd",
  "#fdba74",
  "#67e8f9",
  "#fca5a5",
  "#bef264",
  "#d8b4fe",
];

const PREDICATE_PALETTE = ["#a78bfa", "#f472b6", "#38bdf8", "#fb923c", "#4ade80", "#facc15"];

interface SchemaPanelProps {
  presets: Preset[];
  classes: ClassSpec[];
  predicates: PredicateSpec[];
  presetId: string | null;
  onApplyPreset: (id: string) => void;
  onChangeClasses: (classes: ClassSpec[]) => void;
  onChangePredicates: (predicates: PredicateSpec[]) => void;
}

function classLabel(classes: ClassSpec[], id: string): string {
  const found = classes.find((item) => item.id === id);
  return found?.name || id;
}

export function SchemaPanel({
  presets,
  classes,
  predicates,
  presetId,
  onApplyPreset,
  onChangeClasses,
  onChangePredicates,
}: SchemaPanelProps) {
  function updateClass(index: number, patch: Partial<ClassSpec>) {
    const current = classes[index];
    if (!current) return;
    const nextId = patch.id;
    const renamed = nextId !== undefined && nextId !== current.id;
    onChangeClasses(classes.map((item, position) => (position === index ? { ...item, ...patch } : item)));
    if (renamed && nextId) {
      const oldId = current.id;
      onChangePredicates(
        predicates.map((predicate) => ({
          ...predicate,
          subject_classes: predicate.subject_classes.map((id) => (id === oldId ? nextId : id)),
          object_classes: predicate.object_classes.map((id) => (id === oldId ? nextId : id)),
        })),
      );
    }
  }

  function removeClass(index: number) {
    const removed = classes[index];
    if (!removed || classes.length <= 1) return;
    onChangeClasses(classes.filter((_, position) => position !== index));
    onChangePredicates(
      predicates.map((predicate) => ({
        ...predicate,
        subject_classes: predicate.subject_classes.filter((id) => id !== removed.id),
        object_classes: predicate.object_classes.filter((id) => id !== removed.id),
      })),
    );
  }

  function addClass() {
    const used = new Set(classes.map((item) => item.id));
    let counter = classes.length + 1;
    while (used.has(`onto:class-${counter}`)) counter += 1;
    const id = `onto:class-${counter}`;
    onChangeClasses([
      ...classes,
      {
        id,
        name: "New class",
        color: PALETTE[classes.length % PALETTE.length] ?? "#7dd3fc",
        description: "",
      },
    ]);
  }

  function updatePredicate(index: number, patch: Partial<PredicateSpec>) {
    onChangePredicates(
      predicates.map((item, position) => (position === index ? { ...item, ...patch } : item)),
    );
  }

  function removePredicate(index: number) {
    onChangePredicates(predicates.filter((_, position) => position !== index));
  }

  function addPredicate() {
    const used = new Set(predicates.map((item) => item.id));
    let counter = predicates.length + 1;
    while (used.has(`onto:relation-${counter}`)) counter += 1;
    onChangePredicates([
      ...predicates,
      {
        id: `onto:relation-${counter}`,
        name: "related to",
        color: PREDICATE_PALETTE[predicates.length % PREDICATE_PALETTE.length] ?? "#a78bfa",
        description: "",
        subject_classes: [],
        object_classes: [],
      },
    ]);
  }

  return (
    <Panel
      title="Schema"
      subtitle="The admissibility contract for every proposal."
      className="schema-panel"
      actions={<Badge tone="neutral">{classes.length + predicates.length} items</Badge>}
    >
      <label className="field">
        <span className="field-label">
          <span>Starter preset</span>
          <span className="field-aside">replaces edits</span>
        </span>
        <div className="row">
          <select
            className="select"
            value={presetId ?? ""}
            onChange={(event) => onApplyPreset(event.target.value)}
          >
            {!presetId ? <option value="">Custom schema</option> : null}
            {presets.map((preset) => (
              <option key={preset.id} value={preset.id}>
                {preset.name}
              </option>
            ))}
          </select>
        </div>
      </label>
      {presetId ? (
        <p className="muted small">
          {presets.find((item) => item.id === presetId)?.description}
        </p>
      ) : null}

      <details className="schema-section" open>
        <summary>
          <span>Classes</span>
          <span className="muted small">{classes.length}</span>
        </summary>
        <div className="schema-rows">
          {classes.map((item, index) => (
            <div className="class-row" key={`${item.id}-${index}`}>
              <input
                type="color"
                className="color-input"
                value={item.color}
                title={`${classLabel(classes, item.id)} colour`}
                onChange={(event) => updateClass(index, { color: event.target.value })}
              />
              <input
                className="mono small"
                type="text"
                value={item.id}
                aria-label="Class ID"
                title="Class ID"
                onChange={(event) => updateClass(index, { id: event.target.value })}
              />
              <input
                type="text"
                value={item.name}
                aria-label="Class label"
                title="Class label"
                onChange={(event) => updateClass(index, { name: event.target.value })}
              />
              <input
                className="desc-input"
                type="text"
                value={item.description ?? ""}
                aria-label="Class description"
                placeholder="Short description (GLiNER hint)"
                onChange={(event) => updateClass(index, { description: event.target.value })}
              />
              <button
                type="button"
                className="icon-button"
                title="Remove class"
                aria-label={`Remove ${item.name || item.id}`}
                disabled={classes.length <= 1}
                onClick={() => removeClass(index)}
              >
                ×
              </button>
            </div>
          ))}
        </div>
        <Button variant="ghost" size="sm" onClick={addClass}>
          + Add class
        </Button>
      </details>

      <details className="schema-section">
        <summary>
          <span>Predicates</span>
          <span className="muted small">{predicates.length}</span>
        </summary>
        <div className="schema-rows">
          {predicates.map((predicate, index) => (
            <div className="predicate-card" key={`${predicate.id}-${index}`}>
              <div className="predicate-head">
                <input
                  type="color"
                  className="color-input"
                  value={predicate.color}
                  title="Predicate colour"
                  onChange={(event) => updatePredicate(index, { color: event.target.value })}
                />
                <input
                  className="mono small"
                  type="text"
                  value={predicate.id}
                  aria-label="Predicate ID"
                  onChange={(event) => updatePredicate(index, { id: event.target.value })}
                />
                <input
                  type="text"
                  value={predicate.name}
                  aria-label="Predicate label"
                  onChange={(event) => updatePredicate(index, { name: event.target.value })}
                />
                <button
                  type="button"
                  className="icon-button"
                  title="Remove predicate"
                  aria-label={`Remove ${predicate.name || predicate.id}`}
                  onClick={() => removePredicate(index)}
                >
                  ×
                </button>
              </div>
              <div className="predicate-endpoints">
                <label className="mini-field">
                  <span>Subject classes</span>
                  <select
                    multiple
                    size={Math.min(4, Math.max(1, classes.length))}
                    value={predicate.subject_classes}
                    onChange={(event) =>
                      updatePredicate(index, {
                        subject_classes: Array.from(
                          event.target.selectedOptions,
                          (option) => option.value,
                        ),
                      })
                    }
                  >
                    {classes.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name || item.id}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="mini-field">
                  <span>Object classes</span>
                  <select
                    multiple
                    size={Math.min(4, Math.max(1, classes.length))}
                    value={predicate.object_classes}
                    onChange={(event) =>
                      updatePredicate(index, {
                        object_classes: Array.from(
                          event.target.selectedOptions,
                          (option) => option.value,
                        ),
                      })
                    }
                  >
                    {classes.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name || item.id}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <input
                className="desc-input"
                type="text"
                value={predicate.description ?? ""}
                aria-label="Predicate description"
                placeholder="Short description (GLiNER hint)"
                onChange={(event) => updatePredicate(index, { description: event.target.value })}
              />
            </div>
          ))}
        </div>
        <Button variant="ghost" size="sm" onClick={addPredicate}>
          + Add predicate
        </Button>
        <p className="muted tiny">
          Leave endpoint sets empty to allow any class. Constraints are alternatives, not
          conjunctive axioms.
        </p>
      </details>
    </Panel>
  );
}
