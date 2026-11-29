"""Lexical document projection uses the same neutral writer as repositories."""

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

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
from synirmos.storage.document import NEXT_CHUNK, PART_OF, document_profile
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.write_policy import WritePolicy

NOW = datetime(2026, 11, 28, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
BODY = "# Guide\n\nFirst chunk words here.\n\n## Detail\n\nSecond chunk words here.\n"


def mapper():
    return DocumentMapper("documents:test", approval=ApprovalStatus.APPROVED)


def policy_for(mapped: DocumentMapper):
    return WritePolicy(
        principal_id="documents:application",
        authorization_fingerprint=json_fingerprint("documents:policy"),
        source_instances=(mapped.source_instance,),
        collection_ids=(mapped.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )


def project(body=BODY, key="guide"):
    captured = capture_text(
        body,
        document=TextDocument(
            key=SourceKey(source_instance="documents:test", native_key=key), title=key
        ),
        timing=TIMING,
        media_type="text/markdown",
    )
    parsed = TextParser().parse(captured.revision, captured.data)
    chunks = list(
        LangChainChunker(ChunkingSettings(chunk_characters=40, overlap_characters=4)).chunk(
            captured.revision, captured.data
        )
    )
    return captured, parsed, chunks


def test_lexical_projection_writes_entities_before_edges_and_replays_idempotently(tmp_path):
    captured, parsed, chunks = project()
    mapped = mapper()
    assert document_profile().labels == ("Chunk", "Document", "Section")
    items = list(mapped.project(captured.revision, parsed, chunks, captured.data))
    entities = [i for i in items if hasattr(i, "entity_id")]
    edges = [i for i in items if hasattr(i, "relationship_id")]
    assert len(entities) == 1 + len(parsed.sections) + len(chunks)
    assert {e.predicate_id for e in edges} == {PART_OF, NEXT_CHUNK}
    assert all(e.source_id in {n.entity_id for n in entities} for e in edges)
    assert all(e.target_id in {n.entity_id for n in entities} for e in edges)
    assert [n for n in entities if "Document" in n.labels][
        0
    ].entity_id == captured.revision.document.document_id
    for chunk, node in zip(chunks, [n for n in entities if "Chunk" in n.labels], strict=True):
        assert node.properties.to_dict()["text"] == chunk.span.extract(captured.data).decode()
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "docs")), run_id="docs", node_indexes=("prov_run_id",)
    ) as store:
        writer = store.writer(profile=mapped.profile, policy=policy_for(mapped))
        context = mapped.context(run_id="docs", capture_id="poc")
        first = list(
            iter_write_batches(items, context=context, payload_size=writer.encoded_payload_bytes)
        )
        for batch in first:
            assert isinstance(batch, GraphWriteBatch)
            writer.write(batch)
        assert store.label_counts(("Document", "Section", "Chunk")) == {
            "Document": 1,
            "Section": len(parsed.sections),
            "Chunk": len(chunks),
        }
        assert store.neighbors(chunks[0].occurrence_id, PART_OF)
        assert store.neighbors(chunks[0].occurrence_id, NEXT_CHUNK) == (
            [chunks[1].occurrence_id] if len(chunks) > 1 else []
        )
        before = len(tuple(store._db.temporal.iter_temporal_commits()))
        for batch in iter_write_batches(
            items, context=context, payload_size=writer.encoded_payload_bytes
        ):
            writer.write(batch)
        assert len(tuple(store._db.temporal.iter_temporal_commits())) == before


def test_projection_rejects_cross_source_mismatched_and_empty_inputs():
    captured, parsed, chunks = project()
    with pytest.raises(ValueError, match="another source"):
        DocumentMapper("other").project(captured.revision, parsed, chunks, captured.data)
    with pytest.raises(ValueError, match="exact revision"):
        other, _, _ = project(key="other")
        mapper().project(other.revision, parsed, chunks, other.data)
    with pytest.raises(ValueError, match="exact revision"):
        mapper().project(
            captured.revision, parsed, chunks[:-1] + project(key="other")[2][-1:], captured.data
        )
    empty = capture_text(
        "",
        document=TextDocument(key=SourceKey(source_instance="documents:test", native_key="empty")),
        timing=TIMING,
        media_type="text/plain",
    )
    empty_parsed = TextParser().parse(empty.revision, empty.data)
    assert list(mapper().project(empty.revision, empty_parsed, [], empty.data))


def test_document_mapping_has_no_git_or_repository_imports():
    code = (
        "import sys\n"
        "from synirmos.storage.mappings.document import DocumentMapper\n"
        "from synirmos.storage.document import document_profile\n"
        "for name in sys.modules:\n"
        "    assert not name.startswith(("
        "'synirmos.sources.git', 'synirmos.sources.github', "
        "'synirmos.processing.repository', 'synirmos.storage.mappings.repository')), name\n"
    )
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "src")),
        check=True,
    )
