"""Publish or retract one reviewed cross-chunk synthesis over a pinned reader.

The plan is advisory only: every cited span is verified against the bytes of its
own captured revision, every cited chunk occurrence, evidence record and
endpoint is re-read through the same approved pinned reader, and the writer
rechecks the exact target, replay and clock rules transactionally. A synthesis
never touches the records it interprets, so a retraction restores the earlier
read exactly.
"""

from ..core.context import ContextRequest, KnowledgeQuery, ResultStatus
from ..core.graph import (
    ApprovalStatus,
    EntityWrite,
    GraphWriteBatch,
    VersionIntent,
    WriteOperation,
)
from ..core.synthesis import (
    SynthesisDecision,
    SynthesisRetraction,
    verify_synthesis_spans,
)
from ..core.temporal import RevisionTiming
from ..processing.ontology.models import OntologyStatus
from ..storage.mappings.synthesis import REVIEWED_LABEL, SynthesisMapper, read_decision
from ..storage.readers import current_commit
from .publication import PublicationError


def _scope(reader, ontology) -> None:
    """Review compares against the current head, so a stale pin cannot hide a decision."""
    scope = reader.scope
    head = current_commit(
        reader._store, scope.snapshot.point, scope.snapshot.graph_profile_fingerprint
    )
    if (
        scope.approvals != (ApprovalStatus.APPROVED,)
        or ontology.activation_id != scope.snapshot.ontology_release
        or ontology.context.request.scope != scope
        or scope.snapshot.commit_horizon != head
    ):
        raise PublicationError(
            "synthesis review requires the current commit prefix and same-pin approved ontology"
        )


def _read(reader, entity_ids: tuple[str, ...]):
    request = ContextRequest(
        subject_id="publication:reviewed-synthesis",
        scope=reader.scope,
        query=KnowledgeQuery(entity_ids=entity_ids),
    )
    result = reader.read(request)
    if result.request != request or result.status != ResultStatus.COMPLETE or result.gaps:
        raise PublicationError(
            "the review pin does not expose a complete selection for this synthesis"
        )
    return result


def _visible(reader, entity_id: str, label: str):
    records = [item for item in _read(reader, (entity_id,)).entities if item.entity_id == entity_id]
    if len(records) != 1 or label not in records[0].labels:
        raise PublicationError(f"{entity_id} is not a visible {label} record at the review pin")
    return records[0]


def _check_predicate(claim, ontology) -> None:
    active = {
        item.property_id
        for item in ontology.release.properties
        if item.status == OntologyStatus.ACTIVE
    }
    if claim.predicate_id not in active:
        raise PublicationError("a synthesis predicate must be active in the pinned release")


def _check_spans(reader, claim, revisions) -> None:
    """Every span: own revision bytes, its chunk window, and its own cited evidence record.

    Evidence records are read the way the scoped reader exposes them: attached to
    the records that cite them, admitted at the information cutoff. A chunk that
    does not cite the span's evidence, or evidence that never became visible at
    the review pin, cannot support the claim.
    """
    verify_synthesis_spans(claim, revisions)
    anchors = tuple(sorted({span.chunk_occurrence_id for span in claim.spans}))
    result = _read(reader, anchors)
    chunks = {record.entity_id: record for record in result.entities}
    evidence = {item.evidence_id: item for item in result.evidence}
    point = reader.scope.snapshot.point
    for span in claim.spans:
        chunk = chunks.get(span.chunk_occurrence_id)
        if chunk is None or "Chunk" not in chunk.labels:
            raise PublicationError(
                f"{span.chunk_occurrence_id} is not a visible Chunk record at the review pin"
            )
        if span.evidence_id not in chunk.evidence_ids:
            raise PublicationError("the synthesis chunk occurrence does not cite this evidence")
        properties = chunk.properties.to_dict()
        revision_id = properties.get("revision_id")
        if revision_id is not None and revision_id != span.span.revision_id:
            raise PublicationError("a synthesis span differs from its chunk's captured revision")
        start, end = properties.get("span_start"), properties.get("span_end")
        if (
            isinstance(start, int)
            and isinstance(end, int)
            and (span.span.start < start or span.span.end > end)
        ):
            raise PublicationError("a synthesis span lies outside its pinned chunk window")
        cited = evidence.get(span.evidence_id)
        if cited is None:
            raise PublicationError(
                f"{span.evidence_id} is not a visible evidence record at the review pin"
            )
        if cited.span is None or cited.span != span.span:
            raise PublicationError("a synthesis span differs from its cited evidence record")
        quote = cited.properties.to_dict().get("quote")
        if quote != span.quote:
            raise PublicationError("a synthesis quote differs from its cited evidence record")
        if not cited.visibility.timing.valid.overlaps(claim.valid):
            raise PublicationError("a synthesis span is not valid within the claim interval")
        if cited.visibility.timing.info_horizon > point.info_horizon:
            raise PublicationError("a synthesis span is outside the review information horizon")


