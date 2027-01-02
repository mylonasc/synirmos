"""Dependency-closed context paging, scoped evidence and exact receipt identity."""

import pytest

from synirmos.context.providers import GraphContextProvider, InMemoryContextProvider
from synirmos.core.context import ContextRequest, EvidenceRecord, KnowledgeQuery
from synirmos.core.documents import ContentReference, SourceSpan
from synirmos.core.graph import GraphWriteBatch, Properties
from synirmos.core.limits import ReadLimitError, ReadLimits, UnsupportedReadError
from synirmos.core.temporal import ReadPoint
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.evidence import EvidenceMapper, evidence_from_entity
from synirmos.storage.readers import GestaltReadSessionFactory
from tests.test_context import (
    EARLIER,
    LATER,
    NOW,
    edge,
    edge_write_for,
    grant,
    record,
    visibility,
    write_for,
)
from tests.test_read_sessions import graph as graph_fixture

graph = graph_fixture


def evidence(evidence_id="ev", **updates):
    span = SourceSpan(
        revision_id="revision:1",
        content=ContentReference.from_bytes(b"Ada met Bob"),
        start=0,
        end=11,
    )
    return EvidenceRecord(
        evidence_id=evidence_id,
        version_id="ev:1",
        visibility=visibility(),
        properties=Properties({"quote": "Ada met Bob"}),
        span=span,
    ).model_copy(update=updates)


def publish_evidence(store, value):
    mapper = EvidenceMapper()
    writer = store.writer(profile=mapper.profile)
    result = writer.write(
        GraphWriteBatch(
            context=mapper.context(run_id=store.run_id, operation_id=value.version_id),
            entities=(mapper.project(value),),
        )
    )
    store.prepare_reads()
    return result


def request(scope=None, continuation=None):
    return ContextRequest(subject_id="q", scope=scope or grant(), continuation=continuation)


def test_entity_plus_evidence_is_one_atomic_page_and_receipt():
    entity = record("a", visibility()).model_copy(update={"evidence_ids": ("ev",)})
    ev = evidence()
    provider = InMemoryContextProvider(entities=(entity,), evidence=(ev,))
    result = provider.select(request())
    assert result.entities == (entity,) and result.evidence == (ev,)
    assert result.status == "complete" and result.usage.results == 2
    assert result.exposure().evidence_versions[0].record_id == "ev"
    assert result.usage.read_bytes is None
    with pytest.raises(ReadLimitError, match="dependency-closed") as failure:
        provider.select(request(grant(limits=ReadLimits(max_results=1))))
    assert failure.value.usage.results == 0
    assert failure.value.usage.candidates == 2


def test_final_page_delivers_only_remaining_primary_group():
    provider = InMemoryContextProvider(
        entities=(record("a", visibility()), record("b", visibility()))
    )
    scope = grant(limits=ReadLimits(max_results=1))
    first = provider.select(request(scope))
    second = provider.select(request(scope, first.continuation))
    assert [e.entity_id for e in first.entities] == ["a"]
    assert [e.entity_id for e in second.entities] == ["b"]
    assert second.status == "complete" and second.continuation is None


def test_relationship_page_redelivers_endpoints_and_shared_evidence_without_duplicates():
    entities = tuple(
        record(k, visibility()).model_copy(update={"evidence_ids": ("ev",)}) for k in "abc"
    )
    link = edge("a", "b", visibility()).model_copy(update={"evidence_ids": ("ev",)})
    provider = InMemoryContextProvider(
        entities=entities, relationships=(link,), evidence=(evidence(),)
    )
    scope = grant(limits=ReadLimits(max_results=4))
    first = provider.select(request(scope))
    assert [e.entity_id for e in first.entities] == ["a", "b", "c"]
    assert not first.relationships and first.continuation
    second = provider.select(request(scope, first.continuation))
    assert [e.entity_id for e in second.entities] == ["a", "b"]
    assert second.relationships == (link,) and len(second.evidence) == 1
    assert second.status == "complete" and second.usage.results == 4
    assert len(second.exposure().evidence_versions) == 1


