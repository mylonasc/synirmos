/** Selection inspector: entity, edge, relation and chunk evidence plus annotations. */

import { useEffect, useMemo, useState } from "react";

import type {
  Annotation,
  Mention,
  MentionAnnotation,
  PredicateSpec,
  Relation,
  RelationAnnotation,
  RunResult,
  Selection,
  StudioDocument,
} from "../api/types";
import { truncate } from "../lib/text";
import type { TextMark } from "../lib/text";
import { DocumentMinimap } from "./DocumentMinimap";
import { Badge, Button, EmptyState, Panel } from "./primitives";

interface InspectorProps {
  document: StudioDocument | null;
  result: RunResult | null;
  selection: Selection;
  predicates: PredicateSpec[];
  classColors: Map<string, string>;
  marks: TextMark[];
  evidenceRanges: Array<{ start: number; end: number }>;
  onSelect: (selection: Selection) => void;
  onFocus: (start: number, end: number) => void;
  onAddRelation: (
    subjectId: string,
    objectId: string,
    predicateId: string,
    quote: string,
  ) => Promise<void>;
  onRemoveAnnotation: (annotationId: string) => void;
}

function formatPercent(value: number): string {
  return `${Math.round(Math.min(1, Math.max(0, value)) * 100)}%`;
}

function OccurrenceButton({
  index,
  mention,
  color,
  onFocus,
}: {
  index: number;
  mention: Mention;
  color: string;
  onFocus: (start: number, end: number) => void;
}) {
  return (
    <button
      type="button"
      className="occurrence"
      onClick={() => onFocus(mention.char_start, mention.char_end)}
      title={`Jump to characters ${mention.char_start}–${mention.char_end}`}
    >
      <span className="occurrence-index" style={{ background: color }}>
        {index + 1}
      </span>
      <span className="occurrence-quote">“{truncate(mention.quote || mention.name, 120)}”</span>
      <span className="occurrence-meta mono">
        {mention.char_start}–{mention.char_end}
        {mention.source.includes("manual") ? " · manual" : ""}
      </span>
    </button>
  );
}

