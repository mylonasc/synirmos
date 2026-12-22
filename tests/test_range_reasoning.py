"""Offline finite signed/typed RulePack reasoning with approval, replay and quotes."""

from datetime import timedelta

import pytest

from synirmos.core.context import ContextRequest
from synirmos.core.extraction import ClaimFrame, ClaimPolarity
from synirmos.core.graph import ApprovalStatus, GraphWriteBatch, VersionIntent, WriteOperation
from synirmos.core.reasoning import (
    HornRule,
    PointReasoningLimits,
    ReasoningLimitExceeded,
    RuleAtom,
    RuleComparison,
    RuleLiteral,
    RulePack,
    RuleVariable,
)
from synirmos.core.temporal import ReadPoint, ValidInterval
from synirmos.facade import KnowledgeStore
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.rule_pack import RulePackMapper
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy
from tests.test_point_reasoning import REVIEW, STORY
from tests.test_publication import NOW, PRIORITY, WORKS, _scope, publish_corpus

HEAD = "inferred:review_needed"
VALID = ValidInterval(start=STORY, end=STORY + timedelta(days=3))
DENIED = ValidInterval(start=STORY + timedelta(days=1), end=STORY + timedelta(days=2))


@pytest.fixture
def case(tmp_path):
    for store, _, _, _, _, _, source, writers, mappers in publish_corpus(
        tmp_path,
        valid_interval=VALID,
        review_at=REVIEW,
        with_claim_fields=True,
    ):
        activation = mappers[1].release_id("v1")
        point = ReadPoint(valid_time=STORY, info_horizon=REVIEW)
        seed_scope = _scope(store, mappers, point=point, ontology_release=activation)
        factory = GestaltReadSessionFactory(store)
        with factory.open(seed_scope) as session:
            graph = session.reader.read(ContextRequest(subject_id="seed", scope=seed_scope))
        (edge,) = graph.relationships
        yield store, factory, edge, source, seed_scope, mappers[-1], writers["resolved"]


