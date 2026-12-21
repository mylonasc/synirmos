"""Validated proposals; schema admissibility with explicit byte verification."""

from __future__ import annotations

from ..core.documents import ContentMismatchError
from ..core.extraction import ExtractionCandidates
from ..core.models import CoverageGap, CoverageStatus
from .schema import ExtractionSchema


def validate_proposal(
    candidates: ExtractionCandidates,
    schema: ExtractionSchema,
    original: bytes,
    *,
    source: str = "extraction",
) -> tuple[ExtractionCandidates, tuple[CoverageGap, ...]]:
    """Check schema admissibility and byte support; violations become explicit gaps.

    Byte mismatches fail closed (untrusted bytes), never silent gaps. Schema
    violations exclude the offending candidate plus dependent relations and emit
    a gap per exclusion. The returned candidates keep the same operation/run
    lineage; nothing is published here.
    """

    if candidates.operation.profile.schema_fingerprint != schema.fingerprint:
        raise ValueError("extraction schema fingerprint mismatch; rebuild the operation")
    gaps: list[CoverageGap] = []
    kept_entities = []
    dropped_entities: set[str] = set()
    for entity in candidates.entities:
        try:
            schema.check_class(entity.class_id)
            schema.check_attributes(entity.attributes, owner=entity.class_id)
            for evidence in entity.evidence:
                evidence.verify(original)
        except ContentMismatchError as exc:
            raise ContentMismatchError(
                f"entity {entity.local_key} evidence mismatch: {exc}"
            ) from exc
        except ValueError as exc:
            dropped_entities.add(entity.local_key)
            gaps.append(
                CoverageGap(
                    code="extraction-schema-violation",
                    status=CoverageStatus.PARTIAL,
                    message=f"entity {entity.local_key} excluded: {exc}",
                    source=source,
                )
            )
            continue
        kept_entities.append(entity)
    kept_relations = []
    for relation in candidates.relations:
        if relation.subject_key in dropped_entities or relation.object_key in dropped_entities:
            gaps.append(
                CoverageGap(
                    code="extraction-schema-violation",
                    status=CoverageStatus.PARTIAL,
                    message=f"relation {relation.local_key} excluded with its endpoint",
                    source=source,
                )
            )
            continue
        try:
            subjects = {e.local_key: e for e in kept_entities}
            schema.check_predicate(
                relation.predicate_id,
                subjects[relation.subject_key].class_id,
                subjects[relation.object_key].class_id,
            )
            schema.check_attributes(relation.attributes, owner=relation.predicate_id, relation=True)
            for evidence in relation.evidence:
                evidence.verify(original)
        except ContentMismatchError as exc:
            raise ContentMismatchError(
                f"relation {relation.local_key} evidence mismatch: {exc}"
            ) from exc
        except ValueError as exc:
            gaps.append(
                CoverageGap(
                    code="extraction-schema-violation",
                    status=CoverageStatus.PARTIAL,
                    message=f"relation {relation.local_key} excluded: {exc}",
                    source=source,
                )
            )
            continue
        kept_relations.append(relation)
    valid = candidates.model_copy(
        update={"entities": tuple(kept_entities), "relations": tuple(kept_relations)}
    )
    return valid, tuple(gaps)
