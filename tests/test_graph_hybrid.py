from dataclasses import replace

import pytest

from synirmos.core.budgets import BudgetExceeded, BudgetLedger
from synirmos.core.contracts import json_fingerprint
from synirmos.core.limits import ReadLimits
from synirmos.core.models import Budgets
from synirmos.core.ports.knowledge import ReadSessionClosedError
from synirmos.embeddings.budgeted import BudgetedEmbeddings
from synirmos.embeddings.hash import hash_embedding
from synirmos.embeddings.hybrid import IndexerConfig, VectorReference
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.retrieval.graph_hybrid import (
    DEFAULT_PROJECTION,
    GraphHybridIndexer,
    GraphHybridUnavailable,
    GraphIndexText,
)
from synirmos.storage.hybrid import HybridVectorGraphStore, StaleIndexError
from synirmos.storage.readers import GestaltReadSessionFactory
from tests.test_retrieval_policy import BODY, curated_graph
from tests.test_retrieval_policy import store as store_fixture

graph_store = store_fixture


class HashModel:
    def __init__(self):
        self.documents = []
        self.queries = []

    def embed_documents(self, texts):
        self.documents.extend(texts)
        return [list(hash_embedding(text)) for text in texts]

    def embed_query(self, text):
        self.queries.append(text)
        return list(hash_embedding(text))


def _indexer(model, projection=None):
    spec = (
        DEFAULT_PROJECTION
        if projection is None
        else DEFAULT_PROJECTION.model_copy(update={"implementation": "fixture:enriched"})
    )
    config = IndexerConfig(
        provider="fixture",
        model="hash",
        model_revision="1",
        model_options_fingerprint=json_fingerprint({}),
        dimension=32,
        projection=spec,
    )
    assert IndexerConfig.model_validate_json(config.model_dump_json()) == config
    return GraphHybridIndexer(config, LanceDBHybridIndex, model, projection)


def test_pinned_graph_roundtrip_returns_native_records_and_evidence(graph_store, tmp_path):
    pytest.importorskip("lancedb")
    _, _, scope = curated_graph(graph_store)
    ledger, model = BudgetLedger(Budgets(max_llm_requests=2)), HashModel()
    indexer = _indexer(model)
    owner = HybridVectorGraphStore(graph_store, tmp_path, indexer)
    descriptor = owner.build(scope, ledger)
    identity = descriptor.identity
    key = identity.generation_id
    assert identity.scope_fingerprint == scope.fingerprint
    assert identity.configuration == indexer.config
    assert type(descriptor).model_validate_json(descriptor.model_dump_json()) == descriptor
    assert owner.build(scope, ledger) == descriptor and ledger.llm_requests == 1
    exact_fixture_query = "ada works for acme\nonto:works_for"
    hits = owner.search(
        scope, key, exact_fixture_query, ledger=ledger, mode="vector", kind="relation", top_k=1
    )
    assert len(hits) == 1 and hits[0].record.relationship_id == "works"
    assert hits[0].score == pytest.approx(1.0)
    evidence = hits[0].evidence[0]
    assert evidence.evidence_id == "ev"
    assert evidence.span.extract(BODY) == BODY
    assert evidence.properties.to_dict()["quote"].encode() == BODY
    ref = VectorReference.model_validate_json(hits[0].reference.model_dump_json())
    assert owner.resolve(scope, ref, ledger=ledger) == hits[0].record
    with pytest.raises(KeyError):
        owner.resolve(scope, ref.model_copy(update={"item_id": "missing"}), ledger=ledger)
    assert ledger.text_bytes == sum(len(text.encode()) for text in model.documents + model.queries)
    with pytest.raises(BudgetExceeded, match="llm_requests"):
        owner.search(scope, key, "Ada", ledger=ledger)
    assert (
        owner.search(
            scope,
            key,
            "ada",
            ledger=ledger,
            mode="lexical",
            kind="entity",
            metadata_filter=lambda m: m["graph_id"] == "ada",
        )[0].record.entity_id
        == "ada"
    )

    factory = GestaltReadSessionFactory(graph_store)
    new_release_pin = factory.pin(
        point=scope.snapshot.point,
        graph_profile_fingerprint=scope.snapshot.graph_profile_fingerprint,
        through_commit=scope.snapshot.commit_horizon,
        ontology_release="next",
    )
    for changed in (
        scope.model_copy(update={"limits": ReadLimits(max_results=scope.limits.max_results + 1)}),
        scope.model_copy(update={"snapshot": new_release_pin}),
    ):
        with pytest.raises(StaleIndexError, match="scope or recipe"):
            owner.search(changed, key, "ada", ledger=ledger)
    changed_indexer = replace(
        indexer, config=indexer.config.model_copy(update={"model_revision": "2"})
    )
    with pytest.raises(StaleIndexError, match="scope or recipe"):
        HybridVectorGraphStore(graph_store, tmp_path, changed_indexer).resolve(
            scope, ref, ledger=ledger
        )
    assert model.queries == [exact_fixture_query]
    owner.retire(key)
    assert (tmp_path / key.removeprefix("sha256:")).is_dir()
    restarted = HybridVectorGraphStore(graph_store, tmp_path, indexer)
    restarted.retire(key)
    with pytest.raises(StaleIndexError, match="retired"):
        restarted.resolve(scope, ref, ledger=ledger)
    with pytest.raises(StaleIndexError, match="retired"):
        restarted.build(scope, ledger)


