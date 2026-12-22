"""Plan one reviewed identity merge or unmerge over an approved, pinned reader.

The runtime never rewrites observed entities, mentions or supports: it publishes
one audited decision record, or retracts that record's exact current version.
GestaltDB's writer rechecks the exact target, timing narrowing and replay
conflicts transactionally, so this plan is advisory only.
"""

from ..core.context import ContextRequest, KnowledgeQuery, ResultStatus
from ..core.graph import (
    ApprovalStatus,
    EntityWrite,
    GraphWriteBatch,
    Properties,
    VersionIntent,
    WriteOperation,
)
from ..core.supports import ReviewedEqualityMerge, ReviewedEqualityUnmerge
from ..core.temporal import RevisionTiming
from ..processing.ontology.models import OntologyStatus
from ..storage.mappings.equality import REVIEWED_LABEL, EqualityMapper, read_decision
from ..storage.readers import current_commit
from .publication import PublicationError


def _scope(reader, ontology):
    """Identity review compares against the current head, so a stale pin cannot hide a decision."""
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
            "identity review requires the current commit prefix and same-pin approved ontology"
        )
    return scope


def _read(reader, entity_ids: tuple[str, ...]):
    request = ContextRequest(
        subject_id="publication:reviewed-equality",
        scope=reader.scope,
        query=KnowledgeQuery(entity_ids=entity_ids),
    )
    result = reader.read(request)
    if result.request != request or result.status != ResultStatus.COMPLETE or result.gaps:
        raise PublicationError(
            "the review pin does not expose a complete selection for this decision"
        )
    return result


def _individual(reader, entity_id: str, classes: frozenset[str]):
    result = _read(reader, (entity_id,))
    if len(result.entities) != 1:
        raise PublicationError(
            "an identity endpoint is not a visible published individual at the pin"
        )
    (node,) = result.entities
    class_id = node.properties.to_dict().get("class_id")
    if "Entity" not in node.labels or not isinstance(class_id, str) or class_id not in classes:
        raise PublicationError("an identity endpoint is not a pinned-ontology domain individual")
    return node


def _decision(reader, mapper: EqualityMapper, entity_id: str):
    record = next(
        (item for item in _read(reader, (entity_id,)).entities if item.labels == (REVIEWED_LABEL,)),
        None,
    )
    if record is None:
        return None
    decision = read_decision(record)
    if mapper.link_id(*decision.endpoints) != record.entity_id:
        raise PublicationError("the decision record differs from this mapper's endpoint pair")
    return record


def _unchanged(proposed: EntityWrite, current) -> bool:
    """Same decision, membership, evidence and timing: a replay, not a new revision."""
    return proposed.model_dump(exclude={"intent"}) == current.model_dump(exclude={"version_id"})


