"""Finite range admission uses the same event winners and citation clock as point reads."""

from datetime import timedelta

import pytest

from synirmos.core.reasoning import ReasoningLimitExceeded
from synirmos.core.temporal import ReadPoint, ValidInterval
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.range_reads import range_segments
from synirmos.storage.readers import GestaltReadSessionFactory
from tests.test_point_reasoning import REVIEW, STORY, _pin
from tests.test_point_reasoning import world as world_fixture
from tests.test_publication import NOW, WORKS

world = world_fixture
WINDOW = ValidInterval(start=STORY - timedelta(days=1), end=STORY + timedelta(days=2))


def _range_scope(world, window=WINDOW, *, known=REVIEW, through_commit=None):
    store, _, _, _ = world
    template = _pin(world)
    pin = GestaltReadSessionFactory(store).pin(
        point=ReadPoint(valid_time=window.start, info_horizon=known),
        event_end=window.end,
        ontology_release=template.snapshot.ontology_release,
        graph_profile_fingerprint=template.snapshot.graph_profile_fingerprint,
        through_commit=through_commit,
    )
    return template.model_copy(update={"snapshot": pin})


def _segments(reader, window=WINDOW, **bounds):
    return tuple(
        range_segments(
            reader,
            window,
            **({"max_versions": 100, "max_segments": 16, "max_membership_checks": 1000} | bounds),
        )
    )


def test_event_window_replays_and_uses_later_citation(world):
    store, _, captured, _ = world
    factory = GestaltReadSessionFactory(store)
    scope = _range_scope(world)
    with factory.open(scope) as session:
        segments = _segments(session.reader)
    assert [segment.valid.start for segment in segments] == [
        WINDOW.start,
        STORY,
        STORY + timedelta(days=1),
    ]
    assert [segment.valid.end for segment in segments] == [
        STORY,
        STORY + timedelta(days=1),
        WINDOW.end,
    ]
    assert not segments[0].relationships and not segments[-1].relationships
    (edge,) = segments[1].relationships
    assert edge.predicate_id == WORKS
    quote = next(item for item in segments[1].evidence if item.evidence_id in edge.evidence_ids)
    assert quote.span.extract(captured.data).decode() == quote.properties.to_dict()["quote"]
    for narrowed in (_range_scope(world, known=NOW), _range_scope(world, through_commit=0)):
        with factory.open(narrowed) as session:
            assert not any(segment.relationships for segment in _segments(session.reader))
    with factory.open(scope) as session:
        assert _segments(session.reader) == segments


def test_point_or_changed_range_does_not_authorize_expansion(world):
    store, *_ = world
    factory = GestaltReadSessionFactory(store)
    with factory.open(_pin(world)) as session:
        with pytest.raises(ValueError, match="exceeds the trusted snapshot pin"):
            _segments(session.reader)
    scope = _range_scope(world)
    wider = WINDOW.model_copy(update={"end": WINDOW.end + timedelta(seconds=1)})
    with factory.open(scope) as session:
        with pytest.raises(ValueError, match="exceeds the trusted snapshot pin"):
            _segments(session.reader, wider)
    forged = scope.model_copy(
        update={"snapshot": scope.snapshot.model_copy(update={"event_end": wider.end})}
    )
    with pytest.raises(ValueError, match="snapshot pin does not match"):
        factory.open(forged)


def test_positive_range_ontology_and_out_of_grant_boundaries(world):
    store, _, captured, mappers = world
    factory = GestaltReadSessionFactory(store)
    scope = _range_scope(world)

    def run(scope):
        with factory.open(scope) as session:
            return GestaltPointReasoningSession(
                session.reader,
                GraphOntologyContextProvider(),
                frozen_reads={captured.revision.revision_id: captured.data},
            ).evaluate_range(predicate="onto:employs")

    full = run(scope)
    assert full.complete and len(full.inferred) == 1
    assert full.inferred[0].valid == ValidInterval(start=STORY, end=STORY + timedelta(days=1))
    restricted = scope.model_copy(
        update={
            "source_instances": tuple(
                item for item in scope.source_instances if item != mappers[-1].source_instance
            )
        }
    )
    result = run(restricted)
    assert result.complete and result.segments == (WINDOW,) and not result.inferred


@pytest.mark.parametrize("limit", ["max_versions", "max_segments", "max_membership_checks"])
def test_range_admission_limits_are_explicit(world, limit):
    store, *_ = world
    with (
        GestaltReadSessionFactory(store).open(_range_scope(world)) as session,
        pytest.raises(ReasoningLimitExceeded, match=limit),
    ):
        _segments(session.reader, **{limit: 1})
