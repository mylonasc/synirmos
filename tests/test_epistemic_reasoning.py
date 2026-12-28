"""Offline four-valued and modal checks over reviewed, scoped LMDB records."""

import pytest

from synirmos.core.context import ContextRequest
from synirmos.core.extraction import ClaimFrame, ClaimPolarity
from synirmos.core.graph import GraphWriteBatch
from synirmos.core.reasoning import (
    EpistemicQuery,
    GroundFact,
    PointReasoningLimits,
    ReasoningLimitExceeded,
    WorldAccessibility,
)
from synirmos.storage.composition import publish_items
from synirmos.storage.mappings.accessibility import WorldAccessMapper
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.readers import GestaltReadSessionFactory
from tests.test_publication import TIMING, WORKS, _scope, publish_corpus


@pytest.fixture
def world(tmp_path):
    for store, _, _, _, _, _, captured, writers, mappers in publish_corpus(
        tmp_path, with_claim_fields=True
    ):
        before = _scope(store, mappers, ontology_release=mappers[1].release_id("v1"))
        factory = GestaltReadSessionFactory(store)
        with factory.open(before) as inner:
            context = inner.reader.read(ContextRequest(subject_id="fixture", scope=before))
        (seed,) = tuple(edge for edge in context.relationships if edge.predicate_id == WORKS)
        yield store, captured, mappers, writers["resolved"], seed


def _claim(world, frame, polarity, key):
    _, _, mappers, writer, edge = world
    mapper = mappers[-1]
    statement = frame.statement_id(edge.source_id, WORKS, edge.target_id, polarity)
    approved = mapper.domain_relationship(
        edge.source_id,
        WORKS,
        edge.target_id,
        polarity=polarity,
        frame=frame,
        ontology_version="v1",
        operation_id=key,
        visibility=edge.visibility,
        assertion_id=key,
        statement_id=statement,
        evidence_ids=edge.evidence_ids,
    )
    writer.write(
        GraphWriteBatch(
            context=mapper.context(run_id="t", capture_id=key), relationships=(approved,)
        )
    )


def _read_scope(world, *, through=None):
    store, _, mappers, *_ = world
    return _scope(
        store, mappers, ontology_release=mappers[1].release_id("v1"), through_commit=through
    )


def _evaluate(world, scope, *, operator=None, agent=None, query_world="world", max_states=256):
    store, captured, _, _, edge = world
    with GestaltReadSessionFactory(store).open(scope) as inner:
        reasoning = GestaltPointReasoningSession(
            inner.reader,
            GraphOntologyContextProvider(),
            frozen_reads={captured.revision.revision_id: captured.data},
            limits=PointReasoningLimits(max_modal_states=max_states),
        )
        return reasoning.evaluate_epistemic(
            EpistemicQuery(
                fact=GroundFact(subject=edge.source_id, predicate=WORKS, object=edge.target_id),
                world=query_world,
                operator=operator,
                agent=agent,
            )
        )


def test_signed_world_status_is_four_valued_and_quote_verified(world):
    store, captured, *_ = world
    first = _read_scope(world)
    assert _evaluate(world, first).status == "unknown"
    belief = _evaluate(world, first, query_world="alice:belief")
    assert belief.status == "refuted" and belief.supports[0].holder_agent_id == "alice"
    _claim(world, ClaimFrame(), ClaimPolarity.NEGATIVE, "objective:denied")
    denied_pin = _read_scope(world)
    denied = _evaluate(world, denied_pin)
    assert denied.status == "refuted"
    _claim(world, ClaimFrame(), ClaimPolarity.POSITIVE, "objective:asserted")
    after_commits = len(tuple(store._db.temporal.iter_temporal_commits()))
    both = _evaluate(world, _read_scope(world))
    assert both.status == "both" and len(both.supports) == 2
    assert {support.polarity for support in both.supports} == set(ClaimPolarity)
    assert all(s.world == "world" and s.holder_agent_id is None for s in both.supports)
    for support in both.supports:
        (citation,) = support.leaf.citations
        assert citation.span.extract(captured.data).decode() == citation.quote
    assert _evaluate(world, denied_pin) == denied
    assert len(tuple(store._db.temporal.iter_temporal_commits())) == after_commits


def test_explicit_modal_accessibility_is_pinned(world):
    store, _, *_ = world
    _claim(
        world,
        ClaimFrame(epistemic_world="alice:other", holder_agent_id="alice"),
        ClaimPolarity.POSITIVE,
        "belief:asserted",
    )
    _claim(world, ClaimFrame(), ClaimPolarity.NEGATIVE, "objective:denied")
    old = _read_scope(world)
    mapper = WorldAccessMapper()
    link = WorldAccessibility(
        from_world="world", to_world="alice:other", agent="alice", kind="belief"
    )

    def publish_link():
        item = mapper.project(link, TIMING)
        publish_items(
            store,
            (item,),
            mapper=mapper,
            run_id="t",
            capture_id=item.entity_id,
        )
        return item.entity_id

    link_id = publish_link()
    assert publish_link() == link_id
    new = _read_scope(world)
    believes = _evaluate(world, new, operator="BELIEVES", agent="alice")
    assert believes.status == "supported" and not believes.gaps
    assert believes.accessibility[0].record_id == link_id
    assert believes.supports[0].holder_agent_id == "alice"
    assert _evaluate(world, new).status == "refuted"
    assert _evaluate(world, new, operator="KNOWS", agent="alice").status == "unknown"
    assert _evaluate(world, old, operator="BELIEVES", agent="alice").status == "unknown"
    with pytest.raises(ReasoningLimitExceeded, match="max_states"):
        _evaluate(world, new, operator="BELIEVES", agent="alice", max_states=1)
