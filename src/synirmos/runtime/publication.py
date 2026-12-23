"""Reviewed support-preserving publication: staged approval to graph writes.

The composer enforces the publication trust boundary: only the latest review
may be APPROVED, staged candidates must re-validate under the caller's schema
with byte-verified evidence, and every published record carries its evidence
IDs, review provenance and distinct assertion identity. Direct mapper calls
cannot substitute for this gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter

from ..core.context import EvidenceRecord
from ..core.contracts import contract_id, json_fingerprint
from ..core.documents import ContentMismatchError
from ..core.extraction import ExtractionCandidates, ReviewDecision
from ..core.graph import ApprovalStatus, Properties, Visibility
from ..core.logging import get_logger, log_stage
from ..core.temporal import ValidInterval
from ..extraction.schema import ExtractionSchema
from ..extraction.validation import validate_proposal
from ..resolution import ResolutionMap
from ..staging.store import StagingStore
from ..storage.batches import iter_write_batches
from ..storage.mappings.evidence import EvidenceMapper
from ..storage.mappings.resolved import ResolvedMapper


class PublicationError(ValueError):
    """Staged candidates cannot be published under the supplied policy/evidence."""


_LOGGER = get_logger(__name__)


@dataclass(frozen=True)
class PublicationReceipt:
    staged_id: str
    decision_id: str
    entity_ids: tuple[str, ...]
    assertion_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]


def _validity(visibility: Visibility, interval: ValidInterval | None) -> Visibility:
    if interval is None:
        return visibility
    return visibility.model_copy(
        update={"timing": visibility.timing.model_copy(update={"valid": interval})}
    )


def _quote_properties(span) -> Properties:
    fields = {"quote": span.quote}
    if span.encoding != "utf-8":
        fields["encoding"] = span.encoding
    return Properties(fields)


def publish_approved(
    *,
    staging: StagingStore,
    staged_id: str,
    resolution: ResolutionMap,
    mapper: ResolvedMapper,
    evidence_mapper: EvidenceMapper,
    resolved_writer,
    evidence_writer,
    schema: ExtractionSchema,
    reads: dict[str, bytes],
    run_id: str,
) -> PublicationReceipt:
    """Publish one approved staged proposal with evidence, review and supports.

    Replaying a reviewed relation with different canonical endpoints conflicts
    on its support key even when the subject has no chunk or MENTIONS edges.
    """
    if not isinstance(run_id, str) or not run_id.strip():
        raise PublicationError("publication requires a nonblank run ID")
    started = perf_counter()
    with log_stage("publication", staged_id=staged_id, run_id=run_id):
        record = staging.get(staged_id)
        reviews: tuple[ReviewDecision, ...] = record["reviews"]
        if not reviews or reviews[-1].status != ApprovalStatus.APPROVED:
            raise PublicationError("publication requires a currently approved review")
        review = reviews[-1]
        candidates: ExtractionCandidates = record["candidates"]
        subject = candidates.operation.subject
        data = reads.get(subject.span.revision_id)
        if data is None:
            raise PublicationError("publication requires the frozen subject bytes")
        try:
            valid, gaps = validate_proposal(candidates, schema, data)
        except (ValueError, ContentMismatchError) as exc:
            raise PublicationError(f"staged candidates no longer validate: {exc}") from exc
        if gaps or valid != candidates:
            raise PublicationError("staged candidates no longer validate under the schema")
        source_instance = subject.visibility.source_instance
        operation = candidates.operation
        published_visibility = Visibility(
            source_instance=mapper.source_instance,
            collection_ids=(mapper.collection_id,),
            approval=mapper.approval,
            timing=subject.visibility.timing,
            reviewed_at=review.decided_at,
        )
        ontology_version = operation.profile.ontology_release or "unbound"
        local_to_canonical: dict[str, str] = {}
        entity_ids: list[str] = []
        assertion_ids: list[str] = []
        evidence_ids: list[str] = []
        evidence_writes = []
        resolved_writes = []
        for candidate in valid.entities:
            mention_id = f"{source_instance}:{candidate.candidate_id}"
            if candidate.reuse_entity_id is not None:
                canonical = candidate.reuse_entity_id
            else:
                canonical, _ = resolution.resolve(mention_id, candidate.class_id, candidate.name)
            local_to_canonical[candidate.local_key] = canonical
            entity_ids.append(canonical)
            candidate_evidence: list[str] = []
            for index, span in enumerate(candidate.evidence):
                evidence_id = contract_id("evidence", candidate.candidate_id, str(index))
                evidence_writes.append(
                    evidence_mapper.project(
                        EvidenceRecord(
                            evidence_id=evidence_id,
                            version_id=contract_id("evidence-version", evidence_id),
                            visibility=subject.visibility,
                            properties=_quote_properties(span),
                            span=span.span,
                        )
                    )
                )
                candidate_evidence.append(evidence_id)
                evidence_ids.append(evidence_id)
            assertion_id = contract_id("assertion", candidate.candidate_id, review.decision_id)
            assertion_ids.append(assertion_id)
            resolved_writes.append(
                mapper.entity(
                    canonical,
                    candidate.class_id,
                    candidate.name,
                    ontology_version=ontology_version,
                    operation_id=operation.operation_id,
                    visibility=_validity(published_visibility, candidate.valid_interval),
                    assertion_id=assertion_id,
                    evidence_ids=tuple(candidate_evidence),
                    review=review,
                    attributes=candidate.attributes,
                )
            )
            if subject.chunk_occurrence_id is not None:
                mention_assertion = contract_id(
                    "assertion", "mention", candidate.candidate_id, review.decision_id
                )
                assertion_ids.append(mention_assertion)
                resolved_writes.append(
                    mapper.mention(
                        subject.chunk_occurrence_id,
                        canonical,
                        ontology_version=ontology_version,
                        operation_id=operation.operation_id,
                        visibility=published_visibility,
                        assertion_id=mention_assertion,
                        evidence_ids=tuple(candidate_evidence),
                        review=review,
                    )
                )
        entities_by_key = {e.local_key: e for e in valid.entities}
        for relation in valid.relations:
            try:
                subject_id = local_to_canonical[relation.subject_key]
                object_id = local_to_canonical[relation.object_key]
            except KeyError as exc:
                raise PublicationError(
                    f"relation endpoint is not a resolved entity: {exc}"
                ) from exc
            subject_candidate = entities_by_key[relation.subject_key]
            object_candidate = entities_by_key[relation.object_key]
            statement_id = relation.frame.statement_id(
                subject_id,
                relation.predicate_id,
                object_id,
                relation.polarity,
            )
            assertion_id = contract_id(
                "assertion",
                relation.candidate_id,  # operation + local key, independent of resolution
                json_fingerprint([e.model_dump(mode="json") for e in relation.evidence]),
                review.decision_id,
            )
            assertion_ids.append(assertion_id)
            relation_evidence: list[str] = []
            for index, span in enumerate(relation.evidence):
                evidence_id = contract_id("evidence", relation.candidate_id, str(index))
                evidence_writes.append(
                    evidence_mapper.project(
                        EvidenceRecord(
                            evidence_id=evidence_id,
                            version_id=contract_id("evidence-version", evidence_id),
                            visibility=subject.visibility,
                            properties=_quote_properties(span),
                            span=span.span,
                        )
                    )
                )
                relation_evidence.append(evidence_id)
                evidence_ids.append(evidence_id)
            schema.check_predicate(
                relation.predicate_id, subject_candidate.class_id, object_candidate.class_id
            )
            resolved_writes.append(
                mapper.domain_relationship(
                    subject_id,
                    relation.predicate_id,
                    object_id,
                    polarity=relation.polarity,
                    frame=relation.frame,
                    attributes=relation.attributes,
                    ontology_version=ontology_version,
                    operation_id=operation.operation_id,
                    visibility=_validity(published_visibility, relation.valid_interval),
                    assertion_id=assertion_id,
                    statement_id=statement_id,
                    evidence_ids=tuple(relation_evidence),
                    review=review,
                )
            )
        evidence_context = evidence_mapper.context(
            run_id=run_id, operation_id=f"publish:{staged_id[:24]}"
        )
        for batch in iter_write_batches(
            evidence_writes,
            context=evidence_context,
            payload_size=evidence_writer.encoded_payload_bytes,
        ):
            evidence_writer.write(batch)
        resolved_context = mapper.context(run_id=run_id, capture_id=f"publish:{staged_id[:24]}")
        for batch in iter_write_batches(
            resolved_writes,
            context=resolved_context,
            payload_size=resolved_writer.encoded_payload_bytes,
        ):
            resolved_writer.write(batch)
        receipt = PublicationReceipt(
            staged_id=staged_id,
            decision_id=review.decision_id,
            entity_ids=tuple(sorted(set(entity_ids))),
            assertion_ids=tuple(sorted(set(assertion_ids))),
            evidence_ids=tuple(sorted(set(evidence_ids))),
        )
        _LOGGER.info(
            "Published staged proposal in %.1fms: entities=%d assertions=%d evidence=%d",
            (perf_counter() - started) * 1000.0,
            len(receipt.entity_ids),
            len(receipt.assertion_ids),
            len(receipt.evidence_ids),
        )
        return receipt


__all__ = ["PublicationError", "PublicationReceipt", "publish_approved"]
