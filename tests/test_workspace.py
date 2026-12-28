"""Local ownership, replay and source clocks on a real temporary LMDB graph."""

from datetime import UTC, datetime, timedelta

import pytest

from synirmos import KnowledgeBase
from synirmos.core.context import ContextRequest
from synirmos.core.graph import ApprovalStatus, ReadView
from synirmos.storage.composition import open_graph_store
from synirmos.storage.document import document_profile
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


def test_unrecognized_and_redirected_roots_fail_closed(tmp_path):
    raw_graph = tmp_path / "raw-graph"
    with open_graph_store(raw_graph, profile=document_profile(), run_id="raw"):
        pass
    before = set(raw_graph.iterdir())
    with pytest.raises(ValueError, match="local workspace"), KnowledgeBase.open(raw_graph):
        pytest.fail("adopted an existing unmarked store")
    assert set(raw_graph.iterdir()) == before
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
    (local / "graph").symlink_to(raw_graph, target_is_directory=True)
    with pytest.raises(ValueError, match="intact"), KnowledgeBase.open(local):
        pytest.fail("followed a redirected graph")
    (local / "graph").unlink()
    (tmp_path / "moved").rename(local / "graph")
    (local / ".synirmos-local-v2").write_text("0" * 32)
    with pytest.raises(ValueError, match="intact"), KnowledgeBase.open(local):
        pytest.fail("opened mismatched store")


def test_local_workspace_uses_neutral_view_and_commits_without_actor_fields(tmp_path):
    with KnowledgeBase.open(tmp_path) as kb:
        doc = kb.ingest_text("Committed local text", key="note").document
        with kb._read_at(doc.observed_at) as reader:
            view = reader.scope
            assert type(view) is ReadView
            request = ContextRequest(subject_id="lookup", scope=view)
            assert ContextRequest.model_validate_json(request.model_dump_json()).scope == view
            assert set(view.model_dump()) == {"schema_version", "snapshot", "limits"}
            assert doc.document_id in {row.entity_id for row in reader.read(request).entities}
        commit = kb.graph._db.temporal.get_temporal_commit(view.snapshot.commit_horizon)
        assert "principal_id" not in commit.metadata
        assert "authorization_fingerprint" not in commit.metadata


def test_legacy_workspace_is_refused_without_modification(tmp_path):
    with KnowledgeBase.open(tmp_path) as kb:
        kb.ingest_text("Existing text", key="note")
    for root in (tmp_path, tmp_path / "graph"):
        (root / ".synirmos-local-v2").rename(root / ".synirmos-local-v1")
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="Unsupported local workspace v1"):
        with KnowledgeBase.open(tmp_path):
            pytest.fail("opened an old local format")
    assert before == {
        p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()
    }
    # Even if only graph/.synirmos-local-v1 exists, refuse with the v1 message.
    (tmp_path / ".synirmos-local-v1").unlink()
    with pytest.raises(ValueError, match="Unsupported local workspace v1"):
        with KnowledgeBase.open(tmp_path):
            pytest.fail("opened partial v1 workspace")
