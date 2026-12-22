"""Same-session pinned-policy reuse: no cross-pin sharing, integrity intact (#88)."""

from datetime import timedelta

import pytest

from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.ports.knowledge import ReadSessionClosedError
from synirmos.core.temporal import ReadPoint, ValidInterval
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import TextParser
from synirmos.sources.text_document import capture_text
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.readers import GestaltReadSessionFactory
from tests.test_publication import NOW, TIMING, WORKS, _scope, publish_corpus

STORY = NOW - timedelta(days=30)
REVIEW = NOW + timedelta(days=1)


@pytest.fixture
def world(tmp_path):
    for store, receipt, *_, captured, writers, mappers in publish_corpus(
        tmp_path,
        valid_interval=ValidInterval(start=STORY, end=STORY + timedelta(days=1)),
        review_at=REVIEW,
        with_inverse=True,
    ):
        yield store, receipt, captured, writers, mappers


def _pin(world, *, known=REVIEW, through=None):
    store, _receipt, _captured, _writers, mappers = world
    return _scope(
        store,
        mappers,
        point=ReadPoint(valid_time=STORY, info_horizon=known),
        ontology_release=mappers[1].release_id("v1"),
        through_commit=through,
    )


def _count_exact_reads(reader, monkeypatch):
    calls = []
    original = reader.read

    def counted(request):
        if request.subject_id == "ontology:exact-release":
            calls.append(request)
        return original(request)

    monkeypatch.setattr(reader, "read", counted)
    return calls


def test_pinned_policy_is_reused_for_the_session_that_verified_it(world, monkeypatch):
    store, _receipt, _captured, _writers, _mappers = world
    activation = _pin(world).snapshot.ontology_release
    provider = GraphOntologyContextProvider()
    with GestaltReadSessionFactory(store).open(_pin(world)) as session:
        reader = session.reader
        calls = _count_exact_reads(reader, monkeypatch)
        first = provider.select_pinned(reader=reader)
        cold = list(calls)
        assert cold
        assert reader.ontology_policy_memo == {activation: first}

        same_provider = provider.select_pinned(reader=reader)
        other_provider = GraphOntologyContextProvider()
        assert other_provider.select_pinned(reader=reader) is first
        assert same_provider is first is other_provider.select_pinned(reader=reader)
        assert calls == cold  # warm path performs no further graph reads

        wrong = GraphOntologyContextProvider(
            expected_release=first.release.model_copy(update={"version": "drift"})
        )
        with pytest.raises(ReadIntegrityError, match="expected exact release"):
            wrong.select_pinned(reader=reader)
        # Rejected consumers cannot evict or replace the authenticated policy.
        assert provider.select_pinned(reader=reader) is first
    assert reader.ontology_policy_memo == {}
    # A fresh call on the closed pin re-authenticates and fails closed.
    with pytest.raises(ReadSessionClosedError):
        provider.select_pinned(reader=reader)


def test_reuse_never_crosses_a_pin_or_session(world, monkeypatch):
    store, _receipt, _captured, _writers, _mappers = world
    factory = GestaltReadSessionFactory(store)
    provider = GraphOntologyContextProvider()
    with factory.open(_pin(world, known=NOW)) as early:
        early_reader = early.reader
        early_calls = _count_exact_reads(early_reader, monkeypatch)
        early_policy = provider.select_pinned(reader=early_reader)
        assert early_calls and early_reader.ontology_policy_memo
        with factory.open(_pin(world)) as late:
            late_reader = late.reader
            late_calls = _count_exact_reads(late_reader, monkeypatch)
            late_policy = provider.select_pinned(reader=late_reader)
            # The early session's warm cache never serves a different pin:
            # the late reader pays its own (same-shaped) cold load.
            assert len(late_calls) == len(early_calls)
            assert late_policy is not early_policy
            assert late_policy.release == early_policy.release
            assert late_policy.activation_id == early_policy.activation_id
            assert provider.select_pinned(reader=late_reader) is late_policy
            assert provider.select_pinned(reader=early_reader) is early_policy
            assert len(late_calls) == len(early_calls)  # warm selects added no reads
        assert late_reader.ontology_policy_memo == {} and early_reader.ontology_policy_memo
    assert early_reader.ontology_policy_memo == {}


def test_concurrent_writes_do_not_refresh_or_stale_a_warm_policy(world, monkeypatch):
    store, _receipt, _captured, writers, mappers = world
    provider = GraphOntologyContextProvider()
    with GestaltReadSessionFactory(store).open(_pin(world)) as session:
        reader = session.reader
        first = provider.select_pinned(reader=reader)
        calls = _count_exact_reads(reader, monkeypatch)

        captured = capture_text(
            "Grace works at Initech",
            document=TextDocument(key=SourceKey(source_instance="pub:test", native_key="two")),
            timing=TIMING,
            media_type="text/plain",
        )
        parsed = TextParser().parse(captured.revision, captured.data)
        chunks = tuple(
            LangChainChunker(ChunkingSettings(chunk_characters=400)).chunk(
                captured.revision, captured.data
            )
        )
        writer = writers["document"]
        for batch in iter_write_batches(
            list(mappers[0].project(captured.revision, parsed, chunks, captured.data)),
            context=mappers[0].context(run_id="t", capture_id="two"),
            payload_size=writer.encoded_payload_bytes,
        ):
            writer.write(batch)

        assert provider.select_pinned(reader=reader) is first
        assert calls == []  # pinned reuse never reloads or refreshes from current data


def test_point_reasoning_session_loads_its_program_once(world, monkeypatch):
    store, _receipt, captured, _writers, _mappers = world
    provider = GraphOntologyContextProvider()
    original = provider.select_pinned
    loads = []

    def counted(*, reader):
        loads.append(reader)
        return original(reader=reader)

    monkeypatch.setattr(provider, "select_pinned", counted)
    with GestaltReadSessionFactory(store).open(_pin(world)) as session:
        reasoning = GestaltPointReasoningSession(
            session.reader, provider, frozen_reads={captured.revision.revision_id: captured.data}
        )
        first = reasoning.evaluate(predicate=WORKS)
        second = reasoning.evaluate()
        assert loads == [session.reader]
        assert first.program_digest == second.program_digest
        assert first.ontology_activation == second.ontology_activation
        assert second.complete and len(second.observed) >= len(first.observed)
