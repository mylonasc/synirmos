"""Local ownership, replay and source clocks on a real temporary LMDB graph."""

from datetime import UTC, datetime, timedelta

import pytest

from synirmos import KnowledgeBase
from synirmos.core.graph import ApprovalStatus
from synirmos.governance import Synirmos
from synirmos.storage.errors import GraphClosedError


def test_capture_reopen_and_redelivery(tmp_path):
    text = "Αθήνα\r\nApollo"
    with KnowledgeBase.open(tmp_path) as kb:
        assert kb.document("guide") is None
        expected = kb.ingest_text(text, key="guide")
        assert expected.chunks == 1 and not expected.diagnostics
        assert expected.document.byte_length == len(text.encode())
        assert expected.document.approval is ApprovalStatus.PROPOSED
    with pytest.raises(GraphClosedError):
        kb.document("guide")
    with KnowledgeBase.open(tmp_path) as reopened:
        assert reopened.document("guide") == expected.document
        assert reopened.ingest_text(text, key="guide") == expected
        with pytest.raises(ValueError, match="already used"):
            reopened.ingest_text("different", key="guide")
        assert reopened.document("guide") == expected.document
        assert reopened.ingest_text(text, key="copy").document != expected.document
    assert not list(tmp_path.rglob("*.jsonl"))


def test_no_backdated_knowledge_or_clock_rewrite(tmp_path):
    start = datetime(2020, 1, 1, tzinfo=UTC)
    with KnowledgeBase.open(tmp_path / "new") as kb:
        doc = kb.ingest_text("Earlier", key="event", valid_from=start).document
        assert doc.valid_from == start < doc.observed_at
        assert kb.document("event", at=doc.observed_at - timedelta(microseconds=1)) is None
        assert kb.document("event", at=doc.observed_at) == doc
        with pytest.raises(ValueError, match="already used"):
            kb.ingest_text("Earlier", key="event", valid_from=start + timedelta(days=1))
        with pytest.raises(ValueError, match="future"):
            kb.ingest_text("Later", key="later", valid_from=datetime.max.replace(tzinfo=UTC))
        assert kb.document("later") is None


def test_unrecognized_governed_and_redirected_roots_fail_closed(tmp_path):
    governed = tmp_path / "governed"
    with Synirmos.open(governed):
        pass
    before = set(governed.iterdir())
    with pytest.raises(ValueError, match="local workspace"), KnowledgeBase.open(governed):
        pytest.fail("adopted an existing store")
    assert set(governed.iterdir()) == before
    local = tmp_path / "local"
    with KnowledgeBase.open(local):
        pass
    link = tmp_path / "link"
    link.symlink_to(local, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"), KnowledgeBase.open(link):
        pytest.fail("opened symlink")
    (local / "graph").rename(tmp_path / "moved")
    with pytest.raises(ValueError, match="intact"), KnowledgeBase.open(local):
        pytest.fail("silently recreated missing graph")
    (local / "graph").symlink_to(governed, target_is_directory=True)
    with pytest.raises(ValueError, match="intact"), KnowledgeBase.open(local):
        pytest.fail("followed a redirected graph")
    (local / "graph").unlink()
    (tmp_path / "moved").rename(local / "graph")
    (local / ".synirmos-local-v1").write_text("0" * 32)
    with pytest.raises(ValueError, match="intact"), KnowledgeBase.open(local):
        pytest.fail("opened mismatched store")
