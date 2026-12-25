"""Local text replacement preserves a pinned view and independent evidence."""

from datetime import UTC, datetime, timedelta

import pytest

from synirmos import KnowledgeBase
from synirmos.core.context import ContextRequest, KnowledgeQuery
from synirmos.core.limits import ReadLimits


def _chunks(view):
    result = view.read(ContextRequest(scope=view.scope, subject_id="test", query=KnowledgeQuery()))
    assert not result.gaps
    return {
        e.entity_id: e.properties.to_dict()["text"]
        for e in result.entities
        if e.labels == ("Chunk",)
    }, result.evidence


def test_replace_is_pinned_historical_replay_and_other_owner_safe(tmp_path):
    old = "Ada uses the alias JSmith."
    new = "Ada withdrew the previous alias."
    with KnowledgeBase.open(tmp_path) as kb:
        first = kb.ingest_text(old, key="note").document
        unrelated = kb.ingest_text(old, key="another").document
        with kb._read_at(unrelated.observed_at) as pinned:
            earlier, evidence = _chunks(pinned)
            assert len(earlier) == len(evidence) == 2 and set(earlier.values()) == {old}
            updated = kb.replace_text(new, key="note", replacing=first.revision_id)
            assert _chunks(pinned) == (earlier, evidence)
        with kb._read_at(updated.document.observed_at) as reader:
            latest, quotes = _chunks(reader)
        assert sorted(latest.values()) == sorted([old, new])
        assert len(earlier.keys() & latest.keys()) == 1
        assert len({e.evidence_id for e in quotes} & {e.evidence_id for e in evidence}) == 1
        assert kb.document("another") == unrelated
        assert kb.document("note", at=first.observed_at) == first
        assert kb.document("note") == updated.document
    with KnowledgeBase.open(tmp_path) as kb:
        assert kb.replace_text(new, key="note", replacing=first.revision_id) == updated
        assert kb.ingest_text(new, key="note") == updated
        with pytest.raises(ValueError, match="different current revision"):
            kb.replace_text("Different request", key="note", replacing=first.revision_id)
        with pytest.raises(ValueError, match="missing"):
            kb.replace_text("Missing", key="absent", replacing=first.revision_id)
        later = kb.replace_text(
            "Third observation.", key="note", replacing=updated.document.revision_id
        )
        assert kb.document("note", at=updated.document.observed_at) == updated.document
        with pytest.raises(ValueError, match="different current revision"):
            kb.replace_text(new, key="note", replacing=first.revision_id)
        assert kb.document("note") == later.document


def test_replace_multiple_chunks_with_empty_and_no_residual_lexical_edges(tmp_path):
    with KnowledgeBase.open(tmp_path) as kb:
        initial = kb.ingest_text("αβ testing.\n" * 2000, key="note")
        assert initial.chunks > 1
        latest = kb.replace_text("", key="note", replacing=initial.document.revision_id)
        assert latest.chunks == latest.sections == 0
        for query in (
            "MATCH (p:Chunk) RETURN p.id",
            "MATCH (s:Section) RETURN s.id",
            "MATCH ()-[r:PART_OF]->() RETURN r.id",
            "MATCH ()-[r:NEXT_CHUNK]->() RETURN r.id",
        ):
            assert kb.cypher(query).records == []
        with kb._read_at(
            initial.document.observed_at + timedelta(microseconds=1),
            limits=ReadLimits(max_output_bytes=1024 * 1024),
        ) as session:
            chunks, evidence = _chunks(session)
            assert len(chunks) == len(evidence) == initial.chunks
        with kb._read_at(datetime.now(UTC)) as session:
            assert _chunks(session) == ({}, ())


def test_over_budget_replacement_cannot_retire_the_prior_document(tmp_path):
    with KnowledgeBase.open(tmp_path) as kb:
        initial = kb.ingest_text("Stable note.", key="note").document
        with pytest.raises(ValueError):
            kb.replace_text("word " * 400_000, key="note", replacing=initial.revision_id)
        assert kb.document("note") == initial
        assert kb.cypher("MATCH (p:Chunk) RETURN p.text AS text").records == [
            {"text": "Stable note."}
        ]
