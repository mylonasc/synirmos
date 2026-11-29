import pytest

from synirmos.core.budgets import BudgetExceeded, BudgetLedger
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus
from synirmos.core.limits import ReadLimits
from synirmos.core.models import Budgets
from synirmos.core.ports.knowledge import ReadSessionClosedError
from synirmos.embeddings.budgeted import BudgetedEmbeddings
from synirmos.embeddings.hash import hash_embedding
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.retrieval.graph_hybrid import (
    GraphHybridUnavailable,
    GraphIndexText,
    build_graph_hybrid_index,
    search_graph_hybrid_index,
)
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


def _options(ledger, model):
    return dict(
        backend=LanceDBHybridIndex,
        embedder=model,
        embedding_fingerprint=json_fingerprint("hash-v1"),
        dimension=32,
        ledger=ledger,
    )


def test_pinned_graph_roundtrip_returns_native_records_and_evidence(graph_store, tmp_path):
    pytest.importorskip("lancedb")
    _, _, scope = curated_graph(graph_store)
    factory = GestaltReadSessionFactory(graph_store)
    path = tmp_path / "generation"
    ledger, model = BudgetLedger(Budgets(max_llm_requests=2)), HashModel()
    options = _options(ledger, model)
    with factory.open(scope) as session:
        identity = build_graph_hybrid_index(path, reader=session.reader, **options)
        assert identity.scope_fingerprint == scope.fingerprint
        exact_fixture_query = "ada\nonto:works_for\nacme"
        hits = search_graph_hybrid_index(
            path,
            exact_fixture_query,
            reader=session.reader,
            mode="vector",
            kind="relation",
            top_k=1,
            **options,
        )
        assert len(hits) == 1 and hits[0].record.relationship_id == "works"
        assert hits[0].score == pytest.approx(1.0)
        evidence = hits[0].evidence[0]
        assert evidence.evidence_id == "ev"
        assert evidence.span.extract(BODY) == BODY
        assert evidence.properties.to_dict()["quote"].encode() == BODY
        assert exact_fixture_query in model.documents
        assert ledger.text_bytes == sum(
            len(text.encode()) for text in model.documents + model.queries
        )
        with pytest.raises(BudgetExceeded, match="llm_requests"):
            search_graph_hybrid_index(path, "Ada", reader=session.reader, **options)
        assert model.queries == [exact_fixture_query]
        assert (
            search_graph_hybrid_index(
                path,
                "ada",
                reader=session.reader,
                mode="lexical",
                kind="entity",
                metadata_filter=lambda m: m["graph_id"] == "ada",
                **options,
            )[0].record.entity_id
            == "ada"
        )
        reader = session.reader
    with pytest.raises(ReadSessionClosedError):
        search_graph_hybrid_index(path, "ada", reader=reader, **options)

    # The graph data may be unchanged, but a different ontology selection or grant
    # must not silently reuse generation A or send a new query to its provider.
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
        with factory.open(changed) as session, pytest.raises(ValueError, match="identity mismatch"):
            search_graph_hybrid_index(path, "ada", reader=session.reader, **options)
    assert model.queries == [exact_fixture_query]


def test_incomplete_or_unapproved_graph_admission_precedes_sidecar_and_model(graph_store, tmp_path):
    _, _, scope = curated_graph(graph_store)
    factory = GestaltReadSessionFactory(graph_store)
    model = HashModel()
    options = _options(BudgetLedger(Budgets()), model)
    path = tmp_path / "must-not-exist"
    constrained = scope.model_copy(update={"limits": ReadLimits(max_results=2)})
    with factory.open(constrained) as session, pytest.raises(GraphHybridUnavailable) as failure:
        build_graph_hybrid_index(path, reader=session.reader, **options)
    assert failure.value.gaps and failure.value.usage.results == 2
    unauthorized = scope.model_copy(update={"approvals": (ApprovalStatus.PROPOSED,)})
    with factory.open(unauthorized) as session, pytest.raises(ValueError, match="approved-only"):
        build_graph_hybrid_index(path, reader=session.reader, **options)
    assert not model.documents and not path.exists()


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
    options = _options(BudgetLedger(Budgets()), model)
    path = tmp_path / "enriched"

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

    with GestaltReadSessionFactory(graph_store).open(scope) as session:
        build_graph_hybrid_index(path, reader=session.reader, text_projection=enrich, **options)
        assert "mentioned ada" in model.documents
        hits = search_graph_hybrid_index(
            path,
            "connections",
            reader=session.reader,
            text_projection=enrich,
            kind="chunk",
            mode="lexical",
            **options,
        )
        assert [hit.record.entity_id for hit in hits] == ["chunk"]
        assert not search_graph_hybrid_index(
            path,
            "mentioned",
            reader=session.reader,
            text_projection=enrich,
            kind="chunk",
            mode="lexical",
            **options,
        )
        with pytest.raises(ValueError, match="identity mismatch"):
            search_graph_hybrid_index(path, "connections", reader=session.reader, **options)
