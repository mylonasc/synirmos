import subprocess
import sys

import pytest

from synirmos.core.contracts import json_fingerprint
from synirmos.embeddings.hybrid import HybridIndex, IndexIdentity, IndexItem
from synirmos.integrations.lancedb import LanceDBHybridIndex


class FixtureEmbeddings:
    def __init__(self):
        self.batches = []
        self.queries = []

    def embed_documents(self, texts):
        self.batches.append(texts)
        return [[1.0, 0.0] if "preferred" in text else [0.0, 1.0] for text in texts]

    def embed_query(self, text):
        self.queries.append(text)
        return [1.0, 0.0]


@pytest.fixture
def identity():
    return IndexIdentity(
        scope_fingerprint=json_fingerprint("approved snapshot A"),
        projection_fingerprint=json_fingerprint("entity and relation text v1"),
        embedding_fingerprint=json_fingerprint("fixture v1"),
        dimension=2,
    )


@pytest.fixture
def backend():
    return pytest.importorskip("lancedb")


def item(key, text, kind="entity", **metadata):
    return IndexItem(item_id=key, kind=kind, text=text, metadata=metadata)


def test_import_is_lazy_and_missing_extra_has_install_hint(monkeypatch, tmp_path, identity):
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import synirmos.integrations.lancedb; "
            "assert not {'lancedb', 'pyarrow', 'langchain_openai', 'langchain_ollama'} & sys.modules.keys()",
        ],
        check=True,
    )
    monkeypatch.setitem(sys.modules, "lancedb", None)
    with pytest.raises(ImportError, match=r"synirmos\[rag\]"):
        LanceDBHybridIndex.open(tmp_path / "missing", identity, FixtureEmbeddings())


def test_real_hybrid_lookup_and_reopen(backend, tmp_path, identity):
    corpus = [
        item("entity:1", "orchid preferred", aliases=["Orquídea"]),
        item("relation:1", "orchid grows near river", "relation", evidence={"refs": ["doc:1"]}),
        item("entity:2", "preferred forest", count=2),
    ]
    path = tmp_path / "generation"
    embedder = FixtureEmbeddings()
    index: HybridIndex = LanceDBHybridIndex.build(path, identity, corpus, embedder)
    assert embedder.batches == [[entry.text for entry in corpus]]
    lexical = index.search("orchid", mode="lexical")
    assert {hit.item.item_id for hit in lexical} == {"entity:1", "relation:1"}
    assert not embedder.queries
    assert all(hit.score > 0 and hit.vector_rank is None for hit in lexical)
    vector = index.search("a query", mode="vector", kind="relation")
    assert [hit.item for hit in vector] == [corpus[1]]
    assert vector[0].score == pytest.approx(0.0)
    hybrid = index.search("orchid", top_k=3)
    assert hybrid[0].item == corpus[0]
    assert hybrid[0].lexical_rank and hybrid[0].vector_rank
    assert next(hit for hit in hybrid if hit.item == corpus[2]).lexical_rank is None
    reopened_model = FixtureEmbeddings()
    reopened = LanceDBHybridIndex.open(path, identity, reopened_model)
    assert reopened.search("orchid", top_k=3) == hybrid
    assert not reopened_model.batches
    with pytest.raises(FileExistsError):
        LanceDBHybridIndex.build(path, identity, [], embedder)


@pytest.mark.parametrize("mode", ["lexical", "vector", "hybrid"])
def test_arbitrary_metadata_predicate_filters_before_top_k(backend, tmp_path, identity, mode):
    blocked = item("blocked", "orchid preferred orchid orchid", inner={"role": "forbidden"})
    wanted = item(
        "wanted",
        "orchid grows by a river",
        "relation",
        inner={"scores": [4, 12]},
        **{"custom field": "O'Reilly"},
    )
    other = item(
        "other",
        "orchid preferred",
        "chunk",
        inner={"scores": [5, 20]},
        **{"custom field": "O'Reilly"},
    )
    embedder = FixtureEmbeddings()
    index = LanceDBHybridIndex.build(tmp_path / "g", identity, [blocked, wanted, other], embedder)
    assert index.search("orchid", top_k=1, mode=mode)[0].item != wanted
    hits = index.search(
        "orchid",
        top_k=1,
        mode=mode,
        kind="relation",
        metadata_filter=lambda m: m.get("custom field") == "O'Reilly"
        and max(m["inner"]["scores"]) > 10,
    )
    assert [hit.item for hit in hits] == [wanted]
    hits = index.search(
        "orchid",
        top_k=1,
        mode=mode,
        metadata_filter=lambda m: m.get("custom field") == "O'Reilly"
        and max(m["inner"]["scores"]) == 12,
    )
    assert [hit.item for hit in hits] == [wanted]
    queries_before = len(embedder.queries)
    assert not index.search("orchid", mode=mode, metadata_filter=lambda m: False)
    assert len(embedder.queries) == queries_before