@pytest.mark.parametrize("unavailable", [None, visibility(observed=LATER)])
def test_unavailable_evidence_removes_endpoint_and_edges_with_explicit_gap(unavailable):
    a = record("a", visibility()).model_copy(update={"evidence_ids": ("ev",)})
    b = record("b", visibility())
    ev = () if unavailable is None else (evidence(visibility=unavailable),)
    result = InMemoryContextProvider(
        entities=(a, b), relationships=(edge("a", "b", visibility()),), evidence=ev
    ).select(request())
    assert [e.entity_id for e in result.entities] == ["b"]
    assert result.relationships == result.evidence == ()
    assert result.status == "truncated" and result.gaps[0].code == "context-evidence-unavailable"
    assert result.continuation is None


def test_temporal_winner_is_selected_before_text_filter_and_evidence_closure():
    old = record("a", visibility(valid=EARLIER, observed=EARLIER), {"title": "old"}, "old")
    new = record("a", visibility(), {"title": "new"}, "new")
    provider = InMemoryContextProvider(entities=(old, new, new))
    assert provider.select(request()).entities == (new,)
    assert (
        provider.select(request().model_copy(update={"query": KnowledgeQuery(text="old")})).entities
        == ()
    )
    old_scope = grant(point=ReadPoint(valid_time=EARLIER, info_horizon=EARLIER))
    assert provider.select(request(old_scope)).entities == (old,)
    with pytest.raises(ValueError, match="ambiguous equal-time"):
        InMemoryContextProvider(
            entities=(new, new.model_copy(update={"version_id": "other"}))
        ).select(request())


def test_temporal_relationship_and_evidence_have_one_winner():
    a, b = record("a", visibility()), record("b", visibility())
    old_link = edge("a", "b", visibility(valid=EARLIER, observed=EARLIER), version="old")
    new_link = edge("a", "b", visibility(), version="new").model_copy(
        update={"evidence_ids": ("ev",)}
    )
    old_ev = evidence(visibility=visibility(valid=EARLIER, observed=EARLIER), version_id="ev:old")
    ev = evidence()
    result = InMemoryContextProvider(
        entities=(a, b), relationships=(old_link, new_link), evidence=(old_ev, ev)
    ).select(request())
    assert result.relationships == (new_link,) and result.evidence == (ev,)


@pytest.mark.parametrize("offset", ["0", "2", "99999", "9" * 100, "-1"])
def test_cursor_offsets_are_validated_against_selection(offset):
    provider = InMemoryContextProvider(
        entities=(record("a", visibility()), record("b", visibility()))
    )
    scope = grant(limits=ReadLimits(max_results=1))
    first = provider.select(request(scope))
    base = first.continuation.rpartition(":")[0]
    with pytest.raises(ValueError, match="Continuation"):
        provider.select(request(scope, f"{base}:{offset}"))


def test_cursor_binds_full_payload_even_when_version_ids_are_reused():
    a, b = record("a", visibility()), record("b", visibility())
    provider = InMemoryContextProvider(entities=(a, b))
    scope = grant(limits=ReadLimits(max_results=1))
    first = provider.select(request(scope))
    changed = InMemoryContextProvider(
        entities=(a, b.model_copy(update={"properties": Properties({"title": "changed"})}))
    )
    assert provider.artifact != changed.artifact
    with pytest.raises(ValueError, match="Continuation"):
        changed.select(request(scope, first.continuation))


@pytest.mark.parametrize("limits", [ReadLimits(max_candidates=0), ReadLimits(max_read_bytes=0)])
def test_inmemory_admits_known_corpus_before_selecting(monkeypatch, limits):
    import synirmos.context.providers as providers

    provider = InMemoryContextProvider(entities=(record("a", visibility()),))

    def forbidden(*args):
        pytest.fail("selected before corpus admission")

    monkeypatch.setattr(providers, "_matching_entities", forbidden)
    with pytest.raises((ReadLimitError, UnsupportedReadError)) as failure:
        provider.select(request(grant(limits=limits)))
    if isinstance(failure.value, ReadLimitError):
        assert failure.value.usage.candidates == failure.value.usage.read_bytes == 0


def test_graph_loads_evidence_at_same_pin_with_source_span_and_idempotent_mapping(graph):
    store, publish = graph
    ev = evidence()
    publish_evidence(store, ev)
    publish_evidence(store, ev)
    entity = write_for(record("a", visibility())).model_copy(update={"evidence_ids": ("ev",)})
    publish(entity)
    scope = grant(store=store)
    with GestaltReadSessionFactory(store).open(scope) as session:
        result = session.reader.read(request(scope))
        assert [e.entity_id for e in result.entities] == ["a"]
        assert len(result.evidence) == 1 and result.evidence[0].span == ev.span
        assert result.evidence[0].properties == ev.properties
        assert result.evidence[0].version_id != ev.version_id  # authenticated native version
        assert result.status == "complete"
        assert result.exposure().evidence_versions[0].record_id == "ev"


