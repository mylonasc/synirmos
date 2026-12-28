"""Unified TBox+ABox KnowledgeSearchService, SQL endpoint adjacency, and delta sync scaling."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from synirmos import KnowledgeBase, KnowledgeSearchService, Ontology, OntologyHybridIndex
from synirmos.core.graph import WriteLimits
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.extraction.prior_context import BatchPriorContextCache, select_prior_context
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.parsing.enrichment import Enricher
from synirmos.processing.ontology.obo import OntologyReadLimits
from synirmos.storage.hybrid import StaleIndexError

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "plant_ontology"


class _CountingEmbedder:
    provider = "synirmos.test"
    model = "counting-unified-search"
    model_revision = "1"

    def __init__(self, dimension: int = 32) -> None:
        self.dimension = dimension
        self._inner = HashEmbeddings(dimension=dimension)
        self.doc_calls = 0
        self.query_calls = 0

    def embed_documents(self, texts: list[str], /) -> list[list[float]]:
        self.doc_calls += len(texts)
        return self._inner.embed_documents(texts)

    def embed_query(self, text: str, /) -> list[float]:
        self.query_calls += 1
        return self._inner.embed_query(text)


@pytest.fixture(scope="module")
def po_slice() -> Ontology:
    return Ontology.load(FIXTURE_DIR / "po_slice.obo", limits=OntologyReadLimits.large())


def _ingest_floral_doc(
    kb: KnowledgeBase,
    *,
    doc_key: str,
    observed_at: datetime,
    project: str,
    entities: list[tuple[str, str, str]],
    relations: list[tuple[str, str, str]],
) -> None:
    tbox = kb._ontology.tbox  # type: ignore[union-attr]

    def _parse(_src: str, enricher: Enricher) -> None:
        id_map: dict[str, str] = {}
        for key, cls_id, name in entities:
            label = tbox.id_to_native_label[cls_id]
            id_map[key] = enricher.entity(
                label,
                key=key,
                evidence=f"record:{doc_key}:{key}",
                metadata={"name": name, "ontology_class": cls_id},
            )
        for src, pred_id, dst in relations:
            pred = tbox.id_to_native_predicate[pred_id]
            enricher.relate(
                id_map[src], pred, id_map[dst], evidence=f"record:{doc_key}:{src}:{dst}"
            )

    kb.ingest(
        doc_key,
        parser=_parse,
        source_instance=f"study:{doc_key}",
        revision_id=f"rev:{doc_key}",
        observed_at=observed_at,
        metadata={"project": project},
        limits=WriteLimits(max_records=1024),
    )


def test_unified_search_single_query_embedding_cross_seed_and_cards(
    tmp_path: Path, po_slice: Ontology
) -> None:
    emb = _CountingEmbedder(dimension=32)
    t1 = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)

    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        kb.sync_ontology_index()
        _ingest_floral_doc(
            kb,
            doc_key="floral-study",
            observed_at=t1,
            project="arabidopsis",
            entities=[
                ("e:fm", "onto:po_0000229", "Arabidopsis floral meristem"),
                ("e:petal", "onto:po_0009032", "Arabidopsis petal"),
                ("e:sepal", "onto:po_0009031", "Arabidopsis sepal"),
            ],
            relations=[
                ("e:petal", "onto:develops_from", "e:fm"),
                ("e:sepal", "onto:develops_from", "e:fm"),
            ],
        )
        kb.sync_index()

        svc = kb.search_service()
        q_before = emb.query_calls
        res = svc.search_context(
            "petal",
            mode="hybrid",
            top_k_ontology=5,
            top_k_graph=5,
            hops=1,
            ontology_hops=1,
            max_classes=15,
            cross_seed=True,
        )
        # Strictly ONE query embedding call shared across both TBox and ABox!
        assert res.query_embedding_calls == 1
        assert emb.query_calls - q_before == 1
        assert res.ontology_hits and res.ontology_hits[0].external_id == "PO:0009032"
        assert res.ontology_slice is not None
        assert res.tbox_receipt is not None
        assert "onto:po_0009032" in res.tbox_receipt.term_ids
        assert res.tbox_receipt.to_dict()["ontology_fingerprint"] == po_slice.fingerprint
        assert res.graph_context is not None
        assert res.abox_exposure_fingerprint is not None
        # Cross-seeding included ABox neighbor entity class (floral meristem) into TBox slice
        assert "onto:po_0000229" in res.ontology_slice.sub_schema.allowed_classes

        # kb.search_ontology convenience wrapper
        o_hits, o_slice, o_receipt = kb.search_ontology("sepal", mode="lexical", expand_hops=1)
        assert o_hits and o_hits[0].external_id == "PO:0009031"
        assert o_slice is not None and "onto:po_0009031" in o_receipt.term_ids

        # get_ontology_term returns card + receipt
        card, term_receipt = svc.get_ontology_term("PO:0009032")
        assert card is not None and card.name == "petal"
        assert "onto:po_0009032" in term_receipt.term_ids

        # get_graph_entity returns scoped entity card with neighbors
        petal_id = next(e.id for e in res.graph_context.entities if "petal" in e.name.lower())
        ent_card = svc.get_graph_entity(petal_id, hops=1)
        assert ent_card is not None
        assert ent_card.name == "Arabidopsis petal"
        assert ent_card.neighbors
        assert ent_card.to_dict()["entity_id"] == petal_id
        assert svc.get_graph_entity("nonexistent:entity") is None

        # Blank query fails closed
        with pytest.raises(ValueError, match="non-blank"):
            svc.search_context("   ")


def test_unified_search_standalone_and_error_guards(tmp_path: Path, po_slice: Ontology) -> None:
    emb = _CountingEmbedder(dimension=32)
    tbox_idx, _ = OntologyHybridIndex.sync(tmp_path / "tbox", po_slice, embeddings=emb)

    # Standalone TBox-only service works cleanly with zero KB
    standalone = KnowledgeSearchService(ontology_index=tbox_idx, embeddings=emb)
    res = standalone.search_context("stamen", mode="hybrid", top_k_ontology=3)
    assert res.graph_context is None
    assert res.ontology_hits and res.ontology_hits[0].external_id == "PO:0009029"
    assert res.query_embedding_calls == 1

    with pytest.raises(ValueError, match="KnowledgeBase-backed"):
        standalone.search_graph("stamen")
    with pytest.raises(ValueError, match="KnowledgeBase-backed"):
        standalone.get_graph_entity("e:1")

    # Missing ontology index fails closed with StaleIndexError
    empty_svc = KnowledgeSearchService(ontology=po_slice)
    with pytest.raises(StaleIndexError, match="No ontology hybrid index"):
        empty_svc.search_ontology("petal")

    # Hybrid/vector search without embeddings fails closed
    no_emb_svc = KnowledgeSearchService(ontology_index=tbox_idx, embeddings=None)
    with pytest.raises(ValueError, match="embedding model"):
        no_emb_svc.search_context("petal", mode="hybrid")
    # Lexical mode works with zero embeddings
    lex_res = no_emb_svc.search_context("petal", mode="lexical")
    assert lex_res.query_embedding_calls == 0
    assert lex_res.ontology_hits[0].external_id == "PO:0009032"


def test_unified_search_scope_horizon_and_withdrawal_isolation(
    tmp_path: Path, po_slice: Ontology
) -> None:
    emb = _CountingEmbedder(dimension=32)
    t1 = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    t2 = t1 + timedelta(days=5)

    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        kb.sync_ontology_index()
        _ingest_floral_doc(
            kb,
            doc_key="doc-alpha",
            observed_at=t1,
            project="alpha",
            entities=[("e:alpha_petal", "onto:po_0009032", "Alpha petal")],
            relations=[],
        )
        _ingest_floral_doc(
            kb,
            doc_key="doc-beta-future",
            observed_at=t2,
            project="beta",
            entities=[("e:beta_petal", "onto:po_0009032", "Beta future petal")],
            relations=[],
        )
        kb.sync_index(as_of=t1)
        kb.sync_index()

        svc = kb.search_service()
        # 1. Historical as_of=t1 MUST NOT leak future t2 entity
        past = svc.search_context("petal", mode="hybrid", as_of=t1)
        assert past.graph_context is not None
        past_names = {e.name for e in past.graph_context.entities}
        assert "Alpha petal" in past_names
        assert "Beta future petal" not in past_names

        # 2. Project filter strictly isolates alpha vs beta
        alpha_only = svc.search_context("petal", mode="hybrid", filters={"project": "alpha"})
        assert alpha_only.graph_context is not None
        assert {e.name for e in alpha_only.graph_context.entities} == {"Alpha petal"}

        # 3. Withdrawing doc-beta-future removes it completely after delta sync
        kb.withdraw_observation(
            "study:doc-beta-future", "rev:doc-beta-future", at=t2 + timedelta(hours=1)
        )
        kb.sync_index()
        after_w = svc.search_context("Beta future petal", mode="lexical")
        assert after_w.graph_context is not None
        assert "Beta future petal" not in {e.name for e in after_w.graph_context.entities}


def test_sql_endpoint_adjacency_and_delta_sync_parity(tmp_path: Path, po_slice: Ontology) -> None:
    """Verify O(degree) adjacency scans and O(changed) delta sync with exact full-rebuild parity."""
    emb = _CountingEmbedder(dimension=32)
    base_time = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)

    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        # Ingest 200 entities + 195 DEVELOPS_FROM edges across 4 batches
        for batch_idx in range(4):
            start = batch_idx * 50
            ents = [
                (f"e:n{i}", "onto:po_0009032", f"Botanical structure {i}")
                for i in range(start, start + 50)
            ]
            rels = [
                (f"e:n{i}", "onto:develops_from", f"e:n{i - 1}")
                for i in range(start + 1, start + 50)
            ]
            _ingest_floral_doc(
                kb,
                doc_key=f"batch-{batch_idx}",
                observed_at=base_time + timedelta(minutes=batch_idx),
                project="scale",
                entities=ents,
                relations=rels,
            )

        gen0 = kb.sync_index()
        assert gen0
        # 1. Verify O(degree) adjacency scan (NOT full 196-edge scan!)
        ctx = kb.retrieve("Botanical structure 10", mode="hybrid", top_k=3, hops=1)
        assert ctx.entities
        assert ctx.diagnostics.metadata_scans < 20  # vs 196 edges in L0!

        # 2. Ingest 1 small new document (3 entities + 2 edges) and run delta sync
        doc_calls_before = emb.doc_calls
        _ingest_floral_doc(
            kb,
            doc_key="incremental-doc",
            observed_at=base_time + timedelta(hours=1),
            project="scale",
            entities=[
                ("e:new1", "onto:po_0009032", "Unique new sepal 999"),
                ("e:new2", "onto:po_0000229", "Unique new meristem 999"),
                ("e:new3", "onto:po_0009031", "Unique new bract 999"),
            ],
            relations=[
                ("e:new1", "onto:develops_from", "e:new2"),
                ("e:new3", "onto:develops_from", "e:new2"),
            ],
        )
        gen_delta = kb.sync_index()
        delta_report = kb.last_sync
        assert delta_report is not None
        assert delta_report.mode == "incremental"
        assert delta_report.reason == "delta-commit-sync"
        # Scanned ONLY changed records in GestaltDB (O(changed), NOT O(400)!)
        assert delta_report.scanned_rows <= 10
        assert delta_report.embedded_items <= 5
        assert emb.doc_calls - doc_calls_before <= 5

        # 3. Verify 100% item-set parity against force_rebuild=True oracle!
        delta_path = kb._index_dir / gen_delta.removeprefix("sha256:")
        delta_manifest = LanceDBHybridIndex.describe(delta_path)
        delta_items, _ = LanceDBHybridIndex.open(
            delta_path, delta_manifest.identity, emb
        ).export_items_and_vectors()

        gen_full = kb.sync_index(force_rebuild=True)
        full_path = kb._index_dir / gen_full.removeprefix("sha256:")
        full_manifest = LanceDBHybridIndex.describe(full_path)
        full_items, _ = LanceDBHybridIndex.open(
            full_path, full_manifest.identity, emb
        ).export_items_and_vectors()

        assert set(delta_items) == set(full_items)
        for item_id in delta_items:
            assert delta_items[item_id].kind == full_items[item_id].kind
            assert delta_items[item_id].text == full_items[item_id].text
            assert delta_items[item_id].metadata == full_items[item_id].metadata


def test_graph_prior_uses_indexed_lexical_path_with_zero_embeds_and_horizon(
    tmp_path: Path, po_slice: Ontology
) -> None:
    emb = _CountingEmbedder(dimension=32)
    t1 = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    t2 = t1 + timedelta(days=2)

    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        _ingest_floral_doc(
            kb,
            doc_key="prior-doc-1",
            observed_at=t1,
            project="p1",
            entities=[
                ("e:sam", "onto:po_0020148", "Arabidopsis shoot apical meristem"),
                ("e:leaf", "onto:po_0009025", "Arabidopsis vascular leaf"),
            ],
            relations=[("e:leaf", "onto:develops_from", "e:sam")],
        )
        _ingest_floral_doc(
            kb,
            doc_key="prior-doc-2",
            observed_at=t2,
            project="p1",
            entities=[("e:future_sam", "onto:po_0020148", "Future shoot apical meristem")],
            relations=[],
        )
        kb.sync_index()

        q_before = emb.query_calls
        d_before = emb.doc_calls
        cache = BatchPriorContextCache()
        bundle = select_prior_context(
            kb._graph,
            kb._storage_scope,
            kb._index_dir,
            strategy="graph",
            passage_text="The Arabidopsis shoot apical meristem produces new leaves.",
            observed_at=t1 + timedelta(hours=1),
            embedder=emb,
            ontology_fingerprint=po_slice.fingerprint,
            ontology_release=po_slice._release,
            top_k=5,
            hops=1,
            batch_cache=cache,
        )
        # Used indexed lexical path: generation_id populated, 0 embed calls, 0 full-graph snapshot!
        assert bundle.generation_id is not None
        assert cache.graph_snapshot is None
        assert emb.query_calls == q_before
        assert emb.doc_calls == d_before
        names = {e.properties.to_dict().get("name") for e in bundle.entities}
        assert "Arabidopsis shoot apical meristem" in names
        # Strictly excluded future t2 record even though it is in the current index!
        assert "Future shoot apical meristem" not in names


def test_resolve_entity_types_accepts_obo_curies_with_subclass_expansion(
    tmp_path: Path, po_slice: Ontology
) -> None:
    emb = _CountingEmbedder(dimension=32)
    t1 = datetime(2026, 4, 2, 10, 0, tzinfo=UTC)

    with KnowledgeBase.open(tmp_path / "ws", ontology=po_slice, embeddings=emb) as kb:
        _ingest_floral_doc(
            kb,
            doc_key="curie-doc",
            observed_at=t1,
            project="p1",
            entities=[
                ("e:sam", "onto:po_0020148", "Shoot apical meristem"),
                ("e:ram", "onto:po_0020147", "Root apical meristem"),
                ("e:petal", "onto:po_0009032", "Floral petal"),
            ],
            relations=[],
        )
        kb.sync_index()
        by_canonical = kb.retrieve(
            "meristem",
            mode="hybrid",
            entity_types=["onto:po_0009013"],
            include_subclasses=True,
            hops=0,
        )
        by_curie = kb.retrieve(
            "meristem",
            mode="hybrid",
            entity_types=["PO:0009013"],
            include_subclasses=True,
            hops=0,
        )
        canon_names = sorted(e.name for e in by_canonical.entities)
        curie_names = sorted(e.name for e in by_curie.entities)
        assert canon_names == ["Root apical meristem", "Shoot apical meristem"]
        assert curie_names == canon_names
        # Multi-type path with mixed CURIE + canonical ID also resolves subclasses
        by_multi = kb.search_service().search_graph(
            "meristem petal",
            mode="hybrid",
            entity_types=["PO:0009013", "PO:0009032"],
            include_subclasses=True,
            hops=0,
        )
        assert sorted(e.name for e in by_multi.entities) == [
            "Floral petal",
            "Root apical meristem",
            "Shoot apical meristem",
        ]
