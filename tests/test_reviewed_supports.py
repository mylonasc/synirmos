"""Offline public review/correction/retraction workflow on LMDB."""

from datetime import timedelta

import pytest

from synirmos.core.context import ContextRequest
from synirmos.core.extraction import ClaimFrame, ClaimPolarity
from synirmos.core.graph import ApprovalStatus, ApprovedVersionReview, GraphWriteBatch, Properties
from synirmos.core.supports import PublishedSupportRef, ReviewedSupportChange, SupportCorrection
from synirmos.core.temporal import ReadPoint, ValidInterval
from synirmos.facade import KnowledgeStore, PublishedRelease, Session
from synirmos.runtime.publication import PublicationError
from synirmos.storage.backends.gestaltdb_writes import (
    StoredWrite,
    WriteConflictError,
    native_version_id,
)
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy, WritePolicyError
from tests.test_publication import NOW, PRIORITY, WORKS, _scope, publish_corpus

EFFECTIVE = NOW + timedelta(days=1)
DECISION = NOW + timedelta(days=2)


@pytest.fixture
def world(tmp_path):
    for store, _, _, _, _, _, captured, writers, mappers in publish_corpus(
        tmp_path, with_claim_fields=True
    ):
        activation = mappers[1].release_id("v1")
        initial = _scope(store, mappers, ontology_release=activation)
        factory = GestaltReadSessionFactory(store)
        with factory.open(initial) as inner:
            graph = inner.reader.read(ContextRequest(subject_id="support-review", scope=initial))
        target = next(edge for edge in graph.relationships if edge.predicate_id == WORKS)
        props = target.properties.to_dict()
        mapper = mappers[-1]
        # The stable edge ID is support-qualified, not the statement ID.
        corroboration = mapper.domain_relationship(
            target.source_id,
            WORKS,
            target.target_id,
            polarity=ClaimPolarity.NEGATIVE,
            frame=ClaimFrame(
                epistemic_world=props["epistemic_world"], holder_agent_id=props["holder_agent_id"]
            ),
            ontology_version="v1",
            operation_id="corroboration",
            visibility=target.visibility,
            assertion_id="independent-support",
            statement_id=props["statement_id"],
            evidence_ids=target.evidence_ids,
        )
        writers["resolved"].write(
            GraphWriteBatch(
                context=mapper.context(run_id="t", capture_id="corroboration"),
                relationships=(corroboration,),
            )
        )
        yield store, factory, target, corroboration, mappers, captured


def _pin(world, *, valid=NOW, known=NOW, through=None):
    store, _, _, _, mappers, _ = world
    return _scope(
        store,
        mappers,
        point=ReadPoint(valid_time=valid, info_horizon=known),
        through_commit=through,
        ontology_release=mappers[1].release_id("v1"),
    )


