"""Standalone TBox OntologyHybridIndex build, SQL prefilters, expansion, and hybrid benchmark."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize

from synirmos import KnowledgeBase, Ontology, OntologyHybridIndex
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.processing.ontology.hybrid_index import (
    project_ontology_items,
    resolve_tbox_vector_search,
)
from synirmos.processing.ontology.models import (
    OntologyClass,
    OntologyProperty,
    OntologyRelease,
    OntologyStatus,
    ScopedSynonym,
)
from synirmos.processing.ontology.obo import OntologyReadLimits

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "plant_ontology"


class _CountingEmbedder:
    """Deterministic wrapper tracking document and query embedding calls."""

    provider = "synirmos.test"
    model = "counting-hash"
    model_revision = "1"

    def __init__(self, dimension: int = 32, *, salt: str = "a") -> None:
        self.dimension = dimension
        self.salt = salt
        self._inner = HashEmbeddings(dimension=dimension)
        self.doc_calls = 0
        self.query_calls = 0

    def embed_documents(self, texts: list[str], /) -> list[list[float]]:
        self.doc_calls += len(texts)
        return self._inner.embed_documents(texts)

    def embed_query(self, text: str, /) -> list[float]:
        self.query_calls += 1
        return self._inner.embed_query(text)


class _OfflineLSAEmbedder:
    """Deterministic offline TF-IDF + TruncatedSVD embedder for TBox semantics."""

    provider = "synirmos.test"
    model = "offline-tfidf-svd"
    model_revision = "1"

    def __init__(self, texts: list[str], *, dimension: int = 128) -> None:
        self._vec = TfidfVectorizer(
            ngram_range=(1, 2), sublinear_tf=True, min_df=1, max_features=8000
        )
        matrix = self._vec.fit_transform(texts)
        k = min(dimension, matrix.shape[0] - 1, matrix.shape[1] - 1)
        self._svd = TruncatedSVD(n_components=k, random_state=42)
        self._svd.fit(matrix)
        self.dimension = k
        self.query_calls = 0

    def _encode(self, texts: list[str]) -> list[list[float]]:
        proj = normalize(self._svd.transform(self._vec.transform(texts)), norm="l2")
        out: list[list[float]] = []
        for row in proj:
            vec = row.tolist()
            if all(v == 0.0 for v in vec):
                vec[0] = 1e-6
            out.append(vec)
        return out

    def embed_documents(self, texts: list[str], /) -> list[list[float]]:
        return self._encode(texts)

    def embed_query(self, text: str, /) -> list[float]:
        self.query_calls += 1
        return self._encode([text])[0]


@pytest.fixture(scope="module")
def po_slice() -> Ontology:
    return Ontology.load(FIXTURE_DIR / "po_slice.obo", limits=OntologyReadLimits.large())


def test_standalone_build_reopen_sync_and_zero_reembed(tmp_path: Path, po_slice: Ontology) -> None:
    embedder = _CountingEmbedder(dimension=32)
    index_dir = tmp_path / "tbox_store"

    idx, report1 = OntologyHybridIndex.sync(index_dir, po_slice, embeddings=embedder)
    assert report1.reused is False
    assert report1.class_count == 176
    assert report1.property_count == 6
    assert report1.total_terms == 182
    assert report1.vector_search == "exact"
    assert idx.count == 182
    assert embedder.doc_calls == 182

    # Reopening via sync() or open_current() issues ZERO document embedding calls
    embedder_reopen = _CountingEmbedder(dimension=32)
    idx2, report2 = OntologyHybridIndex.sync(index_dir, po_slice, embeddings=embedder_reopen)
    assert report2.reused is True
    assert report2.generation_id == report1.generation_id
    assert idx2.generation_id == idx.generation_id
    assert embedder_reopen.doc_calls == 0

    opened = OntologyHybridIndex.open_current(index_dir, po_slice, embeddings=embedder_reopen)
    assert opened is not None
    assert opened.path == report1.path
    assert embedder_reopen.doc_calls == 0

    # Lexical-only reopen works with embeddings=None and fails closed on vector search
    lex_only = OntologyHybridIndex.open(report1.path, po_slice, embeddings=None)
    lex_hits = lex_only.search("PO:0009046", mode="lexical", top_k=5)
    assert lex_hits and lex_hits[0].external_id == "PO:0009046"
    with pytest.raises(RuntimeError, match="Lexical BM25"):
        lex_only.search("flower", mode="vector", top_k=3)

    # Precomputed query_vector avoids invoking embedder.embed_query
    pre_vec = embedder_reopen.embed_query("flower")
    calls_before = embedder_reopen.query_calls
    vec_hits = idx2.search("flower", mode="vector", top_k=3, query_vector=pre_vec)
    assert vec_hits
    assert embedder_reopen.query_calls == calls_before

    # Force rebuild re-embeds cleanly
    _, report3 = OntologyHybridIndex.sync(
        index_dir, po_slice, embeddings=embedder_reopen, force_rebuild=True
    )
    assert report3.reused is False
    assert embedder_reopen.doc_calls == 182


def test_identity_profile_and_policy_guards(tmp_path: Path, po_slice: Ontology) -> None:
    embedder_a = _CountingEmbedder(dimension=32, salt="a")
    embedder_b = _CountingEmbedder(dimension=32, salt="b")
    direct_path = tmp_path / "direct_gen"
    idx = OntologyHybridIndex.build(
        direct_path, po_slice, embeddings=embedder_a, vector_search="ann"
    )
    assert idx.identity.vector_search == "ann"

    # Mismatched embedder fails closed on open
    with pytest.raises(ValueError, match="embedding fingerprint mismatch"):
        OntologyHybridIndex.open(direct_path, po_slice, embeddings=embedder_b)

    # Mismatched ontology fails closed on open
    other_onto = Ontology.from_dict({"entities": {"Leaf": {"definition": "A leaf."}}})
    with pytest.raises(ValueError, match="scope mismatch"):
        OntologyHybridIndex.open(direct_path, other_onto, embeddings=embedder_a)

    # Opening a tbox generation as abox fails closed
    with pytest.raises(ValueError, match="profile mismatch"):
        LanceDBHybridIndex.open(direct_path, idx.identity, embedder_a, profile="abox")

    # Vector search policy helper checks
    assert resolve_tbox_vector_search("exact", 25_000) == "exact"
    assert resolve_tbox_vector_search("ann", 1) == "exact"
    assert resolve_tbox_vector_search("ann", 10) == "ann"
    assert resolve_tbox_vector_search("auto", 100, ann_threshold=500) == "exact"
    assert resolve_tbox_vector_search("auto", 500, ann_threshold=500) == "ann"
    with pytest.raises(ValueError, match="Unsupported vector_search"):
        resolve_tbox_vector_search("invalid", 10)  # type: ignore[arg-type]

    # open_current on empty dir returns None
    assert OntologyHybridIndex.open_current(tmp_path / "empty", po_slice) is None


def test_tbox_sql_pushdown_filters_and_term_cards(tmp_path: Path, po_slice: Ontology) -> None:
    embedder = _CountingEmbedder(dimension=32)
    idx, _ = OntologyHybridIndex.sync(tmp_path / "idx", po_slice, embeddings=embedder)

    # Exact lookup & term card by CURIE, canonical ID, and property ID
    flower = idx.get_term("PO:0009046")
    assert flower is not None
    assert flower.name == "flower"
    assert flower.term_kind == "ontology_class"
    card_dict = flower.to_dict()
    assert card_dict["external_id"] == "PO:0009046"
    assert (
        any(r["predicate"] == "part_of" or r["target_name"] for r in card_dict["relations_out"])
        or card_dict["parents"]
    )

    prop_card = idx.get_term("onto:develops_from")
    assert prop_card is not None
    assert prop_card.term_kind == "ontology_property"
    assert idx.get_term("PO:9999999") is None

    # Filter by kind="ontology_property" uses typed SQL pushdown (0 Python scans)
    prop_hits = idx.search("develops from", mode="lexical", kind="ontology_property", top_k=5)
    assert prop_hits and all(h.term_kind == "ontology_property" for h in prop_hits)
    assert idx.last_prefilter_scans == 0
    assert prop_hits[0].to_dict()["term_kind"] == "ontology_property"

    # Filter by branch (subtree) uses typed SQL pushdown (0 Python scans)
    branch_hits = idx.search(
        "meristem", mode="lexical", kind="ontology_class", branch="PO:0009013", top_k=10
    )
    assert branch_hits
    assert idx.last_prefilter_scans == 0
    meristem_subclasses = po_slice.tbox.subclasses_of("onto:po_0009013")
    assert all(h.term_id in meristem_subclasses for h in branch_hits)

    # Filter by root branch uses array_has(col_branch, ...) SQL pushdown
    root_hits = idx.search("flower", mode="lexical", branch="PO:0025131", top_k=5)
    assert root_hits and idx.last_prefilter_scans == 0
    # Resolve by native label and native predicate
    assert (
        idx.resolve_term_id(po_slice.tbox.id_to_native_label["onto:po_0009046"])
        == "onto:po_0009046"
    )
    assert (
        idx.resolve_term_id(po_slice.tbox.id_to_native_predicate["onto:part_of"]) == "onto:part_of"
    )

    with pytest.raises(ValueError, match="Unsupported ontology term kind"):
        idx.search("flower", kind="entity")  # type: ignore[arg-type]


def test_namespace_subset_retired_and_property_projection(tmp_path: Path) -> None:
    classes = (
        OntologyClass(
            class_id="onto:po_0000001",
            name="plant entity",
            external_id="PO:0000001",
            namespace="plant_anatomy",
            subsets=("po_core",),
            definition="Root plant anatomical entity.",
        ),
        OntologyClass(
            class_id="onto:po_0000002",
            name="floral organ",
            external_id="PO:0000002",
            namespace="plant_anatomy",
            subsets=("po_floral",),
            parent_ids=("onto:po_0000001",),
            scoped_synonyms=(
                ScopedSynonym(text="flower part", scope="EXACT"),
                ScopedSynonym(text="floral structure", scope="RELATED"),
            ),
            definition="Organ that is part of a flower.",
        ),
        OntologyClass(
            class_id="onto:po_0000003",
            name="flowering stage",
            external_id="PO:0000003",
            namespace="plant_structure_development_stage",
            subsets=("po_stages",),
            parent_ids=("onto:po_0000001",),
            definition="Reproductive developmental stage of flowering.",
        ),
        OntologyClass(
            class_id="onto:po_0000004",
            name="obsolete organ",
            external_id="PO:0000004",
            namespace="plant_anatomy",
            status=OntologyStatus.RETIRED,
            definition="Retired test term.",
        ),
    )
    properties = (
        OntologyProperty(
            property_id="onto:part_of",
            name="PartOf",
            aliases=("part of",),
            domains=("onto:po_0000002",),
            ranges=("onto:po_0000001",),
            definition="Mereological part relation.",
        ),
    )
    payload = {
        "version": "v-test",
        "classes": sorted(json.dumps(c.model_dump(mode="json"), sort_keys=True) for c in classes),
        "properties": sorted(
            json.dumps(p.model_dump(mode="json"), sort_keys=True) for p in properties
        ),
    }
    fp = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    onto = Ontology(
        OntologyRelease(
            version="v-test",
            fingerprint=fp,
            classes=classes,
            properties=properties,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            created_by="test",
        )
    )
    emb = _CountingEmbedder(dimension=32)

    idx, rep = OntologyHybridIndex.sync(
        tmp_path / "idx", onto, embeddings=emb, include_retired=True
    )
    assert rep.class_count == 4
    assert rep.property_count == 1

    # Active-only default excludes retired term; include_retired=True surfaces it
    active_hits = idx.search("obsolete organ", mode="lexical", top_k=5)
    assert "PO:0000004" not in {h.external_id for h in active_hits}
    ret_hits = idx.search("obsolete", mode="lexical", include_retired=True, top_k=5)
    assert ret_hits and ret_hits[0].external_id == "PO:0000004"

    # Namespace & subset typed SQL pushdown filters
    ns_hits = idx.search(
        "stage", mode="lexical", namespace="plant_structure_development_stage", top_k=5
    )
    assert ns_hits and ns_hits[0].external_id == "PO:0000003"
    assert idx.last_prefilter_scans == 0

    sub_hits = idx.search("floral", mode="lexical", subset="po_floral", top_k=5)
    assert sub_hits and sub_hits[0].external_id == "PO:0000002"
    assert idx.last_prefilter_scans == 0

    # Exact-match promotion respects kind, branch, and filter predicates
    prop_only = idx.search("floral organ", mode="lexical", kind="ontology_property", top_k=5)
    assert all(h.term_kind == "ontology_property" for h in prop_only)
    assert "onto:po_0000002" not in {h.term_id for h in prop_only}
    assert not idx.search("floral organ", mode="lexical", subset="po_stages", top_k=5)
    assert not idx.search("floral organ", mode="lexical", branch="PO:0000003", top_k=5)
    assert (
        idx.search("flower part", mode="hybrid", branch="PO:0000001", top_k=5)[0].external_id
        == "PO:0000002"
    )
    # Branch filter by unknown branch name still works cleanly
    assert not idx.search("floral organ", mode="lexical", branch="nonexistent_branch", top_k=5)

    # Property card includes domains & ranges
    pcard = idx.get_term("onto:part_of")
    assert pcard is not None
    assert pcard.domains and pcard.ranges

    # Empty seeds & max_predicates=0 edge cases in expand_to_slice
    sl_empty = idx.expand_to_slice(["PO:9999999"], max_classes=3, max_predicates=0, hops=0)
    assert len(sl_empty.vocabulary.classes) == 1
    assert len(sl_empty.vocabulary.properties) == 0

    # Property seed in expand_to_slice
    sl_prop = idx.expand_to_slice(["onto:part_of", "PO:0000002"], max_classes=4, max_predicates=2)
    assert "onto:part_of" in sl_prop.sub_schema.allowed_predicates


def test_deterministic_tbox_graph_expansion_to_slice(tmp_path: Path, po_slice: Ontology) -> None:
    embedder = _CountingEmbedder(dimension=32)
    idx, _ = OntologyHybridIndex.sync(tmp_path / "idx", po_slice, embeddings=embedder)

    hits, sl = idx.search_slice(
        "petal",
        mode="lexical",
        top_k=5,
        max_classes=12,
        max_predicates=4,
        hops=1,
        include_ancestors=True,
        include_children=True,
    )
    assert hits and hits[0].external_id == "PO:0009032"
    assert len(sl.vocabulary.classes) <= 12
    assert len(sl.vocabulary.properties) <= 4
    # Parent schema fingerprint remains pinned to the full authoritative schema!
    assert sl.parent_schema_fingerprint == po_slice.schema.fingerprint
    assert sl.parent_ontology_fingerprint == po_slice.fingerprint
    assert "onto:po_0009032" in sl.sub_schema.allowed_classes

    # Determinism: identical call produces identical slice_fingerprint
    _, sl2 = idx.search_slice(
        "petal",
        mode="lexical",
        top_k=5,
        max_classes=12,
        max_predicates=4,
        hops=1,
        include_ancestors=True,
        include_children=True,
    )
    assert sl.slice_fingerprint == sl2.slice_fingerprint

    # Relation predicate filtering + budget validation
    sl_filtered = idx.expand_to_slice(
        ["PO:0009032"],
        max_classes=8,
        max_predicates=2,
        hops=1,
        relation_predicates=["onto:part_of"],
    )
    assert len(sl_filtered.vocabulary.classes) <= 8
    assert len(sl_filtered.vocabulary.properties) <= 2

    with pytest.raises(ValueError, match="max_classes"):
        idx.expand_to_slice(["PO:0009032"], max_classes=0)
    with pytest.raises(ValueError, match="max_predicates"):
        idx.expand_to_slice(["PO:0009032"], max_predicates=-1)
    with pytest.raises(ValueError, match="hops"):
        idx.expand_to_slice(["PO:0009032"], hops=-1)


def test_workspace_sync_ontology_index_never_embeds_on_open(
    tmp_path: Path, po_slice: Ontology
) -> None:
    ws_dir = tmp_path / "workspace"
    embedder = _CountingEmbedder(dimension=32)

    with KnowledgeBase.open(ws_dir, ontology=po_slice, embeddings=embedder) as kb:
        # Opening workspace MUST NOT invoke embeddings or create an ontology index
        assert embedder.doc_calls == 0
        assert embedder.query_calls == 0
        assert kb.ontology_index() is None

        report = kb.sync_ontology_index()
        assert report.reused is False
        assert report.total_terms == 182
        assert (ws_dir / "ontology_index").is_dir()
        assert kb.last_ontology_sync == report
        assert embedder.doc_calls == 182

        idx = kb.ontology_index()
        assert idx is not None
        assert idx.search("SAM", mode="lexical", top_k=3)[0].external_id == "PO:0020148"

    # Reopen workspace with a fresh counting embedder -> 0 embed calls on open AND sync
    embedder2 = _CountingEmbedder(dimension=32)
    with KnowledgeBase.open(ws_dir, ontology=po_slice, embeddings=embedder2) as kb:
        assert embedder2.doc_calls == 0
        reopened_idx = kb.ontology_index()
        assert reopened_idx is not None
        assert embedder2.doc_calls == 0
        rep2 = kb.sync_ontology_index()
        assert rep2.reused is True
        assert embedder2.doc_calls == 0

    # Validation errors when ontology or embeddings missing
    with KnowledgeBase.open(tmp_path / "no_onto") as kb_plain:
        with pytest.raises(ValueError, match="Ontology"):
            kb_plain.sync_ontology_index()
    with KnowledgeBase.open(tmp_path / "no_emb", ontology=po_slice) as kb_no_emb:
        with pytest.raises(ValueError, match="embedding model"):
            kb_no_emb.sync_ontology_index()


def test_plant_ontology_60_query_hybrid_benchmark(tmp_path: Path, po_slice: Ontology) -> None:
    """L3 benchmark gate: Hybrid R@10 >= 0.90, MRR >= 0.70, outperforming single channels."""
    gold = json.loads((FIXTURE_DIR / "gold.json").read_text(encoding="utf-8"))["term_mapping"]
    assert len(gold) == 60

    items, _, _ = project_ontology_items(po_slice)
    emb = _OfflineLSAEmbedder([it.embedding_text or it.text for it in items], dimension=181)
    idx, _ = OntologyHybridIndex.sync(tmp_path / "bench", po_slice, embeddings=emb)

    metrics: dict[str, dict[str, float]] = {}
    for mode in ("lexical", "vector", "hybrid"):
        hits_count = 0
        mrr_sum = 0.0
        para_hits = 0
        exact_mrr = 0.0
        for entry in gold:
            results = idx.search(entry["query"], top_k=10, mode=mode, kind="ontology_class")
            ext_ids = [h.external_id for h in results]
            if entry["gold_po"] in ext_ids:
                rank = ext_ids.index(entry["gold_po"]) + 1
                hits_count += 1
                mrr_sum += 1.0 / rank
                if entry["kind"] == "paraphrase":
                    para_hits += 1
                if entry["kind"] == "exact":
                    exact_mrr += 1.0 / rank
        metrics[mode] = {
            "recall10": hits_count / len(gold),
            "mrr": mrr_sum / len(gold),
            "para_recall": para_hits / 20.0,
            "exact_mrr": exact_mrr / 20.0,
        }

    assert metrics["hybrid"]["recall10"] >= 0.90
    assert metrics["hybrid"]["mrr"] >= 0.70
    # Hybrid beats BM25-only on paraphrased queries and Vector-only on exact MRR
    assert metrics["hybrid"]["para_recall"] > metrics["lexical"]["para_recall"]
    assert metrics["hybrid"]["exact_mrr"] > metrics["vector"]["exact_mrr"]


def test_datatype_properties_project_and_sync_in_ontology_hybrid_index(tmp_path: Path) -> None:
    """Ontologies with DatatypeProperty attributes (like Ontology.structural()) index cleanly."""
    ontology = Ontology.structural()
    items, class_count, property_count = project_ontology_items(ontology)
    assert class_count > 0
    assert property_count > 0
    datatype_values = {
        item.metadata["datatype"]
        for item in items
        if item.kind == "ontology_property" and item.metadata["datatype"] is not None
    }
    assert {"string", "integer", "boolean"} <= datatype_values
    assert any(
        item.kind == "ontology_property" and item.metadata["datatype"] is None for item in items
    )

    with KnowledgeBase.open(
        tmp_path / "kb_structural",
        ontology=ontology,
        embeddings=HashEmbeddings(dimension=32),
    ) as kb:
        report = kb.sync_ontology_index()
        assert report.reused is False
        assert report.total_terms == len(items)
        hits, _, _ = kb.search_ontology("language", kind="ontology_property", top_k=5)
        assert hits