def _decision_at(reader, mapper: SynthesisMapper, entity_id: str):
    record = next(
        (item for item in _read(reader, (entity_id,)).entities if item.labels == (REVIEWED_LABEL,)),
        None,
    )
    if record is None:
        return None
    decision = read_decision(record)
    if mapper.synthesis_id(decision.claim_id) != record.entity_id:
        raise PublicationError("the synthesis record differs from this mapper's claim identity")
    return record


def _unchanged(proposed: EntityWrite, current) -> bool:
    """Same claim, review, evidence and timing: a replay, not a new revision."""
    return proposed.model_dump(exclude={"intent"}) == current.model_dump(exclude={"version_id"})


def record_reviewed_synthesis(
    decision: SynthesisDecision,
    *,
    reader,
    ontology,
    revisions: dict[str, bytes],
    mapper: SynthesisMapper,
    writer,
    run_id: str,
):
    """Publish one host-approved synthesis; the writer rechecks replay and clocks."""
    decision = SynthesisDecision.model_validate(decision.model_dump(mode="json"))
    _scope(reader, ontology)
    _check_predicate(decision.claim, ontology)
    _check_spans(reader, decision.claim, revisions)
    for entity_id in (decision.claim.subject_id, decision.claim.object_id):
        _visible(reader, entity_id, "Entity")
    horizon = reader.scope.snapshot.point.info_horizon
    if decision.review.decided_at < horizon:
        raise PublicationError("a synthesis review cannot be backdated before the review pin")
    current = _decision_at(reader, mapper, mapper.synthesis_id(decision.claim_id))
    proposed = mapper.project(
        decision,
        RevisionTiming(
            valid=decision.claim.valid,
            observed_at=decision.review.decided_at,
            info_horizon=decision.review.decided_at,
        ),
    )
    if current is not None and not _unchanged(proposed, current):
        raise PublicationError(
            "a different synthesis already occupies this claim at the review pin; "
            "retract the current version first"
        )
    context = mapper.context(run_id=run_id, record_id=decision.claim_id).model_copy(
        update={"ontology_release": ontology.activation_id}
    )
    return writer.write(GraphWriteBatch(context=context, entities=(proposed,)))


def _amended(current, retraction: SynthesisRetraction):
    """Claim identity, spans and evidence stay fixed; timing may only narrow."""
    return current.model_dump(exclude={"version_id"}) | {
        "visibility": current.visibility.model_copy(
            update={
                "reviewed_at": retraction.review.decided_at,
                "timing": current.visibility.timing.model_copy(update={"valid": retraction.valid}),
            }
        )
    }


def retract_reviewed_synthesis(
    retraction: SynthesisRetraction,
    *,
    reader,
    ontology,
    mapper: SynthesisMapper,
    writer,
    run_id: str,
):
    """Retract one exact approved synthesis version; the earlier read is restored."""
    retraction = SynthesisRetraction.model_validate(retraction.model_dump(mode="json"))
    _scope(reader, ontology)
    current = _decision_at(reader, mapper, retraction.target.entity_id)
    if current is None or (current.entity_id, current.version_id) != (
        retraction.target.entity_id,
        retraction.target.version_id,
    ):
        raise PublicationError(
            "the synthesis retraction must target the current approved version at the review pin"
        )
    horizon = reader.scope.snapshot.point.info_horizon
    if retraction.review.decided_at < max(current.visibility.available_at, horizon):
        raise PublicationError(
            "a synthesis retraction cannot predate the decision it retracts or the review pin"
        )
    if not current.visibility.timing.valid.covers(retraction.valid):
        raise PublicationError("a synthesis retraction cannot widen the claim interval")
    record = EntityWrite.model_validate(
        _amended(current, retraction)
        | {
            "intent": VersionIntent(
                version_key=retraction.version_key,
                operation=WriteOperation.RETRACT,
                supersedes_version_id=current.version_id,
                review=retraction.review,
            )
        }
    )
    context = mapper.context(run_id=run_id, record_id=retraction.version_key).model_copy(
        update={"ontology_release": ontology.activation_id}
    )
    return writer.write(GraphWriteBatch(context=context, entities=(record,)))
