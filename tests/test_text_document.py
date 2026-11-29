"""Explicit acquisition, frozen replay and bounded source/reader conformance."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from synirmos.core.contracts import SourceKey
from synirmos.core.documents import (
    ContentReference,
    DocumentLimitError,
    DocumentLimits,
    TextDocument,
)
from synirmos.core.ports.documents import ContentReader, DocumentSource
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.sources.text_document import (
    CapturedDocument,
    TextDocumentSource,
    capture_bytes,
    capture_file,
    capture_text,
)

NOW = datetime(2026, 11, 28, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)


def document(key="one", source="documents:test"):
    return TextDocument(key=SourceKey(source_instance=source, native_key=key))


def test_bytes_text_retries_origins_and_observations():
    body = "\ufeff# Café\r\n\r\nSame. Same.\n"
    a = capture_text(body, document=document(), timing=TIMING, media_type="text/markdown")
    assert a.data == body.encode()
    assert a == capture_bytes(
        a.data, document=document(), timing=TIMING, media_type="text/markdown"
    )
    b = capture_text(body, document=document("two"), timing=TIMING)
    assert a.revision.content == b.revision.content
    assert a.revision.revision_id != b.revision.revision_id
    later = TIMING.model_copy(
        update={"observed_at": NOW + timedelta(days=1), "info_horizon": NOW + timedelta(days=1)}
    )
    assert (
        capture_bytes(a.data, document=document(), timing=later).revision.revision_id
        != a.revision.revision_id
    )
    with pytest.raises(ValueError, match="historical"):
        capture_bytes(
            a.data,
            document=document(),
            timing=TIMING.model_copy(update={"observed_at": NOW + timedelta(days=1)}),
        )


def test_input_bounds_integrity_and_no_silent_decoding():
    captured = capture_bytes(b"\xff\x00", document=document(), timing=TIMING)
    assert captured.data == b"\xff\x00"  # parser, not acquisition, decides decoding
    with pytest.raises(TypeError):
        capture_bytes("not bytes", document=document(), timing=TIMING)
    with pytest.raises(TypeError):
        CapturedDocument(captured.revision, bytearray(captured.data))
    with pytest.raises(ValueError, match="match"):
        CapturedDocument(captured.revision, b"changed")
    with pytest.raises(DocumentLimitError):
        capture_bytes(
            b"123", document=document(), timing=TIMING, limits=DocumentLimits(max_content_bytes=2)
        )
    empty = capture_text("", document=document(), timing=TIMING)
    source = TextDocumentSource("documents:test", (empty,))
    assert source.read(empty.revision.content, max_bytes=0) == b""


def test_frozen_file_capture_replays_without_file_access(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    path = tmp_path / "sub/one.md"
    path.write_bytes(b"# original\r\n")
    captured = capture_file(tmp_path, "sub/one.md", document=document(), timing=TIMING)
    source = TextDocumentSource("documents:test", (captured,))
    assert isinstance(source, DocumentSource) and isinstance(source, ContentReader)
    path.write_text("changed")
    monkeypatch.setattr(Path, "open", lambda *a, **k: pytest.fail("reopened file"))
    assert source.capture(native_keys=("one",), limits=DocumentLimits()).revisions == (
        captured.revision,
    )
    assert source.read(captured.revision.content, max_bytes=100) == b"# original\r\n"


@pytest.mark.parametrize("path", ["", ".", "../outside", "sub/../one", "/etc/passwd", "./one"])
def test_file_boundaries_are_explicit(tmp_path, path):
    with pytest.raises(ValueError):
        capture_file(tmp_path, path, document=document(), timing=TIMING)


def test_files_refuse_symlinks_directories_and_oversized_inputs(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "one").write_bytes(b"1234")
    (root / "link").symlink_to(root / "one")
    (root / "dirlink").symlink_to(root, target_is_directory=True)
    (root / "directory").mkdir()
    for path in ("link", "dirlink/one"):
        with pytest.raises(OSError):
            capture_file(root, path, document=document(), timing=TIMING)
    linked_root = tmp_path / "linked-root"
    linked_root.symlink_to(root, target_is_directory=True)
    with pytest.raises(OSError):
        capture_file(linked_root, "one", document=document(), timing=TIMING)
    with pytest.raises(ValueError, match="regular"):
        capture_file(root, "directory", document=document(), timing=TIMING)
    with pytest.raises(DocumentLimitError):
        capture_file(
            root,
            "one",
            document=document(),
            timing=TIMING,
            limits=DocumentLimits(max_content_bytes=3),
        )
    with pytest.raises(FileNotFoundError):
        capture_file(root, "missing", document=document(), timing=TIMING)


def test_manifest_paging_is_bounded_and_cursor_bound_to_capture_selection_limits():
    captures = tuple(
        capture_text("same", document=document(str(i)), timing=TIMING) for i in range(3)
    )
    source = TextDocumentSource("documents:test", captures)
    limits = DocumentLimits(max_revisions=2, max_content_bytes=8)
    first = source.capture(native_keys=("0", "1", "2"), limits=limits)
    assert len(first.revisions) == 2 and first.continuation
    second = source.capture(
        native_keys=("0", "1", "2"), limits=limits, continuation=first.continuation
    )
    assert second.revisions == (captures[2].revision,) and second.continuation is None
    assert source.capture(native_keys=(), limits=limits).revisions == ()
    for cursor in (
        "bad",
        first.continuation.rsplit(":", 1)[0] + ":0",
        first.continuation.rsplit(":", 1)[0] + ":9",
    ):
        with pytest.raises(ValueError, match="Continuation"):
            source.capture(native_keys=("0", "1", "2"), limits=limits, continuation=cursor)
    for keys, cap in ((("2", "1", "0"), limits), (("0", "1", "2"), DocumentLimits())):
        with pytest.raises(ValueError, match="Continuation"):
            source.capture(native_keys=keys, limits=cap, continuation=first.continuation)
    changed = TextDocumentSource(
        "documents:test",
        (*captures[:2], capture_text("different", document=document("2"), timing=TIMING)),
    )
    with pytest.raises(ValueError, match="Continuation"):
        changed.capture(native_keys=("0", "1", "2"), limits=limits, continuation=first.continuation)
    assert (
        len(
            source.capture(
                native_keys=("0", "1"), limits=DocumentLimits(max_content_bytes=4)
            ).revisions
        )
        == 1
    )
    with pytest.raises(DocumentLimitError):
        source.capture(native_keys=("0",), limits=DocumentLimits(max_content_bytes=3))
    with pytest.raises(ValueError, match="duplicate"):
        source.capture(native_keys=("0", "0"), limits=limits)
    with pytest.raises(KeyError):
        source.capture(native_keys=("unknown",), limits=limits)


def test_manifest_and_reader_fail_closed_on_missing_mismatched_or_excess_content():
    captured = capture_text("one", document=document(), timing=TIMING)
    source = TextDocumentSource("documents:test", (captured,))
    assert source.read(captured.revision.content, max_bytes=3) == b"one"
    with pytest.raises(DocumentLimitError):
        source.read(captured.revision.content, max_bytes=2)
    with pytest.raises(ValueError):
        source.read(captured.revision.content, max_bytes=-1)
    with pytest.raises(KeyError):
        source.read(ContentReference.from_bytes(b"unknown"), max_bytes=100)
    with pytest.raises(ValueError, match="match"):
        source.read(captured.revision.content.model_copy(update={"byte_length": 2}), max_bytes=100)
    with pytest.raises(ValueError, match="another source"):
        TextDocumentSource("other", (captured,))
    with pytest.raises(ValueError, match="blank"):
        TextDocumentSource(" ", ())
    with pytest.raises(DocumentLimitError):
        TextDocumentSource(
            "documents:test", (captured,), limits=DocumentLimits(max_content_bytes=2)
        )
    duplicate = capture_text("two", document=document(), timing=TIMING)
    with pytest.raises(ValueError, match="one observation"):
        TextDocumentSource("documents:test", (captured, duplicate))


def test_file_change_during_capture_is_explicit_and_manifest_count_is_bounded(
    tmp_path, monkeypatch
):
    import os

    (tmp_path / "one").write_bytes(b"one")
    original = os.fstat
    calls = []

    def changed(descriptor):
        value = original(descriptor)
        calls.append(value)
        return SimpleNamespace(
            st_mode=value.st_mode,
            st_size=value.st_size,
            st_mtime_ns=value.st_mtime_ns + len(calls),
            st_ctime_ns=value.st_ctime_ns,
        )

    monkeypatch.setattr(os, "fstat", changed)
    with pytest.raises(ValueError, match="changed during"):
        capture_file(tmp_path, "one", document=document(), timing=TIMING)
    captures = tuple(
        capture_text("one", document=document(str(i)), timing=TIMING) for i in range(2)
    )
    with pytest.raises(DocumentLimitError):
        TextDocumentSource("documents:test", captures, limits=DocumentLimits(max_revisions=1))