def _publish_pack(case):
    store, _, _, _, base, *_ = case
    x, y, score = (RuleVariable(variable=name) for name in ("x", "y", "score"))
    rule = HornRule(
        rule_id="explicit-denial-with-priority",
        body=(
            RuleAtom(subject=x, predicate=WORKS, object=y, denied=True),
            RuleAtom(subject=x, predicate=PRIORITY, object=score),
        ),
        head=RuleAtom(subject=x, predicate=HEAD, object=y),
        where=(
            RuleComparison(operator=">=", left=score, right=RuleLiteral(kind="integer", value=2)),
        ),
    )
    pack = RulePack(
        version="v1",
        ontology_activation=base.snapshot.ontology_release,
        created_at=NOW,
        rules=(rule,),
    )
    mapper = RulePackMapper()
    policy = WritePolicy(
        principal_id="host",
        authorization_fingerprint=base.authorization_fingerprint,
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    return KnowledgeStore(store, run_id="t").publish_rule_pack(pack, policy=policy), pack


def _pin(case, rule_pack, *, known=REVIEW, through=None, at=STORY, end=VALID.end):
    _, factory, _, _, base, *_ = case
    mapper = RulePackMapper()
    pin = factory.pin(
        point=ReadPoint(valid_time=at, info_horizon=known),
        graph_profile_fingerprint=base.snapshot.graph_profile_fingerprint,
        ontology_release=base.snapshot.ontology_release,
        rule_pack_id=rule_pack,
        event_end=end,
        through_commit=through,
    )
    return base.model_copy(
        update={
            "snapshot": pin,
            "source_instances": (*base.source_instances, mapper.source_instance),
            "collection_ids": (*base.collection_ids, mapper.collection_id),
        }
    )


def _assert_denial(case):
    _, _, seed, _, _, mapper, writer = case
    visibility = seed.visibility.model_copy(
        update={"timing": seed.visibility.timing.model_copy(update={"valid": DENIED})}
    )
    key = "world:denied"
    statement_id = ClaimFrame().statement_id(
        seed.source_id, WORKS, seed.target_id, ClaimPolarity.NEGATIVE
    )
    denial = mapper.domain_relationship(
        seed.source_id,
        WORKS,
        seed.target_id,
        polarity=ClaimPolarity.NEGATIVE,
        ontology_version="v1",
        operation_id=key,
        visibility=visibility,
        assertion_id=key,
        statement_id=statement_id,
        evidence_ids=seed.evidence_ids,
    )
    writer.write(
        GraphWriteBatch(context=mapper.context(run_id="t", capture_id=key), relationships=(denial,))
    )
    return denial


def _evaluate(case, scope, *, predicate=HEAD, limits=None, **query):
    _, factory, _, source, *_ = case
    with factory.open(scope) as inner:
        reasoning = GestaltPointReasoningSession(
            inner.reader,
            GraphOntologyContextProvider(),
            frozen_reads={source.revision.revision_id: source.data},
            limits=limits,
        )
        return reasoning.evaluate_range(predicate=predicate, **query)


def test_segment_citations_replace_visibility_but_share_source_budget(case):
    from synirmos.storage.reasoning_support import CitationVerifier

    _, factory, _, source, *_ = case
    key, _ = _publish_pack(case)
    scope = _pin(case, key)
    with factory.open(scope) as inner:
        context = inner.reader.read(ContextRequest(subject_id="proof", scope=scope))
    item = context.evidence[0]
    reads = {source.revision.revision_id: source.data}
    quotes = CitationVerifier((item,), reads, len(source.data))
    assert quotes.quote(item.evidence_id).version_id == item.version_id
    quotes.select_evidence(())
    assert quotes.quote(item.evidence_id) is None
    quotes.select_evidence((item.model_copy(update={"version_id": "next"}),))
    assert quotes.quote(item.evidence_id).version_id == "next"
    assert quotes.remaining == 0


def test_typed_signed_rule_only_fires_on_observed_denial_with_exact_proof(case):
    store, _, seed, source, *_ = case
    key, pack = _publish_pack(case)
    before = _pin(case, key)
    assert not _evaluate(case, before).inferred  # another world's denial does not count
    asserted = _assert_denial(case)
    scope = _pin(case, key)
    first = _evaluate(case, scope)
    assert first.complete and not first.observed and first.rule_pack_fingerprint == pack.fingerprint
    (conclusion,) = first.inferred
    assert conclusion.valid == DENIED and conclusion.fact.subject == seed.source_id
    assert (
        conclusion.fact.object == seed.target_id
        and conclusion.fact.polarity == ClaimPolarity.POSITIVE
    )
    (step,) = conclusion.steps
    assert step.rule_id == "rule-pack:explicit-denial-with-priority"
    leaves = {leaf.fact.predicate: leaf for leaf in conclusion.leaves}
    assert leaves[WORKS].record_id == asserted.relationship_id
    assert leaves[WORKS].fact.polarity == ClaimPolarity.NEGATIVE
    assert leaves[PRIORITY].fact.object == RuleLiteral(kind="integer", value=2)
    for leaf in leaves.values():
        (citation,) = leaf.citations
        assert citation.span.extract(source.data).decode() == citation.quote
    (negative,) = _evaluate(case, scope, predicate=WORKS).observed
    assert negative.valid == DENIED and negative.support.fact.polarity == ClaimPolarity.NEGATIVE
    prior = _pin(case, key, known=NOW)
    assert not _evaluate(case, prior).inferred
    assert not _evaluate(case, before).inferred
    commit_count = len(tuple(store._db.temporal.iter_temporal_commits()))
    assert _evaluate(case, scope) == first
    assert len(tuple(store._db.temporal.iter_temporal_commits())) == commit_count


def test_retraction_reduces_the_conclusion_on_next_pin_but_not_the_old_pin(case):
    key, _ = _publish_pack(case)
    denial = _assert_denial(case)
    before = _pin(case, key)
    old = _evaluate(case, before)
    _, _, _, _, _, mapper, writer = case
    split = DENIED.start + timedelta(hours=12)
    retraction_timing = denial.visibility.timing.model_copy(
        update={"valid": ValidInterval(start=split, end=DENIED.end)}
    )
    withdrawn = denial.model_copy(
        update={
            "visibility": denial.visibility.model_copy(update={"timing": retraction_timing}),
            "intent": VersionIntent(
                version_key="retract:fixture", operation=WriteOperation.RETRACT
            ),
        }
    )
    writer.write(
        GraphWriteBatch(
            context=mapper.context(run_id="t", capture_id="retract:fixture"),
            relationships=(withdrawn,),
        )
    )
    (current,) = _evaluate(case, _pin(case, key)).inferred
    assert current.valid == ValidInterval(start=DENIED.start, end=split)
    assert _evaluate(case, before) == old


def test_signed_point_matches_range_at_denial_with_exact_supports(case):
    _, factory, _, source, *_ = case
    key, pack = _publish_pack(case)
    _assert_denial(case)
    expected = _evaluate(case, _pin(case, key))
    reads = {source.revision.revision_id: source.data}
    for instant in (STORY, DENIED.start, DENIED.end):
        scope = _pin(case, key, at=instant, end=None)
        with factory.open(scope) as session:
            reasoning = GestaltPointReasoningSession(
                session.reader, GraphOntologyContextProvider(), frozen_reads=reads
            )
            result = reasoning.evaluate_signed_point(predicate=HEAD)
            assert result.snapshot == scope.snapshot and result.complete
            assert result.rule_pack_fingerprint == pack.fingerprint
            assert result.program_digest == expected.program_digest
            assert bool(result.inferred) == DENIED.contains(instant)
            if result.inferred:
                assert result.inferred[0].leaves == expected.inferred[0].leaves
                assert result.inferred[0].steps == expected.inferred[0].steps
                score = reasoning.evaluate_signed_point(predicate=PRIORITY)
                assert score.observed[0].support.fact.object == RuleLiteral(kind="integer", value=2)
                limited = GestaltPointReasoningSession(
                    session.reader,
                    GraphOntologyContextProvider(),
                    frozen_reads=reads,
                    limits=PointReasoningLimits(max_source_bytes=1),
                )
                assert not limited.evaluate_signed_point(predicate=HEAD).complete


def test_range_limits_and_unsigned_point_api_fail_explicitly(case):
    _, factory, _, _, _, *_ = case
    key, _ = _publish_pack(case)
    _assert_denial(case)
    scope = _pin(case, key)
    with factory.open(scope) as session:
        reasoning = GestaltPointReasoningSession(
            session.reader, GraphOntologyContextProvider(), frozen_reads={}
        )
        with pytest.raises(ValueError, match="require evaluate_range"):
            reasoning.evaluate()
        with pytest.raises(ValueError, match="exceeds the trusted snapshot pin"):
            reasoning.evaluate_range(window=ValidInterval(start=STORY))
    with pytest.raises(ReasoningLimitExceeded, match="max_input_facts"):
        _evaluate(case, scope, limits=PointReasoningLimits(max_input_facts=1))
