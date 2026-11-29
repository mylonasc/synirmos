"""A bounded run page is explicitly incomplete and resumes frozen configuration."""

from dataclasses import replace

import pytest

from synirmos.core.contracts import SourceKey
from synirmos.core.documents import DocumentLimits, TextDocument
from synirmos.parsing.chunking import ChunkingSettings
from synirmos.parsing.text import ParsingSettings
from synirmos.runtime.documents import DocumentRunConfig, run_standalone
from synirmos.sources.text_document import TextDocumentSource, capture_text
from tests.test_document_run import TIMING


def frozen():
    captures = tuple(
        capture_text(
            "text",
            document=TextDocument(key=SourceKey(source_instance="docs:test", native_key=k)),
            timing=TIMING,
        )
        for k in "abc"
    )
    source = TextDocumentSource("docs:test", captures)
    config = DocumentRunConfig(
        source_instance="docs:test",
        native_keys=tuple("abc"),
        limits=DocumentLimits(max_revisions=1),
    )
    return captures, source, config


def test_bounded_pages_are_resumable_without_silent_omission_or_duplication():
    captures, source, config = frozen()
    runs = [run_standalone(source, config)]
    assert runs[0].status == "partial" and runs[0].continuation and runs[0].gaps
    while runs[-1].continuation is not None:
        # Reconstruct the source from frozen captures as after a process restart.
        source = TextDocumentSource("docs:test", captures)
        runs.append(run_standalone(source, config, continuation=runs[-1].continuation))
    assert [r.document.key.native_key for run in runs for r in run.revisions] == list("abc")
    assert runs[-1].status == "complete" and not runs[-1].gaps
    assert len({run.config_fingerprint for run in runs}) == 1
    again = run_standalone(source, config, continuation=runs[0].continuation)
    assert again == runs[1]


def test_byte_bounded_capture_pages_also_preserve_continuation():
    _, source, config = frozen()
    config = replace(config, limits=DocumentLimits(max_content_bytes=4))
    first = run_standalone(source, config)
    assert len(first.revisions) == 1 and first.status == "partial"
    second = run_standalone(source, config, continuation=first.continuation)
    assert second.revisions[0].document.key.native_key == "b"


@pytest.mark.parametrize(
    "changes",
    [
        {"native_keys": ("b", "a", "c")},
        {"max_bytes": 4},
        {"parsing": ParsingSettings(max_sections=1)},
        {"chunking": ChunkingSettings(chunk_characters=20, overlap_characters=2)},
        {"limits": DocumentLimits(max_revisions=2)},
    ],
)
def test_resume_rejects_changed_configuration_before_capture(monkeypatch, changes):
    _, source, config = frozen()
    first = run_standalone(source, config)

    def forbidden(**kwargs):
        pytest.fail("capture called with a mismatched run cursor")

    monkeypatch.setattr(source, "capture", forbidden)
    with pytest.raises(ValueError, match="configuration"):
        run_standalone(source, replace(config, **changes), continuation=first.continuation)


@pytest.mark.parametrize("token", [42, "not:cursor", "wrong|cursor", "wrong|"])
def test_malformed_run_tokens_fail_explicitly(token):
    _, source, config = frozen()
    with pytest.raises(ValueError, match="Continuation"):
        run_standalone(source, config, continuation=token)


def test_changed_frozen_capture_cannot_reuse_old_cursor():
    captures, source, config = frozen()
    first = run_standalone(source, config)
    changed = capture_text("changed", document=captures[1].revision.document, timing=TIMING)
    other = TextDocumentSource("docs:test", (captures[0], changed, captures[2]))
    with pytest.raises(ValueError, match="frozen source"):
        run_standalone(other, config, continuation=first.continuation)


def test_explicit_empty_selection_is_complete():
    _, source, config = frozen()
    result = run_standalone(source, replace(config, native_keys=()))
    assert result.revisions == result.parsed == result.chunks == ()
    assert result.status == "complete" and result.continuation is None