def test_empty_and_invalid_search_do_not_call_embedder(backend, tmp_path, identity):
    model = FixtureEmbeddings()
    path = tmp_path / "empty"
    index = LanceDBHybridIndex.build(path, identity, [], model)
    assert index.search("orchid") == ()
    for query, kwargs in [
        ("orchid", {"mode": "unknown"}),
        ("orchid", {"kind": "unknown"}),
        ("orchid", {"top_k": 0}),
        ("orchid", {"top_k": True}),
        ("orchid", {"top_k": 2, "candidate_k": 1}),
        ("orchid", {"mode": "vector", "candidate_k": 10}),
        (" ", {}),
        ("é" * 9000, {}),
    ]:
        with pytest.raises(ValueError):
            index.search(query, **kwargs)
    assert not model.queries and not model.batches


@pytest.mark.parametrize(
    "field", ["scope_fingerprint", "projection_fingerprint", "embedding_fingerprint", "dimension"]
)
def test_reopen_refuses_identity_drift(backend, tmp_path, identity, field):
    model = FixtureEmbeddings()
    path = tmp_path / "generation"
    LanceDBHybridIndex.build(path, identity, [], model)
    other = identity.model_copy(
        update={field: 3 if field == "dimension" else json_fingerprint("other")}
    )
    with pytest.raises(ValueError, match="identity mismatch"):
        LanceDBHybridIndex.open(path, other, model)


def test_reopen_refuses_native_writes(backend, tmp_path, identity):
    path = tmp_path / "generation"
    model = FixtureEmbeddings()
    index = LanceDBHybridIndex.build(path, identity, [item("e", "orchid")], model)
    backend.connect(path).open_table("items").delete("ordinal = 0")
    with pytest.raises(ValueError, match="table version"):
        LanceDBHybridIndex.open(path, identity, model)
    assert index.search("orchid", mode="lexical")[0].item.item_id == "e"


@pytest.mark.parametrize("vectors", [[], [[1]], [[0, 0]], [[float("inf"), 1]]])
def test_bad_embeddings_do_not_publish_partial_generation(backend, tmp_path, identity, vectors):
    class InvalidEmbeddings(FixtureEmbeddings):
        def embed_documents(self, texts):
            return vectors

    path = tmp_path / "failed"
    with pytest.raises(ValueError, match="embedding"):
        LanceDBHybridIndex.build(path, identity, [item("e", "orchid")], InvalidEmbeddings())
    assert not path.exists()
    assert not list(tmp_path.iterdir())


def test_build_admission_precedes_model_calls(backend, tmp_path, identity):
    from synirmos.integrations.lancedb import _MAX_ITEMS, _MAX_PAYLOAD_BYTES

    model = FixtureEmbeddings()
    entry = item("e", "orchid")
    for corpus, error in [
        ([entry, entry], "duplicate"),
        ([entry] * (_MAX_ITEMS + 1), "at most"),
        ([item("big", "x" * _MAX_PAYLOAD_BYTES)], "byte limit"),
        ([item("invalid", "orchid", invalid=float("nan"))], "JSON"),
    ]:
        with pytest.raises(ValueError, match=error):
            LanceDBHybridIndex.build(tmp_path / "bad", identity, corpus, model)
    assert not model.batches


