from dataclasses import replace

import pytest

from synirmos.core.budgets import BudgetExceeded, BudgetLedger
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus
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
        scope.model_copy(update={"authorization_fingerprint": json_fingerprint("new grant")}),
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


def test_incomplete_or_unapproved_graph_admission_precedes_sidecar_and_model(graph_store, tmp_path):
    _, _, scope = curated_graph(graph_store)
    model = HashModel()
    ledger = BudgetLedger(Budgets())
    root = tmp_path / "must-not-exist"
    owner = HybridVectorGraphStore(graph_store, root, _indexer(model))
    constrained = scope.model_copy(update={"limits": ReadLimits(max_results=2)})
    with pytest.raises(GraphHybridUnavailable) as failure:
        owner.build(constrained, ledger)
    assert failure.value.gaps and failure.value.usage.results == 2
    unauthorized = scope.model_copy(update={"approvals": (ApprovalStatus.PROPOSED,)})
    with pytest.raises(ValueError, match="approved-only"):
        owner.build(unauthorized, ledger)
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
    changed = scope.model_copy(update={"authorization_fingerprint": json_fingerprint("different")})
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