def merge_reviewed_equality(
    merge: ReviewedEqualityMerge,
    *,
    reader,
    ontology,
    mapper: EqualityMapper,
    writer,
    run_id: str,
):
    """Apply a host-approved identity decision; the writer rechecks the exact target."""
    merge = ReviewedEqualityMerge.model_validate(merge.model_dump(mode="json"))
    scope = _scope(reader, ontology)
    classes = frozenset(
        item.class_id for item in ontology.release.classes if item.status == OntologyStatus.ACTIVE
    )
    _individual(reader, merge.left_id, classes)
    _individual(reader, merge.right_id, classes)
    decision = merge.decision
    current = _decision(reader, mapper, mapper.link_id(*decision.endpoints))
    horizon = scope.snapshot.point.info_horizon
    if merge.review.decided_at < horizon:
        raise PublicationError("an identity decision cannot be backdated before the review pin")
    proposed = mapper.project(
        decision,
        RevisionTiming(
            valid=merge.valid,
            observed_at=merge.review.decided_at,
            info_horizon=merge.review.decided_at,
        ),
        intent=VersionIntent(version_key=merge.version_key),
    )
    if current is None:
        if merge.revision is not None:
            raise PublicationError("an identity revision has no current decision at the review pin")
        record = proposed
    else:
        # A reviewed change inherits the record's availability clocks; only the
        # event window may narrow. An identical decision replays through the
        # writer's retry key instead of superseding itself; the replay must
        # rebuild the write shape (creation or revision) that was stored.
        candidate = _revised(
            current, decision.model_dump(mode="json"), merge.review, merge.valid, merge.version_key
        )
        if _unchanged(proposed, current):
            record = proposed
        elif _unchanged(candidate, current):
            record = candidate
        else:
            if merge.revision is None or (merge.revision.entity_id, merge.revision.version_id) != (
                current.entity_id,
                current.version_id,
            ):
                raise PublicationError(
                    "the identity revision must target the current approved decision version"
                )
            previous = read_decision(current)
            if decision.endpoints != previous.endpoints:
                raise PublicationError("an identity revision cannot change the decision endpoints")
            if merge.review.decided_at < current.visibility.available_at:
                raise PublicationError(
                    "an identity revision cannot predate the decision it replaces"
                )
            if not current.visibility.timing.valid.covers(merge.valid):
                raise PublicationError("an identity revision cannot widen the decision interval")
            record = candidate
    context = mapper.context(run_id=run_id, record_id=merge.version_key).model_copy(
        update={"ontology_release": ontology.activation_id}
    )
    return writer.write(GraphWriteBatch(context=context, entities=(record,)))


def unmerge_reviewed_equality(
    unmerge: ReviewedEqualityUnmerge,
    *,
    reader,
    ontology,
    mapper: EqualityMapper,
    writer,
    run_id: str,
):
    """Retract one exact approved decision version; separation is restored on read."""
    unmerge = ReviewedEqualityUnmerge.model_validate(unmerge.model_dump(mode="json"))
    scope = _scope(reader, ontology)
    current = _decision(reader, mapper, unmerge.target.entity_id)
    if current is None or (current.entity_id, current.version_id) != (
        unmerge.target.entity_id,
        unmerge.target.version_id,
    ):
        raise PublicationError(
            "the unmerge target is not the current approved identity decision at the review pin"
        )
    read_decision(current)
    if unmerge.review.decided_at < max(
        current.visibility.available_at, scope.snapshot.point.info_horizon
    ):
        raise PublicationError(
            "an unmerge cannot predate the decision it retracts or the review pin"
        )
    if not current.visibility.timing.valid.covers(unmerge.valid):
        raise PublicationError("an unmerge cannot widen the retracted decision interval")
    record = _retracted(
        current,
        unmerge.review,
        unmerge.valid,
        unmerge.version_key,
    )
    context = mapper.context(run_id=run_id, record_id=unmerge.version_key).model_copy(
        update={"ontology_release": ontology.activation_id}
    )
    return writer.write(GraphWriteBatch(context=context, entities=(record,)))


def _revised(current, decision: dict, review, valid, version_key: str) -> EntityWrite:
    """Replace only the review provenance and event window of the current decision record."""
    return EntityWrite.model_validate(
        _amended(current, review, valid)
        | {
            "properties": Properties({"decision": decision}),
            "intent": VersionIntent(
                version_key=version_key,
                operation=WriteOperation.CORRECT,
                supersedes_version_id=current.version_id,
                review=review,
            ),
        }
    )


def _retracted(current, review, valid, version_key: str) -> EntityWrite:
    """Retract the exact current version while retaining its audited destination payload."""
    return EntityWrite.model_validate(
        _amended(current, review, valid)
        | {
            "intent": VersionIntent(
                version_key=version_key,
                operation=WriteOperation.RETRACT,
                supersedes_version_id=current.version_id,
                review=review,
            )
        }
    )


def _amended(current, review, valid):
    """Decision identity, membership and evidence stay fixed; timing may only narrow."""
    return current.model_dump(exclude={"version_id"}) | {
        "visibility": current.visibility.model_copy(
            update={
                "reviewed_at": review.decided_at,
                "timing": current.visibility.timing.model_copy(update={"valid": valid}),
            }
        )
    }
