"""Slice 2 lexical+embedding layer: co-located vectors with a bounded brute-force index."""

from synirmos.embeddings.hash import cosine_similarity, hash_embedding
from synirmos.embeddings.index import BruteForceEmbeddingIndex


def test_hash_embeddings_are_deterministic_normalized_and_versioned():
    first, second = hash_embedding("Ada works at Acme"), hash_embedding("Ada works at Acme")
    assert first == second
    assert abs(sum(v * v for v in first) - 1.0) < 1e-9
    assert (
        hash_embedding("Ada works at Acme", dimension=8)
        != hash_embedding("Ada works at Acme", dimension=16)[:8]
    )
    assert abs(cosine_similarity(first, first) - 1.0) < 1e-9
    assert cosine_similarity((100.0, 0.0), (1.0, 0.0)) == 1.0
    assert cosine_similarity((3.0, 4.0), (6.0, 8.0)) == 1.0
    for bad in ((0.0, 0.0), (0.0,) * 9):
        try:
            cosine_similarity(bad, bad)
        except ValueError:
            pass
        else:
            raise AssertionError("expected zero-vector error")
    try:
        hash_embedding("x", dimension=0)
    except ValueError:
        pass
    else:
        raise AssertionError("expected dimension error")
    try:
        cosine_similarity((1.0,), (1.0, 2.0))
    except ValueError:
        pass
    else:
        raise AssertionError("expected dimension mismatch")


def test_brute_force_index_recalls_bounded_corpus_and_enforces_budgets():
    index = BruteForceEmbeddingIndex(dimension=8)
    corpus = {"a": "Ada works at Acme", "b": "Beta studies chunking", "c": "Guidance on sections"}
    for key, text in corpus.items():
        index.add(key, hash_embedding(text, dimension=8))
    try:
        index.add("a", hash_embedding("other", dimension=8))
    except ValueError:
        pass
    else:
        raise AssertionError("expected duplicate error")
    # Recall@k = 1.0 against itself (brute-force oracle on the bounded fixture).
    for key, text in corpus.items():
        outcome = index.search(hash_embedding(text, dimension=8), top_k=1)
        assert outcome.hits[0][0] == key
        assert outcome.complete and outcome.admitted == 3
    # Hand-labeled: Ada query ranks the Ada chunk first.
    assert index.search(hash_embedding("Ada", dimension=8), top_k=3).hits[0][0] in {"a", "b"}
    assert len(index.search(hash_embedding("Ada", dimension=8), top_k=2).hits) == 2
    # Budgets bound admission explicitly instead of silently returning partial top-k.
    partial = index.search(hash_embedding("Ada", dimension=8), top_k=3, budget=2)
    assert len(partial.hits) == 2
    assert partial.admitted == 2 and partial.complete is False
    whole = index.search(hash_embedding("Ada", dimension=8), top_k=3, budget=3)
    assert whole.complete and whole.admitted == 3
    for kwargs in ({"top_k": 0}, {"budget": -1}):
        try:
            index.search(
                hash_embedding("Ada", dimension=8),
                top_k=kwargs.get("top_k", 1),
                budget=kwargs.get("budget", None),
            )
        except ValueError:
            pass
        else:
            raise AssertionError("expected budget error")
    try:
        index.search((1.0,), top_k=1)
    except ValueError:
        pass
    else:
        raise AssertionError("expected dimension error")
    try:
        index.search((0.0,) * 8, top_k=1)
    except ValueError:
        pass
    else:
        raise AssertionError("expected zero-query error")
    try:
        index.add("d", hash_embedding("x", dimension=16))
    except ValueError:
        pass
    else:
        raise AssertionError("expected dimension error")


def test_co_located_embeddings_roundtrip_through_neutral_writes(tmp_path):
    from datetime import UTC, datetime

    from synirmos.core.contracts import SourceKey, json_fingerprint
    from synirmos.core.documents import TextDocument
    from synirmos.core.graph import ApprovalStatus, GraphWriteBatch
    from synirmos.core.models import GraphSettings
    from synirmos.core.temporal import RevisionTiming, ValidInterval
    from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
    from synirmos.parsing.text import TextParser
    from synirmos.sources.text_document import capture_text
    from synirmos.storage.backends.gestaltdb import GestaltGraphStore
    from synirmos.storage.batches import iter_write_batches
    from synirmos.storage.mappings.document import DocumentMapper
    from synirmos.storage.write_policy import WritePolicy

    now = datetime(2026, 11, 28, tzinfo=UTC)
    timing = RevisionTiming(valid=ValidInterval(start=now), observed_at=now, info_horizon=now)
    captured = capture_text(
        "Ada works at Acme",
        document=TextDocument(key=SourceKey(source_instance="embed:test", native_key="one")),
        timing=timing,
        media_type="text/plain",
    )
    parsed = TextParser().parse(captured.revision, captured.data)
    chunks = list(
        LangChainChunker(ChunkingSettings(chunk_characters=40, overlap_characters=4)).chunk(
            captured.revision, captured.data
        )
    )
    embeddings = {
        chunk.occurrence_id: hash_embedding(
            captured.data[chunk.span.start : chunk.span.end].decode(), dimension=8
        )
        for chunk in chunks
    }
    mapper = DocumentMapper("embed:test", approval=ApprovalStatus.APPROVED)
    policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        writer = store.writer(profile=mapper.profile, policy=policy)
        context = mapper.context(run_id="t", capture_id="embed")
        items = list(
            mapper.project(
                captured.revision,
                parsed,
                chunks,
                captured.data,
                embeddings=embeddings,
                embedding_model="hash-v1",
            )
        )
        try:
            list(
                mapper.project(
                    captured.revision, parsed, chunks, captured.data, embeddings=embeddings
                )
            )
        except ValueError:
            pass
        else:
            raise AssertionError("expected model-identity error")
        for batch in iter_write_batches(
            items, context=context, payload_size=writer.encoded_payload_bytes
        ):
            assert isinstance(batch, GraphWriteBatch)
            writer.write(batch)
        stored = store.current_node(chunks[0].occurrence_id)
        assert stored["embedding"] == list(embeddings[chunks[0].occurrence_id])
        assert stored["embedding_model"] == "hash-v1"
        assert stored["text"] == captured.data[chunks[0].span.start : chunks[0].span.end].decode()
        index = BruteForceEmbeddingIndex(dimension=8)
        for chunk in chunks:
            index.add(
                chunk.occurrence_id, tuple(store.current_node(chunk.occurrence_id)["embedding"])
            )
        assert index.search(hash_embedding("Ada", dimension=8), top_k=1).hits[0][0] in {
            c.occurrence_id for c in chunks
        }