def test_graph_evidence_scope_horizon_and_missing_endpoint_closure(graph):
    store, publish = graph
    a = write_for(record("a", visibility())).model_copy(update={"evidence_ids": ("ev",)})
    publish(a, write_for(record("b", visibility())), edge_write_for(edge("a", "b", visibility())))
    before = grant(store=store)
    publish_evidence(store, evidence(visibility=visibility(observed=LATER)))
    for scope in (before, grant(store=store)):
        with GestaltReadSessionFactory(store).open(scope) as session:
            result = session.reader.read(request(scope))
            assert [e.entity_id for e in result.entities] == ["b"]
            assert result.relationships == () and result.gaps
    scope = grant(store=store, point=ReadPoint(valid_time=NOW, info_horizon=LATER))
    with GestaltReadSessionFactory(store).open(scope) as session:
        assert len(session.reader.read(request(scope)).relationships) == 1


def test_evidence_wrong_mapping_fails_explicitly(graph):
    store, publish = graph
    publish(
        write_for(record("ev", visibility())),
        write_for(record("a", visibility())).model_copy(update={"evidence_ids": ("ev",)}),
    )
    scope = grant(store=store)
    with GestaltReadSessionFactory(store).open(scope) as session:
        with pytest.raises(ReadIntegrityError, match="mapping"):
            session.reader.read(request(scope))
    bad = record("ev", visibility()).model_copy(
        update={
            "labels": ("Evidence",),
            "properties": Properties({"evidence_properties": {}, "source_span": {}}),
        }
    )
    with pytest.raises(ReadIntegrityError, match="payload"):
        evidence_from_entity(bad)


def test_graph_provider_receipts_and_cursors_bind_selector_and_reader(graph):
    store, publish = graph
    publish(write_for(record("a", visibility())), write_for(record("b", visibility())))
    scope = grant(store=store, limits=ReadLimits(max_results=1))
    one, two = GraphContextProvider(description="one"), GraphContextProvider(description="two")
    with GestaltReadSessionFactory(store).open(scope) as session:
        first = one.select(request(scope), reader=session.reader)
        other = two.select(request(scope), reader=session.reader)
        assert first.entities == other.entities
        assert first.fingerprint != other.fingerprint
        assert first.exposure().context_fingerprint != other.exposure().context_fingerprint
        assert (
            first.provider.fingerprint != session.reader.read(request(scope)).provider.fingerprint
        )
        second = one.select(request(scope, first.continuation), reader=session.reader)
        assert [e.entity_id for e in second.entities] == ["b"] and second.status == "complete"
        with pytest.raises(ValueError, match="selection provider"):
            two.select(request(scope, first.continuation), reader=session.reader)


@pytest.mark.parametrize(
    "hidden", [visibility(observed=LATER), visibility(valid=LATER, observed=LATER)]
)
def test_graph_evidence_isolation_has_no_dangling_endpoints(graph, hidden):
    store, publish = graph
    publish_evidence(store, evidence(visibility=hidden))
    publish(
        write_for(record("a", visibility())).model_copy(update={"evidence_ids": ("ev",)}),
        write_for(record("b", visibility())),
        edge_write_for(edge("a", "b", visibility())),
    )
    scope = grant(store=store)
    with GestaltReadSessionFactory(store).open(scope) as session:
        result = session.reader.read(request(scope))
        assert result.evidence == result.relationships == ()
        assert [e.entity_id for e in result.entities] == ["b"] and result.gaps


def test_graph_relationship_continuation_is_dependency_closed(graph):
    store, publish = graph
    publish_evidence(store, evidence())
    values = tuple(
        write_for(record(k, visibility())).model_copy(update={"evidence_ids": ("ev",)})
        for k in "abc"
    )
    link = edge_write_for(edge("a", "b", visibility())).model_copy(update={"evidence_ids": ("ev",)})
    publish(*values, link)
    scope = grant(store=store, limits=ReadLimits(max_results=4))
    with GestaltReadSessionFactory(store).open(scope) as session:
        first = session.reader.read(request(scope))
        second = session.reader.read(request(scope, first.continuation))
        assert first.continuation and not first.relationships
        assert [e.entity_id for e in second.entities] == ["a", "b"]
        assert len(second.evidence) == len(second.relationships) == 1
        assert second.status == "complete" and second.usage.results == 4