function RelationBody({
  relation,
  onSelect,
  onFocus,
}: {
  relation: Relation;
  onSelect: (selection: Selection) => void;
  onFocus: (start: number, end: number) => void;
}) {
  return (
    <div className="inspector-stack">
      <div className="entity-title">
        <div>
          <h3>{relation.predicate_name || relation.predicate_id}</h3>
          <p className="muted small">{relation.predicate_id}</p>
        </div>
        <Badge tone={relation.source.includes("manual") ? "accent" : "neutral"}>
          {relation.source}
        </Badge>
      </div>
      <div className="endpoint-flow">
        <button
          type="button"
          className="endpoint"
          onClick={() =>
            onSelect({
              kind: "entity",
              id: relation.resolved_subject_id,
            })
          }
        >
          <small>subject</small>
          <strong>{relation.subject_name}</strong>
          <span className="mono tiny">{relation.subject_class_id}</span>
        </button>
        <span className="endpoint-arrow" aria-hidden="true">
          →
        </span>
        <button
          type="button"
          className="endpoint"
          onClick={() =>
            onSelect({
              kind: "entity",
              id: relation.resolved_object_id,
            })
          }
        >
          <small>object</small>
          <strong>{relation.object_name}</strong>
          <span className="mono tiny">{relation.object_class_id}</span>
        </button>
      </div>
      <div className="stat-grid">
        <div className="stat">
          <span>confidence</span>
          <strong>{formatPercent(relation.confidence)}</strong>
        </div>
        <div className="stat">
          <span>evidence spans</span>
          <strong>{relation.evidence_count}</strong>
        </div>
        <div className="stat">
          <span>relation id</span>
          <strong className="mono tiny">{relation.id}</strong>
        </div>
      </div>
      <h4 className="subhead">Evidence</h4>
      {relation.evidence.length === 0 ? (
        <p className="muted small">
          No textual evidence was recorded. This is expected for a manual relation without a
          quote.
        </p>
      ) : (
        <ul className="evidence-list">
          {relation.evidence.map((span, index) => (
            <li key={`${span.char_start}-${span.char_end}-${index}`}>
              <button
                type="button"
                className="evidence-span"
                onClick={() => onFocus(span.char_start, span.char_end)}
              >
                <span className="mono tiny">
                  {span.char_start}–{span.char_end}
                </span>
                <span>“{truncate(span.quote, 260)}”</span>
                <span className="tiny muted">
                  chunk{span.chunk_ids.length === 1 ? "" : "s"} {span.chunk_ids.join(", ")}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {relation.annotation_ids.length > 0 ? (
        <p className="muted tiny">Manual annotations: {relation.annotation_ids.join(", ")}</p>
      ) : null}
    </div>
  );
}

function AnnotationsPanel({
  document,
  result,
  predicates,
  onFocus,
  onAddRelation,
  onRemoveAnnotation,
}: {
  document: StudioDocument;
  result: RunResult | null;
  predicates: PredicateSpec[];
  onFocus: (start: number, end: number) => void;
  onAddRelation: (
    subjectId: string,
    objectId: string,
    predicateId: string,
    quote: string,
  ) => Promise<void>;
  onRemoveAnnotation: (annotationId: string) => void;
}) {
  const [subjectId, setSubjectId] = useState("");
  const [objectId, setObjectId] = useState("");
  const [predicateId, setPredicateId] = useState(predicates[0]?.id ?? "");
  const [quote, setQuote] = useState("");
  const [busy, setBusy] = useState(false);

  const entities = result?.entities ?? [];
  const effectivePredicate = predicates.some((item) => item.id === predicateId)
    ? predicateId
    : (predicates[0]?.id ?? "");
  const effectiveSubject = entities.some((item) => item.id === subjectId)
    ? subjectId
    : (entities[0]?.id ?? "");
  const effectiveObject = entities.some((item) => item.id === objectId)
    ? objectId
    : (entities[1]?.id ?? entities[0]?.id ?? "");

  useEffect(() => {
    setPredicateId((current) =>
      predicates.some((item) => item.id === current) ? current : (predicates[0]?.id ?? ""),
    );
  }, [predicates]);

  const annotationName = useMemo(() => {
    const byMention = new Map<string, string>();
    for (const entity of entities) byMention.set(entity.id, entity.name);
    return byMention;
  }, [entities]);

  async function submit() {
    if (!effectiveSubject || !effectiveObject || !effectivePredicate) return;
    if (effectiveSubject === effectiveObject) return;
    setBusy(true);
    try {
      await onAddRelation(effectiveSubject, effectiveObject, effectivePredicate, quote);
      setQuote("");
    } catch {
      // The shared error banner reports the server message.
    } finally {
      setBusy(false);
    }
  }

  function annotationLabel(annotation: Annotation): {
    title: string;
    detail: string;
    target?: { start: number; end: number };
  } {
    if (annotation.action === "add_mention") {
      const value = annotation as MentionAnnotation;
      return {
        title: `Mention · ${value.name}`,
        detail: `${value.class_id} · chars ${value.char_start}–${value.char_end}`,
        target: { start: value.char_start, end: value.char_end },
      };
    }
    const value = annotation as RelationAnnotation;
    const subject = annotationName.get(value.subject_id) ?? value.subject_id;
    const object = annotationName.get(value.object_id) ?? value.object_id;
    return {
      title: `Relation · ${subject} → ${object}`,
      detail: `${value.predicate_id}${value.quote ? ` · “${truncate(value.quote, 80)}”` : ""}`,
    };
  }

  return (
    <Panel
      title="Annotations"
      subtitle="Review notes become part of the next run."
      className="annotations-panel"
      actions={<Badge tone="neutral">{document.annotations.length}</Badge>}
    >
      {document.annotations.length === 0 ? (
        <EmptyState title="No annotations">
          Select text in the document to add a mention, or build a relation below.
        </EmptyState>
      ) : (
        <ul className="annotation-list">
          {document.annotations.map((annotation) => {
            const label = annotationLabel(annotation);
            return (
              <li key={annotation.id}>
                <div className="annotation-copy">
                  <strong>{label.title}</strong>
                  <span className="muted tiny">{label.detail}</span>
                  {label.target ? (
                    <button
                      type="button"
                      className="link-button"
                      onClick={() => onFocus(label.target!.start, label.target!.end)}
                    >
                      Jump to span
                    </button>
                  ) : null}
                </div>
                <button
                  type="button"
                  className="icon-button"
                  title="Delete annotation"
                  aria-label={`Delete ${label.title}`}
                  onClick={() => onRemoveAnnotation(annotation.id)}
                >
                  ×
                </button>
              </li>
            );
          })}
        </ul>
      )}

      <details className="relation-composer" open={document.annotations.length === 0}>
        <summary>Add a manual relation</summary>
        {result && entities.length >= 2 ? (
          <div className="stack">
            <label className="field">
              <span className="field-label">Subject</span>
              <select
                className="select"
                value={effectiveSubject}
                onChange={(event) => setSubjectId(event.target.value)}
              >
                {entities.map((entity) => (
                  <option key={entity.id} value={entity.id}>
                    {entity.name} · {entity.class_name}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span className="field-label">Predicate</span>
              <select
                className="select"
                value={effectivePredicate}
                onChange={(event) => setPredicateId(event.target.value)}
              >
                {predicates.map((predicate) => (
                  <option key={predicate.id} value={predicate.id}>
                    {predicate.name || predicate.id}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span className="field-label">Object</span>
              <select
                className="select"
                value={effectiveObject}
                onChange={(event) => setObjectId(event.target.value)}
              >
                {entities.map((entity) => (
                  <option key={entity.id} value={entity.id}>
                    {entity.name} · {entity.class_name}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span className="field-label">
                <span>Evidence quote</span>
                <span className="field-aside">optional</span>
              </span>
              <input
                type="text"
                value={quote}
                placeholder="Exact text that supports the relation"
                onChange={(event) => setQuote(event.target.value)}
              />
              <span className="field-help">
                Stored verbatim; re-run the analysis to ground the relation in this span.
              </span>
            </label>
            <Button
              variant="primary"
              busy={busy}
              disabled={
                !effectiveSubject ||
                !effectiveObject ||
                effectiveSubject === effectiveObject ||
                !effectivePredicate
              }
              onClick={() => void submit()}
            >
              Add relation
            </Button>
          </div>
        ) : (
          <p className="muted small">
            {result
              ? "At least two resolved entities are needed to add a relation."
              : "Run an extraction first, then link two resolved entities."}
          </p>
        )}
      </details>
    </Panel>
  );
}

export function Inspector({
  document,
  result,
  selection,
  predicates,
  classColors,
  marks,
  evidenceRanges,
  onSelect,
  onFocus,
  onAddRelation,
  onRemoveAnnotation,
}: InspectorProps) {
  const entity =
    selection?.kind === "entity"
      ? result?.entities.find((item) => item.id === selection.id)
      : undefined;
  const edge =
    selection?.kind === "edge"
      ? result?.graph.edges.find((item) => item.id === selection.id)
      : undefined;
  const relation =
    selection?.kind === "relation"
      ? result?.relations.find((item) => item.id === selection.id)
      : undefined;
  const chunk =
    selection?.kind === "chunk"
      ? document?.chunks.find((item) => item.id === selection.id)
      : undefined;

  const selectionLabel = entity
    ? entity.name
    : edge
      ? `${edge.source_name} → ${edge.target_name}`
      : relation
        ? `${relation.subject_name} → ${relation.object_name}`
        : chunk
          ? chunk.heading ?? chunk.id
          : null;

  const entityRelations = entity && result
    ? result.relations.filter(
        (item) =>
          item.resolved_subject_id === entity.id || item.resolved_object_id === entity.id,
      )
    : [];

  const chunkEntities = chunk && result
    ? result.entities.filter((item) =>
        item.mentions.some((mention) => mention.chunk_ids.includes(chunk.id)),
      )
    : [];

  const chunkRelations = chunk && result
    ? result.relations.filter((item) =>
        item.evidence.some((span) => span.chunk_ids.includes(chunk.id)),
      )
    : [];

  const edgeRelations =
    edge && result
      ? result.relations.filter((item) => edge.relation_ids.includes(item.id))
      : [];

  return (
    <div className="inspector">
      <Panel
        title="Inspector"
        subtitle="Everything the run knows about the selection."
        className="inspector-panel"
        actions={
          selectionLabel ? (
            <div className="inspector-actions">
              <Badge tone="accent">{selection?.kind}</Badge>
              <button
                type="button"
                className="icon-button"
                title="Clear selection"
                aria-label="Clear selection"
                onClick={() => onSelect(null)}
              >
                ×
              </button>
            </div>
          ) : null
        }
      >
        {!selection || !selectionLabel ? (
          <EmptyState title="Nothing selected">
            Select an entity or edge in the graph, a highlighted span in the document, or a
            chunk to inspect its evidence and provenance.
          </EmptyState>
        ) : null}

        {entity ? (
          <div className="inspector-stack">
            <div className="entity-title">
              <span
                className="entity-swatch"
                style={{ background: classColors.get(entity.class_id) ?? "#7dd3fc" }}
                aria-hidden="true"
              />
              <div>
                <h3>{entity.name}</h3>
                <p className="muted small">
                  {entity.class_name} · <span className="mono">{entity.class_id}</span>
                </p>
              </div>
            </div>
            <div className="stat-grid">
              <div className="stat">
                <span>mentions</span>
                <strong>{entity.mention_count}</strong>
              </div>
              <div className="stat">
                <span>confidence</span>
                <strong>{formatPercent(entity.confidence)}</strong>
              </div>
              <div className="stat">
                <span>source</span>
                <strong>{entity.source}</strong>
              </div>
            </div>
            {entity.aliases.length > 0 ? (
              <div className="chip-row">
                {entity.aliases.map((alias) => (
                  <span className="chip" key={alias}>
                    {alias}
                  </span>
                ))}
              </div>
            ) : null}
            <p className="muted tiny">
              Cluster from <strong>{entity.strategy}</strong> resolution over{" "}
              {entity.member_ids.length} extraction group
              {entity.member_ids.length === 1 ? "" : "s"}. This is a visual grouping, not
              canonical identity.
            </p>
            {entity.merge_reasons.length > 0 ? (
              <details className="reason-list">
                <summary>Why these mentions cluster ({entity.merge_reasons.length})</summary>
                <ul>
                  {entity.merge_reasons.map((reason, index) => (
                    <li key={`${reason}-${index}`}>{reason}</li>
                  ))}
                </ul>
              </details>
            ) : null}

            <h4 className="subhead">
              Occurrences <span className="muted tiny">{entity.mentions.length}</span>
            </h4>
            <div className="occurrence-list">
              {entity.mentions.map((mention, index) => (
                <OccurrenceButton
                  key={mention.id}
                  index={index}
                  mention={mention}
                  color={classColors.get(mention.class_id) ?? "#7dd3fc"}
                  onFocus={onFocus}
                />
              ))}
            </div>

            {entityRelations.length > 0 ? (
              <>
                <h4 className="subhead">Relations</h4>
                <ul className="relation-list">
                  {entityRelations.map((item) => (
                    <li key={item.id}>
                      <button
                        type="button"
                        className="relation-row"
                        onClick={() => onSelect({ kind: "relation", id: item.id })}
                      >
                        <span>{item.subject_name}</span>
                        <span className="relation-predicate">
                          {item.predicate_name || item.predicate_id}
                        </span>
                        <span>{item.object_name}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </>
            ) : null}
          </div>
        ) : null}

        {edge ? (
          <div className="inspector-stack">
            <div className="entity-title">
              <div>
                <h3>{edge.predicate_name || edge.predicate_id}</h3>
                <p className="muted small">
                  {edge.source_name} → {edge.target_name}
                </p>
              </div>
              <Badge tone="info">{edge.evidence_count} evidence</Badge>
            </div>
            <div className="stat-grid">
              <div className="stat">
                <span>relations</span>
                <strong>{edge.relation_ids.length}</strong>
              </div>
              <div className="stat">
                <span>confidence</span>
                <strong>{formatPercent(edge.confidence)}</strong>
              </div>
              <div className="stat">
                <span>predicate</span>
                <strong className="mono tiny">{edge.predicate_id}</strong>
              </div>
            </div>
            <h4 className="subhead">Constituent relations</h4>
            <ul className="relation-list">
              {edgeRelations.map((item) => (
                <li key={item.id}>
                  <button
                    type="button"
                    className="relation-row"
                    onClick={() => onSelect({ kind: "relation", id: item.id })}
                  >
                    <span>{item.subject_name}</span>
                    <span className="relation-predicate">{item.predicate_name}</span>
                    <span>{item.object_name}</span>
                  </button>
                </li>
              ))}
            </ul>
            <div className="endpoint-actions">
              <Button
                variant="ghost"
                size="sm"
                onClick={() => onSelect({ kind: "entity", id: edge.source })}
              >
                Inspect subject
              </Button>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => onSelect({ kind: "entity", id: edge.target })}
              >
                Inspect object
              </Button>
            </div>
          </div>
        ) : null}

        {relation ? (
          <RelationBody relation={relation} onSelect={onSelect} onFocus={onFocus} />
        ) : null}

        {chunk ? (
          <div className="inspector-stack">
            <div className="entity-title">
              <div>
                <h3>{chunk.heading || `Chunk ${chunk.index + 1}`}</h3>
                <p className="muted small mono">{chunk.id}</p>
              </div>
              <Badge tone="neutral">§{chunk.index + 1}</Badge>
            </div>
            <div className="stat-grid">
              <div className="stat">
                <span>characters</span>
                <strong>
                  {chunk.char_start}–{chunk.char_end}
                </strong>
              </div>
              <div className="stat">
                <span>bytes</span>
                <strong>
                  {chunk.byte_start}–{chunk.byte_end}
                </strong>
              </div>
              <div className="stat">
                <span>entities</span>
                <strong>{chunkEntities.length}</strong>
              </div>
            </div>
            {chunk.slug ? <p className="muted tiny">section: {chunk.slug}</p> : null}
            <div className="chunk-preview">
              “{truncate(chunk.text.trim(), 520)}”
            </div>
            <div className="endpoint-actions">
              <Button
                variant="ghost"
                size="sm"
                onClick={() => onFocus(chunk.char_start, chunk.char_end)}
              >
                Reveal in document
              </Button>
            </div>
            <h4 className="subhead">Entities in this chunk</h4>
            {chunkEntities.length === 0 ? (
              <p className="muted small">No resolved entity touches this chunk.</p>
            ) : (
              <div className="chip-row">
                {chunkEntities.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className="chip chip-button"
                    onClick={() => onSelect({ kind: "entity", id: item.id })}
                  >
                    <span
                      className="dot"
                      style={{ background: classColors.get(item.class_id) ?? "#7dd3fc" }}
                    />
                    {item.name}
                  </button>
                ))}
              </div>
            )}
            <h4 className="subhead">Relations citing this chunk</h4>
            {chunkRelations.length === 0 ? (
              <p className="muted small">No relation evidence lands in this chunk.</p>
            ) : (
              <ul className="relation-list">
                {chunkRelations.map((item) => (
                  <li key={item.id}>
                    <button
                      type="button"
                      className="relation-row"
                      onClick={() => onSelect({ kind: "relation", id: item.id })}
                    >
                      <span>{item.subject_name}</span>
                      <span className="relation-predicate">{item.predicate_name}</span>
                      <span>{item.object_name}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : null}
      </Panel>

      {document ? (
        <Panel
          title="Occurrence map"
          subtitle="Click a bar to jump to that part of the document."
          className="minimap-panel"
          bodyClassName="minimap-panel-body"
        >
          <DocumentMinimap
            document={document}
            marks={marks}
            classColors={classColors}
            selectedEntityId={entity?.id}
            evidenceRanges={evidenceRanges}
            orientation="vertical"
            onJump={(char) => onFocus(char, char + 1)}
          />
        </Panel>
      ) : null}

      {document ? (
        <AnnotationsPanel
          document={document}
          result={result}
          predicates={predicates}
          onFocus={onFocus}
          onAddRelation={onAddRelation}
          onRemoveAnnotation={onRemoveAnnotation}
        />
      ) : null}
    </div>
  );
}