def test_incomplete_graph_admission_precedes_sidecar_and_model(graph_store, tmp_path):
    _, _, scope = curated_graph(graph_store)
    model = HashModel()
    ledger = BudgetLedger(Budgets())
    root = tmp_path / "must-not-exist"
    owner = HybridVectorGraphStore(graph_store, root, _indexer(model))
    # Relationship groups require 4 records (2 endpoints + edge + evidence), so max_results=2
    # cannot admit the full graph even across bounded pages.
    constrained = scope.model_copy(update={"limits": ReadLimits(max_results=2)})
    with pytest.raises(GraphHybridUnavailable) as failure:
        owner.build(constrained, ledger)
    assert failure.value.gaps and failure.value.usage.results >= 2
    assert not model.documents and not root.exists()


def test_candidates_rank_without_graph_projection(graph_store, tmp_path, monkeypatch):
    pytest.importorskip("lancedb")
    _, _, scope = curated_graph(graph_store)
    model, ledger = HashModel(), BudgetLedger(Budgets())
    owner = HybridVectorGraphStore(graph_store, tmp_path, _indexer(model))
    key = owner.build(scope, ledger).generation_id

    def forbidden(*args):
        pytest.fail("candidate ranking must not re-admit the graph")

    monkeypatch.setattr(GraphHybridIndexer, "prepare", forbidden)
    with owner.open_candidates(scope, key, ledger=ledger) as candidates:
        (hit,) = candidates.search("Ada", kind="chunk", mode="lexical")
        assert hit.record_id == "chunk" and hit.version_id
        assert hit.reference.generation_id == key and hit.lexical_rank == 1
        assert not candidates.search("Ada", metadata_filter=lambda _: False)
        (mention,) = candidates.outgoing(("chunk",), ("MENTIONS",), fanout=1)
        assert (mention.relationship_id, mention.target_id) == ("mention", "ada")
        assert not model.queries
    with pytest.raises(ReadSessionClosedError):
        candidates.search("Ada")
    changed = scope.model_copy(update={"limits": ReadLimits(max_results=5)})
    with (
        pytest.raises(StaleIndexError, match="scope or recipe"),
        owner.open_candidates(changed, key, ledger=ledger),
    ):
        pytest.fail("changed grant admitted")
    owner.retire(key)
    with (
        pytest.raises(StaleIndexError, match="retired"),
        owner.open_candidates(scope, key, ledger=ledger),
    ):
        pytest.fail("retired index admitted")


def test_embedding_budget_is_atomic_across_bytes_and_estimated_tokens():
    model = HashModel()
    ledger = BudgetLedger(Budgets(max_llm_input_tokens=2, max_text_bytes=1024))
    wrapped = BudgetedEmbeddings(model, ledger)
    assert wrapped.embed_documents([]) == []
    with pytest.raises(BudgetExceeded, match="text_bytes"):
        wrapped.embed_query("é" * 513)
    with pytest.raises(BudgetExceeded, match="llm_input_tokens"):
        wrapped.embed_documents(["ééééé"])
    assert ledger.text_bytes == ledger.llm_requests == 0
    assert not model.queries and not model.documents
    wrapped.embed_documents(["é", "abc"])
    assert ledger.text_bytes == 5 and ledger.llm_input_tokens == ledger.estimated_input_tokens == 2
    assert ledger.llm_requests == 1 and ledger.llm_output_tokens == 0