def _policy(scope, mappers):
    return WritePolicy(
        principal_id="review-host",
        authorization_fingerprint=scope.authorization_fingerprint,
        source_instances=(mappers[-1].source_instance,),
        collection_ids=(mappers[-1].collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
        ontology_release=scope.snapshot.ontology_release,
    )


def _change(target, *, key="review:1", correction=None):
    return ReviewedSupportChange(
        target=PublishedSupportRef.from_record(target),
        review=ApprovedVersionReview(
            decision_id=key, actor_id="editor", rationale="reviewed source", decided_at=DECISION
        ),
        valid=ValidInterval(start=EFFECTIVE),
        correction=correction,
    )


def _apply(world, scope, change, *, frozen_reads=None, policy=None):
    store, factory, _, _, mappers, _ = world
    with factory.open(scope) as inner:
        ontology = GraphOntologyContextProvider().select_pinned(reader=inner.reader)
        session = Session(
            inner, ontology=PublishedRelease(ontology.release, ontology.activation_id)
        )
        return KnowledgeStore(store, run_id="t").revise_support(
            session,
            change,
            policy=policy or _policy(scope, mappers),
            frozen_reads=frozen_reads,
        )


def _edges(world, scope):
    with world[1].open(scope) as session:
        context = session.reader.read(ContextRequest(subject_id="support-review", scope=scope))
    return {
        edge.relationship_id: edge for edge in context.relationships if edge.predicate_id == WORKS
    }


def _audit(world, change):
    native = world[0]._db.temporal
    version = native.get_edge_version(native_version_id(change.version_key))
    commit = native.get_temporal_commit(version.commit_id)
    return version, StoredWrite.model_validate_json(
        commit.metadata["synirmos_graph"]["intents"][version.version_id]
    )


def test_retraction_keeps_corroboration_exact_audit_and_old_pin(world):
    store, _, target, corroboration, *_ = world
    original = _pin(world)
    change = _change(target)
    result = _apply(world, original, change)
    count = len(tuple(store._db.temporal.iter_temporal_commits()))
    assert _apply(world, original, change) == result
    assert len(tuple(store._db.temporal.iter_temporal_commits())) == count
    assert set(_edges(world, _pin(world, valid=EFFECTIVE, known=DECISION))) == {
        corroboration.relationship_id
    }
    assert target.relationship_id in _edges(world, _pin(world, valid=EFFECTIVE, known=NOW))
    assert target.relationship_id in _edges(world, _pin(world, valid=NOW, known=DECISION))
    assert _edges(world, original)[target.relationship_id] == target
    version, audit = _audit(world, change)
    assert version.edge is None and version.supersedes_version_id == target.version_id
    assert version.reason == change.review.rationale
    assert (
        audit.write.intent.review == change.review
        and audit.write.evidence_ids == target.evidence_ids
    )
    assert audit.write.visibility.timing.info_horizon == target.visibility.timing.info_horizon
    with pytest.raises(WriteConflictError, match="conflicting payload"):
        _apply(
            world,
            original,
            change.model_copy(
                update={"review": change.review.model_copy(update={"rationale": "different"})}
            ),
        )
    with pytest.raises(WriteConflictError, match="no longer the latest"):
        _apply(world, original, _change(target, key="stale:1"))


def test_correction_rechecks_bytes_and_schema_then_keeps_support_identity(world):
    _, _, target, _, _, captured = world
    original = _pin(world)
    correction = SupportCorrection(
        polarity=ClaimPolarity.POSITIVE, attributes=Properties({PRIORITY: 4})
    )
    change = _change(target, correction=correction)
    data = {captured.revision.revision_id: captured.data}
    with pytest.raises(PublicationError, match="evidence or schema"):
        _apply(world, original, change, frozen_reads={captured.revision.revision_id: b"tampered"})
    with pytest.raises(PublicationError, match="evidence or schema"):
        _apply(
            world,
            original,
            _change(target, correction=SupportCorrection(attributes=Properties({PRIORITY: False}))),
            frozen_reads=data,
        )
    receipt = _apply(world, original, change, frozen_reads=data)
    assert _apply(world, original, change, frozen_reads=data) == receipt
    changed = _edges(world, _pin(world, valid=EFFECTIVE, known=DECISION))[target.relationship_id]
    assert changed.version_id != target.version_id and changed.evidence_ids == target.evidence_ids
    assert (
        changed.properties.to_dict()["assertion_id"] == target.properties.to_dict()["assertion_id"]
    )
    assert changed.properties.to_dict()["polarity"] == "positive"
    assert changed.properties.to_dict()["attributes"] == {PRIORITY: 4}
    assert _edges(world, original)[target.relationship_id] == target
    version, audit = _audit(world, change)
    assert version.edge is not None and version.supersedes_version_id == target.version_id
    assert audit.write.intent.review == change.review


def test_review_cannot_rewind_widen_or_borrow_write_authority(world):
    _, _, target, _, mappers, _ = world
    current = _pin(world)
    request = _change(target)
    with pytest.raises(PublicationError, match="predate"):
        _apply(
            world,
            current,
            request.model_copy(
                update={
                    "review": request.review.model_copy(
                        update={"decided_at": NOW - timedelta(seconds=1)}
                    )
                }
            ),
        )
    with pytest.raises(PublicationError, match="widen"):
        _apply(
            world,
            current,
            request.model_copy(update={"valid": ValidInterval(start=NOW - timedelta(seconds=1))}),
        )
    denied = _policy(current, mappers).model_copy(update={"source_instances": ()})
    with pytest.raises(WritePolicyError, match="denies"):
        _apply(world, current, request, policy=denied)
