"""Deterministic grounded proposals; no model, agent or graph-write authority."""

from __future__ import annotations

import re

from ..core.documents import DocumentRevision, SourceSpan
from ..core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    ExtractionSubject,
    RelationCandidate,
)
from ..core.graph import Visibility
from .schema import ExtractionSchema

_CAPITAL = re.compile(r"\b[A-Z][\w\-]*\b")


def subject_for_span(
    revision: DocumentRevision,
    span: SourceSpan,
    text: str,
    visibility: Visibility,
    *,
    chunk_occurrence_id: str | None = None,
) -> ExtractionSubject:
    """Compose one subject; caller retains original bytes for verification."""
    return ExtractionSubject(
        revision=revision,
        span=span,
        text=text,
        visibility=visibility,
        chunk_occurrence_id=chunk_occurrence_id,
    )


def _byte_span(subject: ExtractionSubject, start_char: int, end_char: int) -> SourceSpan:
    prefix = len(subject.text[:start_char].encode("utf-8"))
    length = len(subject.text[start_char:end_char].encode("utf-8"))
    return SourceSpan(
        revision_id=subject.span.revision_id,
        content=subject.span.content,
        start=subject.span.start + prefix,
        end=subject.span.start + prefix + length,
    )


class DeterministicExtractor:
    """Propose capitalized mentions with schema-constrained classes/predicates."""

    def __init__(self, schema: ExtractionSchema) -> None:
        self._schema = schema

    @property
    def schema(self) -> ExtractionSchema:
        return self._schema

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        if operation.profile.schema_fingerprint != self._schema.fingerprint:
            raise ValueError("Extraction schema fingerprint mismatch; rebuild the operation")
        subject = operation.subject
        limits = operation.profile.limits
        names: list[tuple[str, int, int]] = []
        seen: set[str] = set()
        for match in _CAPITAL.finditer(subject.text):
            name = match.group(0)
            if name not in seen:
                seen.add(name)
                names.append((name, match.start(), match.end()))
            if len(names) >= limits.max_entities:
                break
        entities: list[EntityCandidate] = []
        for index, (name, start, end) in enumerate(names):
            if not self._schema.allowed_classes:
                break
            class_id = self._schema.allowed_classes[index % len(self._schema.allowed_classes)]
            span = _byte_span(subject, start, end)
            entities.append(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key=f"e{index}",
                    name=name,
                    class_id=class_id,
                    evidence=(EvidenceSpan(span=span, quote=name),),
                )
            )
        relations: list[RelationCandidate] = []
        if len(entities) >= 2 and self._schema.allowed_predicates and limits.max_relations >= 1:
            first, second = entities[0], entities[1]
            predicate = _compatible_predicate(self._schema, first.class_id, second.class_id)
            if predicate is not None:
                start = subject.text.index(first.name)
                end = subject.text.index(second.name) + len(second.name)
                span = _byte_span(subject, start, end)
                relations.append(
                    RelationCandidate(
                        operation_id=operation.operation_id,
                        local_key="r0",
                        subject_key=first.local_key,
                        predicate_id=predicate,
                        object_key=second.local_key,
                        evidence=(EvidenceSpan(span=span, quote=subject.text[start:end]),),
                    )
                )
        # Truncate evidence deterministically without inventing new spans.
        total_evidence = sum(len(e.evidence) for e in (*entities, *relations))
        if total_evidence > limits.max_evidence_spans:
            raise ValueError("deterministic evidence exceeds extraction limits")
        return ExtractionCandidates(
            operation=operation, run_id=run_id, entities=tuple(entities), relations=tuple(relations)
        )


def _compatible_predicate(
    schema: ExtractionSchema, subject_class: str, object_class: str
) -> str | None:
    for predicate in schema.allowed_predicates:
        try:
            schema.check_predicate(predicate, subject_class, object_class)
            return predicate
        except ValueError:
            continue
    return None