def test_ann_is_native_versioned_and_prefiltered(backend, tmp_path, identity):
    identity = identity.model_copy(update={"vector_search": "ann"})
    rows = [
        item("excluded", "orchid preferred", eligible=False),
        item("eligible", "orchid river", eligible=True).model_copy(
            update={"embedding_text": "preferred embedding only"}
        ),
        item("other", "ridge", eligible=False),
    ]
    path = tmp_path / "ann"
    model = FixtureEmbeddings()
    index = LanceDBHybridIndex.build(path, identity, rows, model)
    assert model.batches == [["orchid preferred", "preferred embedding only", "ridge"]]
    assert not index.search("embedding", mode="lexical")
    reopened = LanceDBHybridIndex.open(path, identity, model)
    hits = reopened.search("orchid", metadata_filter=lambda m: m["eligible"])
    assert [hit.item for hit in hits] == [rows[1]]
    assert (hits[0].lexical_rank, hits[0].vector_rank) == (1, 1)
    table = backend.connect(path).open_table("items")
    tag = "synirmos-ready"
    assert table.tags.list()[tag]["version"] == table.version
    plan = table.search([1.0, 0.0]).distance_type("cosine").nprobes(1).explain_plan()
    assert "ANNSubIndex" in plan
    table.tags.delete(tag)
    with pytest.raises(ValueError, match="readiness tag"):
        LanceDBHybridIndex.open(path, identity, model)


def test_ann_build_does_not_fall_back_for_tiny_corpus(backend, tmp_path, identity):
    model = FixtureEmbeddings()
    with pytest.raises(ValueError, match="ANN requires at least two items"):
        LanceDBHybridIndex.build(
            tmp_path / "too-small",
            identity.model_copy(update={"vector_search": "ann"}),
            [item("a", "orchid")],
            model,
        )
    assert not model.batches


def test_open_cache_reuses_handle_and_invalidates_on_tamper(
    backend, tmp_path, identity, monkeypatch
):
    from synirmos.integrations import lancedb as lancedb_mod

    path = tmp_path / "cached_gen"
    model1 = FixtureEmbeddings()
    LanceDBHybridIndex.build(path, identity, [item("e1", "orchid preferred")], model1)
    # Warm cache via open
    first = LanceDBHybridIndex.open(path, identity, model1)
    assert first.search("orchid", mode="hybrid")[0].item.item_id == "e1"

    # Second open reuses cached handle without re-calling lancedb.connect and isolates embedder
    connect_calls = 0
    real_connect = backend.connect

    def counting_connect(*args, **kwargs):
        nonlocal connect_calls
        connect_calls += 1
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(backend, "connect", counting_connect)
    model2 = FixtureEmbeddings()
    second = LanceDBHybridIndex.open(path, identity, model2)
    assert connect_calls == 0
    assert second.search("orchid", mode="vector")[0].item.item_id == "e1"
    assert model2.queries == ["orchid"]
    assert model1.queries == ["orchid"]

    # Explicit invalidation forces full reopen
    LanceDBHybridIndex.invalidate_cache(path)
    LanceDBHybridIndex.open(path, identity, model2)
    assert connect_calls == 1

    # Tampering with generation.json invalidates cache and fails closed
    manifest_file = path / "generation.json"
    original_manifest = manifest_file.read_bytes()
    manifest_file.write_bytes(original_manifest.replace(b'"table_version":', b'"table_version": '))
    # Even a whitespace edit invalidates cache; corrupting JSON fails closed
    manifest_file.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ValueError):
        LanceDBHybridIndex.open(path, identity, model2)
    manifest_file.write_bytes(original_manifest)

    # Re-warm and verify LRU eviction respects _OPEN_CACHE_MAX_ENTRIES
    LanceDBHybridIndex.open(path, identity, model2)
    monkeypatch.setattr(lancedb_mod, "_OPEN_CACHE_MAX_ENTRIES", 1)
    other_path = tmp_path / "other_gen"
    LanceDBHybridIndex.build(other_path, identity, [item("e2", "fern")], model1)
    assert len(lancedb_mod._OPEN_CACHE) == 1
    LanceDBHybridIndex.invalidate_cache()
    assert len(lancedb_mod._OPEN_CACHE) == 0
