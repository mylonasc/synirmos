"""D5 pure projections: captured commit/work-item/path objects as document views."""

import pytest

from synirmos.sources.projections import (
    commit_message_document,
    repository_path_document,
    work_item_body_document,
)


def test_commit_message_projection_is_stable_and_bound():
    first = commit_message_document(source_instance="repo:example", sha="a" * 40)
    assert first == commit_message_document(source_instance="repo:example", sha="a" * 40)
    assert first.origin.source_entity_id == "a" * 40
    assert first.origin.field == "message"
    assert first.origin.source_version == "a" * 40
    other = commit_message_document(source_instance="repo:example", sha="b" * 40)
    assert other.document_id != first.document_id
    with pytest.raises(ValueError, match="nonblank"):
        commit_message_document(source_instance="repo:example", sha="  ")
    with pytest.raises(ValueError, match="nonblank"):
        commit_message_document(source_instance="  ", sha="a" * 40)


def test_work_item_body_projection_returns_none_when_absent():
    assert (
        work_item_body_document(
            source_instance="hub:example",
            number=10,
            kind="issue",
            body=None,
            source_hash="h",
        )
        is None
    )
    doc = work_item_body_document(
        source_instance="hub:example",
        number=10,
        kind="pull_request",
        body="Fix it",
        source_hash="h",
    )
    assert doc.origin.field == "body"
    assert doc.origin.source_version == "h"
    assert doc == work_item_body_document(
        source_instance="hub:example",
        number=10,
        kind="pull_request",
        body="Changed",
        source_hash="h",
    )
    with pytest.raises(ValueError, match="kind"):
        work_item_body_document(
            source_instance="hub:example",
            number=10,
            kind="discussion",
            body="x",
            source_hash="h",
        )


def test_repository_path_projection_binds_commit_without_fetching():
    doc = repository_path_document(
        source_instance="repo:example", commit_sha="c" * 40, path="docs/guide.md"
    )
    assert doc.origin.source_entity_id == "c" * 40
    assert doc.origin.source_version == "c" * 40
    assert doc.title == "docs/guide.md"
    with pytest.raises(ValueError, match="relative path"):
        repository_path_document(
            source_instance="repo:example", commit_sha="c" * 40, path="/absolute"
        )