def test_byte_pagination_never_splits_an_entity_from_evidence():
    entities = tuple(
        record(k, visibility()).model_copy(update={"evidence_ids": ("ev",)}) for k in "ab"
    )
    ev = evidence()
    single = InMemoryContextProvider(entities=entities[:1], evidence=(ev,)).select(request())
    scope = grant(limits=ReadLimits(max_output_bytes=single.payload_bytes))
    provider = InMemoryContextProvider(entities=entities, evidence=(ev,))
    first = provider.select(request(scope))
    second = provider.select(request(scope, first.continuation))
    assert first.evidence == second.evidence == (ev,)
    assert len(first.entities) == len(second.entities) == 1
    assert second.status == "complete"


def test_incremental_payload_accounting_matches_canonical_result_bytes():
    from synirmos.core.context import _payload_bytes, payload_bytes_from, record_payload_bytes
    from synirmos.core.contracts import canonical_json

    entities = (
        record("a", visibility()),
        record("b", visibility(), {"μ": "ünïcode ✓", "n": 3}),
        record("c", visibility()),
    )
    relationships = (edge("a", "b", visibility()), edge("b", "c", visibility()))
    evidences = (evidence("ev1"), evidence("ev2"))
    legacy = len(
        canonical_json(
            {
                "entities": [item.model_dump(mode="json") for item in entities],
                "relationships": [item.model_dump(mode="json") for item in relationships],
                "evidence": [item.model_dump(mode="json") for item in evidences],
            }
        ).encode("utf-8")
    )
    assert _payload_bytes(entities, relationships, evidences) == legacy
    sections = {
        "entities": (len(entities), sum(map(record_payload_bytes, entities))),
        "evidence": (len(evidences), sum(map(record_payload_bytes, evidences))),
        "relationships": (len(relationships), sum(map(record_payload_bytes, relationships))),
    }
    assert payload_bytes_from(sections) == legacy
    empty = {"entities": (0, 0), "evidence": (0, 0), "relationships": (0, 0)}
    assert _payload_bytes((), (), ()) == 0 == payload_bytes_from(empty)
    # Accumulation prefixes used by _fit_groups match the same prefix results.
    for count in range(len(entities) + 1):
        prefix = entities[:count]
        accumulated = dict(empty, entities=(count, sum(map(record_payload_bytes, prefix))))
        assert payload_bytes_from(accumulated) == _payload_bytes(prefix, (), ())


def test_lazy_prepared_pages_base_and_model_copy_cache_invalidation(monkeypatch):
    from synirmos.core import paging as paging_mod
    from synirmos.core.contracts import ArtifactSpec, json_fingerprint

    provider = ArtifactSpec(
        implementation="test:provider",
        implementation_version="1",
        config_fingerprint=json_fingerprint("cfg"),
    )
    ent = record("a", visibility())
    digest_calls = 0
    orig_digest = paging_mod._selection_digest

    def counting_digest(*args, **kwargs):
        nonlocal digest_calls
        digest_calls += 1
        return orig_digest(*args, **kwargs)

    monkeypatch.setattr(paging_mod, "_selection_digest", counting_digest)
    req = request()
    prepared = paging_mod.prepare_pages(req, provider, (ent,), (), (), None)
    page = prepared.page(req)
    assert page.status == "complete" and page.continuation is None
    assert digest_calls == 0

    # Accessing .base computes selection digest lazily and caches it.
    base = prepared.base
    assert digest_calls == 1
    assert prepared.base == base and digest_calls == 1

    # model_copy(update=...) invalidates cached canonical_bytes and fingerprint.
    orig_bytes = ent.canonical_bytes
    updated = ent.model_copy(update={"version_id": "v2"})
    assert updated.canonical_bytes != orig_bytes
    orig_fp = provider.fingerprint
    updated_provider = provider.model_copy(update={"implementation_version": "2"})
    assert updated_provider.fingerprint != orig_fp