def test_bad_costs_cannot_refund_shared_embedding_budget():
    ledger = BudgetLedger(Budgets())
    for size, tokens in ((-1, 1), (1, 0), (True, 1), (1, 0.5)):
        with pytest.raises(ValueError, match="embedding costs"):
            ledger.reserve_embedding(text_bytes=size, input_estimate=tokens)
    assert ledger.text_bytes == ledger.llm_requests == 0


def test_graph_connected_text_can_enrich_each_channel_independently(graph_store, tmp_path):
    pytest.importorskip("lancedb")
    _, _, scope = curated_graph(graph_store)
    model = HashModel()
    ledger = BudgetLedger(Budgets())

    def enrich(context, record, text):
        if getattr(record, "entity_id", None) != "chunk":
            return GraphIndexText(text)
        neighbors = {
            r.target_id
            for r in context.relationships
            if r.predicate_id == "MENTIONS" and r.source_id == record.entity_id
        }
        names = sorted(
            e.properties.to_dict()["name"] for e in context.entities if e.entity_id in neighbors
        )
        return GraphIndexText(
            f"{text}\nconnections {' '.join(names)}", f"mentioned {' '.join(names)}"
        )

    owner = HybridVectorGraphStore(graph_store, tmp_path, _indexer(model, enrich))
    key = owner.build(scope, ledger).identity.generation_id
    assert "mentioned ada" in model.documents
    hits = owner.search(scope, key, "connections", ledger=ledger, kind="chunk", mode="lexical")
    assert [hit.record.entity_id for hit in hits] == ["chunk"]
    assert not owner.search(scope, key, "mentioned", ledger=ledger, kind="chunk", mode="lexical")
    with pytest.raises(StaleIndexError, match="scope or recipe"):
        HybridVectorGraphStore(graph_store, tmp_path, _indexer(model)).search(
            scope, key, "connections", ledger=ledger
        )


def test_bounded_same_pin_paging_matches_single_page_items_links_and_citations(
    graph_store, tmp_path, monkeypatch
):
    pytest.importorskip("lancedb")
    _, _, full_scope = curated_graph(graph_store)
    paged_scope = full_scope.model_copy(update={"limits": ReadLimits(max_results=4)})
    indexer = _indexer(HashModel())
    factory = GestaltReadSessionFactory(graph_store)

    with factory.open(full_scope) as full_session:
        full_prepared = indexer.prepare(full_session.reader)

    native_passes: dict[str, int] = {"node": 0, "edge": 0}
    with factory.open(paged_scope) as paged_session:
        reader = paged_session.reader
        orig_nodes = reader._view.iter_node_versions
        orig_edges = reader._view.iter_edge_versions

        def count_nodes(*args, **kwargs):
            native_passes["node"] += 1
            return orig_nodes(*args, **kwargs)

        def count_edges(*args, **kwargs):
            native_passes["edge"] += 1
            return orig_edges(*args, **kwargs)

        monkeypatch.setattr(reader._view, "iter_node_versions", count_nodes)
        monkeypatch.setattr(reader._view, "iter_edge_versions", count_edges)

        # Confirm the low cap actually splits the read across multiple pages in one native pass.
        from synirmos.core.context import ContextRequest
        from synirmos.retrieval.graph_hybrid import _PROJECTION

        req = ContextRequest(subject_id=_PROJECTION, scope=paged_scope)
        pages = []
        while True:
            page = reader.read(req)
            pages.append(page)
            if page.continuation is None:
                break
            req = req.model_copy(update={"continuation": page.continuation})
        assert len(pages) > 1
        assert all(p.usage.results <= 4 for p in pages)
        assert native_passes == {"node": 1, "edge": 1}
        assert reader._active_pages is None

        native_passes["node"] = 0
        native_passes["edge"] = 0
        paged_prepared = indexer.prepare(reader)
        assert native_passes == {"node": 1, "edge": 1}
        assert reader._active_pages is None

    # Exact item, record, and evidence parity despite repeated endpoints/evidence across pages.
    assert paged_prepared.projected == full_prepared.projected
    assert paged_prepared.evidence == full_prepared.evidence
    assert paged_prepared.identity.scope_fingerprint == paged_scope.fingerprint

    # Build both indexes and verify identical links, search hits, citations, and idempotent rebuild.
    full_owner = HybridVectorGraphStore(graph_store, tmp_path / "full", _indexer(HashModel()))
    paged_model = HashModel()
    paged_owner = HybridVectorGraphStore(graph_store, tmp_path / "paged", _indexer(paged_model))
    full_ledger, paged_ledger = BudgetLedger(Budgets()), BudgetLedger(Budgets())
    full_desc = full_owner.build(full_scope, full_ledger)
    paged_desc = paged_owner.build(paged_scope, paged_ledger)
    # Rebuilding the same paged scope reuses the exact sealed generation with zero extra embeds.
    embeds_after_first = len(paged_model.documents)
    assert paged_owner.build(paged_scope, paged_ledger) == paged_desc
    assert len(paged_model.documents) == embeds_after_first

    with (
        full_owner.open_candidates(full_scope, full_desc.generation_id, ledger=full_ledger) as fc,
        paged_owner.open_candidates(
            paged_scope, paged_desc.generation_id, ledger=paged_ledger
        ) as pc,
    ):
        assert pc.outgoing(("ada", "chunk"), None, fanout=10) == fc.outgoing(
            ("ada", "chunk"), None, fanout=10
        )
        assert pc.incoming(("ada", "acme"), None, fanout=10) == fc.incoming(
            ("ada", "acme"), None, fanout=10
        )

    query = "ada works for acme"
    full_hits = full_owner.search(
        full_scope, full_desc.generation_id, query, ledger=full_ledger, mode="hybrid", top_k=5
    )
    paged_hits = paged_owner.search(
        paged_scope, paged_desc.generation_id, query, ledger=paged_ledger, mode="hybrid", top_k=5
    )
    assert [(h.record, h.evidence) for h in paged_hits] == [
        (h.record, h.evidence) for h in full_hits
    ]


