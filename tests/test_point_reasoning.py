"""Executable offline LMDB example: historical point entailment with citations."""

from datetime import timedelta

import pytest

from synirmos.core.context import ContextRequest, KnowledgeQuery
from synirmos.core.graph import ApprovalStatus
from synirmos.core.ports.knowledge import ReadSessionClosedError
from synirmos.core.reasoning import PointReasoningLimits, ReasoningLimitExceeded
from synirmos.core.temporal import ReadPoint, ValidInterval
from synirmos.facade import PublishedRelease, Session
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.readers import GestaltReadSessionFactory
from tests.test_publication import NOW, WORKS, _scope, publish_corpus

STORY = NOW - timedelta(days=30)
REVIEW = NOW + timedelta(days=1)
EMPLOYS = "onto:employs"


@pytest.fixture
def world(tmp_path):
    for store, receipt, *_, captured, _writers, mappers in publish_corpus(
        tmp_path,
        valid_interval=ValidInterval(start=STORY, end=STORY + timedelta(days=1)),
        review_at=REVIEW,
        with_inverse=True,
    ):
        yield store, receipt, captured, mappers


def _pin(world, known=REVIEW, *, through=None):
    store, _, _, mappers = world
    ontology_id = mappers[1].release_id("v1")
    return _scope(
        store,
        mappers,
        point=ReadPoint(valid_time=STORY, info_horizon=known),
        ontology_release=ontology_id,
        through_commit=through,
    )


def test_cited_point_inference_uses_late_ontology_at_the_same_pin(world):
    store, receipt, captured, _ = world
    factory = GestaltReadSessionFactory(store)
    before_commits = len(tuple(store._db.temporal.iter_temporal_commits()))
    before = _pin(world, NOW)
    data = {captured.revision.revision_id: captured.data}
    with factory.open(before) as session:
        result = GestaltPointReasoningSession(
            session.reader, GraphOntologyContextProvider(), frozen_reads=data
        ).evaluate(predicate=EMPLOYS)
        assert result.complete and result.observed == result.inferred == ()
    scope = _pin(world)
    with factory.open(scope) as inner:
        policy = GraphOntologyContextProvider().select_pinned(reader=inner.reader)
        assert policy.release.created_at == NOW > STORY
        session = Session(inner, ontology=PublishedRelease(policy.release, policy.activation_id))
        reasoning = session.reasoning(frozen_reads=data)
        (observed,) = reasoning.evaluate(predicate=WORKS).observed
        result = reasoning.evaluate(predicate=EMPLOYS)
        assert result.complete and not result.observed and result.snapshot == scope.snapshot
        (derived,) = result.inferred
        assert derived.fact.subject == observed.object and derived.fact.object == observed.subject
        (step,) = derived.steps
        assert step.premises == (observed,)
        (leaf,) = derived.leaves
        assert leaf.fact == observed
        (citation,) = leaf.citations
        assert citation.evidence_id in receipt.evidence_ids
        assert citation.span.extract(captured.data).decode() == citation.quote
        assert leaf.version_id != citation.version_id
    with pytest.raises(ReadSessionClosedError):
        reasoning.evaluate()
    assert len(tuple(store._db.temporal.iter_temporal_commits())) == before_commits


def test_unverified_source_and_witness_caps_are_explicit(world):
    store, _, captured, _ = world
    original = captured.data
    for data, limits, code in (
        ({}, None, "proof-quote-unverified"),
        ({captured.revision.revision_id: bytes(len(original))}, None, "proof-quote-unverified"),
        (
            {captured.revision.revision_id: original},
            PointReasoningLimits(max_source_bytes=1),
            "proof-quote-unverified",
        ),
        (
            {captured.revision.revision_id: original},
            PointReasoningLimits(max_witness_nodes=1),
            "proof-truncated",
        ),
    ):
        with GestaltReadSessionFactory(store).open(_pin(world)) as session:
            result = GestaltPointReasoningSession(
                session.reader,
                GraphOntologyContextProvider(),
                frozen_reads=data,
                limits=limits,
            ).evaluate(predicate=EMPLOYS)
        assert not result.complete
        assert code in {gap.code for gap in result.inferred[0].gaps}
        assert not any(leaf.citations for leaf in result.inferred[0].leaves)


def test_inference_caps_fail_without_returning_a_partial_closure(world):
    store, _, _, _ = world
    with GestaltReadSessionFactory(store).open(_pin(world)) as session:
        for limits, match in (
            (PointReasoningLimits(max_facts=1), "max_facts"),
            (PointReasoningLimits(max_results=1), "max_results"),
        ):
            reasoning = GestaltPointReasoningSession(
                session.reader,
                GraphOntologyContextProvider(),
                frozen_reads={},
                limits=limits,
            )
            with pytest.raises(ReasoningLimitExceeded, match=match):
                reasoning.evaluate()


def test_ontology_clock_does_not_authorize_story_records_or_later_policy(world):
    store, _, _, _ = world
    factory = GestaltReadSessionFactory(store)
    scope = _pin(world)
    with factory.open(scope) as session:
        # A known document ID may be probed from the later source clock, but
        # the narrow policy read must not return it.
        document_ids = tuple(
            item.logical_id
            for item in store._db.temporal.iter_node_versions()
            if "Document" in item.node.labels
        )
        result = session.reader.read(
            ContextRequest(
                subject_id="policy-probe",
                scope=scope,
                ontology_policy=True,
                query=KnowledgeQuery(entity_ids=document_ids, relationship_ids=()),
            )
        )
        assert not result.entities and not result.evidence
    for denied in (_pin(world, NOW - timedelta(seconds=1)), _pin(world, through=0)):
        with factory.open(denied) as session:
            with pytest.raises(ValueError, match="no approved ontology release"):
                GestaltPointReasoningSession(
                    session.reader, GraphOntologyContextProvider(), frozen_reads={}
                ).evaluate()
    mixed = scope.model_copy(
        update={"approvals": (ApprovalStatus.APPROVED, ApprovalStatus.PROPOSED)}
    )
    with factory.open(mixed) as session:
        with pytest.raises(ValueError, match="approved-only"):
            GestaltPointReasoningSession(
                session.reader, GraphOntologyContextProvider(), frozen_reads={}
            )