def test_bounded_paging_continuation_fallback_and_fail_closed_guards(graph_store):
    _, _, full_scope = curated_graph(graph_store)
    paged_scope = full_scope.model_copy(update={"limits": ReadLimits(max_results=4)})
    indexer = _indexer(HashModel())
    factory = GestaltReadSessionFactory(graph_store)

    class _ReadOnlyWrapper:
        """Generic KnowledgeReader without iter_pages (exercises continuation fallback)."""

        def __init__(self, inner):
            self._inner = inner
            self.calls = 0

        @property
        def scope(self):
            return self._inner.scope

        @property
        def capabilities(self):
            return self._inner.capabilities

        def read(self, request):
            self.calls += 1
            return self._inner.read(request)

    with factory.open(paged_scope) as session:
        streamed = indexer.prepare(session.reader)
        wrapper = _ReadOnlyWrapper(session.reader)
        followed = indexer.prepare(wrapper)
        assert wrapper.calls > 1
        assert followed.identity == streamed.identity
        assert followed.projected == streamed.projected

        # Custom text_projection requires a single complete ContextResult and fails closed.
        custom = _indexer(HashModel(), lambda _ctx, _rec, text: GraphIndexText(text))
        with pytest.raises(GraphHybridUnavailable):
            custom.prepare(session.reader)

    # A reader repeating a continuation token must fail closed (no infinite loop).
    class _LoopingReader:
        def __init__(self, inner):
            self._inner = inner
            self._first = None

        @property
        def scope(self):
            return self._inner.scope

        @property
        def capabilities(self):
            return self._inner.capabilities

        def read(self, request):
            if self._first is None:
                self._first = self._inner.read(request)
                assert self._first.status == "truncated" and self._first.continuation
                return self._first
            return self._first.model_copy(update={"request": request})

    with factory.open(paged_scope) as session:
        with pytest.raises(GraphHybridUnavailable):
            indexer.prepare(_LoopingReader(session.reader))

    # A reader yielding conflicting payloads for the same entity across pages must fail closed.
    class _ConflictingReader:
        def __init__(self, inner):
            self._inner = inner
            self._first_entity_ids: set[str] = set()

        @property
        def scope(self):
            return self._inner.scope

        @property
        def capabilities(self):
            return self._inner.capabilities

        def read(self, request):
            page = self._inner.read(request)
            if request.continuation is None:
                self._first_entity_ids = {e.entity_id for e in page.entities}
                return page
            if page.entities and any(e.entity_id in self._first_entity_ids for e in page.entities):
                mutated = tuple(
                    e.model_copy(update={"version_id": "tampered-version"})
                    if e.entity_id in self._first_entity_ids
                    else e
                    for e in page.entities
                )
                return page.model_copy(update={"entities": mutated})
            return page

    with factory.open(paged_scope) as session:
        with pytest.raises(ValueError, match="conflicting entity payload"):
            indexer.prepare(_ConflictingReader(session.reader))
