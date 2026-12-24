"""Deterministic reusable chunks with byte-accurate spans, no substring guessing."""

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from synirmos.core.contracts import ArtifactSpec, SourceKey, json_fingerprint
from synirmos.core.documents import ChunkOccurrence, DocumentLimitError, TextDocument
from synirmos.core.parsing import ParsedDocument, TextSection
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import ParsingSettings, TextParser, decode_utf8
from synirmos.sources.text_document import capture_bytes

NOW = datetime(2026, 11, 28, tzinfo=UTC)


def capture(data, key="one", *, media_type="text/plain"):
    return capture_bytes(
        data,
        document=TextDocument(key=SourceKey(source_instance="text:test", native_key=key)),
        timing=RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW),
        media_type=media_type,
    )


@pytest.mark.parametrize(
    "body",
    [
        "",
        "\ufeff",
        "     ",
        "# Héading\r\n\r\nα 😀 β\r\n",
        "same " * 80,
        "字" * 100,
        "\ufeffa\rb\rc\n",
    ],
)
@pytest.mark.parametrize("overlap", [0, 4])
def test_exact_partition_overlap_unicode_crlf_bom_and_roundtrip(body, overlap):
    captured = capture(body.encode())
    chunker = LangChainChunker(ChunkingSettings(chunk_characters=20, overlap_characters=overlap))
    chunks = list(chunker.chunk(captured.revision, captured.data))
    assert chunks == list(chunker.chunk(captured.revision, captured.data))
    covered, previous_end = [], 3 if captured.data.startswith(b"\xef\xbb\xbf") else 0
    for item in chunks:
        assert ChunkOccurrence.model_validate_json(item.model_dump_json()) == item
        raw = item.span.extract(captured.data)
        item.chunk.content.verify(raw)
        assert len(raw.decode()) <= 20
        assert item.span.start <= previous_end < item.span.end
        covered.append(captured.data[previous_end : item.span.end])
        previous_end = item.span.end
    assert b"".join(covered) == captured.data[3 if body.startswith("\ufeff") else 0 :]
    if overlap and len(chunks) > 1:
        first, second = chunks[:2]
        assert (
            captured.data[second.span.start : first.span.end].decode()
            == first.span.extract(captured.data).decode()[-overlap:]
        )


def test_chunk_content_reuses_across_origins_but_occurrences_do_not():
    one, two = capture(b"same words", "one"), capture(b"same words", "two")
    chunker = LangChainChunker()
    a, b = list(chunker.chunk(one.revision, one.data)), list(chunker.chunk(two.revision, two.data))
    assert a[0].chunk.chunk_id == b[0].chunk.chunk_id
    assert a[0].occurrence_id != b[0].occurrence_id
    changed = LangChainChunker(ChunkingSettings(chunk_characters=1300))
    assert changed.artifact != chunker.artifact
    assert list(changed.chunk(one.revision, one.data))[0].chunk.chunk_id != a[0].chunk.chunk_id


def test_section_alignment_is_part_of_chunker_identity():
    """A section-aligned chunker must not collide with the default one (Refs #119).

    Hosts fingerprint runs by ``chunker.artifact``; the bound ``section_parser``
    changes the emitted partitions, so it belongs in the chunker's own identity.
    The exact section-parser fingerprint additionally rides on every emitted
    chunk artifact from ``chunk()``.
    """

    settings = ChunkingSettings()
    plain = LangChainChunker(settings)
    aligned = LangChainChunker(settings, section_parser=TextParser())
    assert aligned.artifact != plain.artifact
    captured = capture(
        b"# One\nfirst section text\n\n# Two\nsecond section text",
        media_type="text/markdown",
    )
    emitted = next(aligned.chunk(captured.revision, captured.data))
    # Per-chunk artifacts bind the parser fingerprint on top of the chunker spec.
    assert emitted.chunk.chunker != aligned.artifact
    assert emitted.chunk.chunker != plain.artifact


class _SpanParser:
    """Custom DocumentParser stub emitting fixed byte-span sections."""

    def __init__(self, spans):
        self._spans = spans

    def parse(self, revision, data):
        decoded = decode_utf8(revision, data, max_bytes=256 * 1024)
        return ParsedDocument(
            revision_id=revision.revision_id,
            content=revision.content,
            parser=ArtifactSpec(
                implementation="test:span-parser",
                implementation_version="1",
                config_fingerprint=json_fingerprint({"spans": [[s, e] for s, e in self._spans]}),
            ),
            text=decoded.text,
            text_span=decoded.span(0, len(decoded.text)),
            sections=tuple(
                TextSection(ordinal=i, span=decoded.span(start, end))
                for i, (start, end) in enumerate(self._spans)
            ),
        )


@pytest.mark.parametrize(
    "spans",
    [
        ((0, 5), (10, 20)),  # gap: a chunk would straddle the first section end
        ((0, 12), (10, 20)),  # overlap: starts are not a partition either
        ((0, 10),),  # tail: text after the last section end
    ],
    ids=["gap", "overlap", "tail"],
)
def test_section_aligned_chunking_rejects_non_contiguous_parsers(spans):
    """A chunk must never cross a section end, even for custom parsers (Refs #119)."""
    captured = capture(b"abcdefghij klmnopqrst", media_type="text/plain")
    chunker = LangChainChunker(section_parser=_SpanParser(spans))
    with pytest.raises(ValueError, match="contiguous non-overlapping"):
        list(chunker.chunk(captured.revision, captured.data))


def test_section_aligned_chunking_accepts_a_contiguous_custom_parser():
    data = b"first section\nsecond section\n"
    captured = capture(data, media_type="text/plain")
    chunker = LangChainChunker(
        ChunkingSettings(), section_parser=_SpanParser([(0, 14), (14, len(data))])
    )
    chunks = list(chunker.chunk(captured.revision, captured.data))
    assert chunks and all(c.chunk.content.byte_length > 0 for c in chunks)


def test_section_aligned_chunking_resets_overlap_and_keeps_exact_bytes():
    captured = capture(
        ("\ufeffPréface\r\n\r\n# Héading\r\n" + "same β " * 10 + "\r\n# Two\r\nβ").encode(),
        media_type="text/markdown",
    )
    parser = TextParser()
    parsed = parser.parse(captured.revision, captured.data)
    settings = ChunkingSettings(chunk_characters=32, overlap_characters=5)
    chunker = LangChainChunker(settings, section_parser=parser)
    chunks = list(chunker.chunk(captured.revision, captured.data))
    assert len(parsed.sections) == 3
    assert chunks == list(chunker.chunk(captured.revision, captured.data))
    assert chunks[0].chunk.chunker != LangChainChunker(settings).artifact
    for section in parsed.sections:
        group = [c for c in chunks if section.span.start <= c.span.start < section.span.end]
        cursor = section.span.start
        assert group[0].span.start == cursor
        rebuilt = b""
        for chunk in group:
            assert chunk.span.start <= cursor < chunk.span.end <= section.span.end
            chunk.chunk.content.verify(chunk.span.extract(captured.data))
            rebuilt += captured.data[cursor : chunk.span.end]
            cursor = chunk.span.end
        assert rebuilt == section.span.extract(captured.data)
    with pytest.raises(ValueError, match="complete parse"):
        next(
            LangChainChunker(section_parser=TextParser(ParsingSettings(max_sections=1))).chunk(
                captured.revision, captured.data
            )
        )
    with pytest.raises(DocumentLimitError, match="max_chunks"):
        next(
            LangChainChunker(ChunkingSettings(max_chunks=2), section_parser=parser).chunk(
                captured.revision, captured.data
            )
        )


def test_library_version_participates_in_artifact_identity(monkeypatch):
    from synirmos.core.ports.documents import DocumentChunker
    from synirmos.parsing import chunking

    baseline = LangChainChunker()
    assert isinstance(baseline, DocumentChunker)
    monkeypatch.setattr(chunking, "version", lambda name: "different-version")
    assert LangChainChunker().artifact != baseline.artifact


def test_decode_bounds_integrity_unsupported_encodings_and_invalid_spans():
    captured = capture(b"\xef\xbb\xbfA\r\n\xf0\x9f\x98\x80")
    decoded = decode_utf8(captured.revision, captured.data, max_bytes=10)
    assert decoded.text == "A\r\n😀"
    assert decoded.byte_offsets == (3, 4, 5, 6, 10)
    with pytest.raises(ValueError, match="outside"):
        decoded.span(0, 10)
    with pytest.raises(ValueError, match="nonnegative"):
        decode_utf8(captured.revision, captured.data, max_bytes=-1)
    with pytest.raises(DocumentLimitError):
        decode_utf8(captured.revision, captured.data, max_bytes=9)
    with pytest.raises(ValueError, match="match"):
        decode_utf8(captured.revision, b"changed", max_bytes=100)
    with pytest.raises(ValueError, match="UTF-8"):
        decode_utf8(
            captured.revision.model_copy(update={"encoding": "latin-1"}),
            captured.data,
            max_bytes=100,
        )
    bad = capture(b"\xff")
    with pytest.raises(UnicodeDecodeError):
        list(LangChainChunker().chunk(bad.revision, bad.data))


def test_chunk_limits_and_library_partition_fail_before_yielding_partial_output(monkeypatch):
    captured = capture(b"same " * 100)
    with pytest.raises(DocumentLimitError, match="max_bytes"):
        list(
            LangChainChunker(ChunkingSettings(max_input_bytes=10)).chunk(
                captured.revision, captured.data
            )
        )
    with pytest.raises(DocumentLimitError, match="max_chunks"):
        list(
            LangChainChunker(
                ChunkingSettings(chunk_characters=10, overlap_characters=0, max_chunks=1)
            ).chunk(captured.revision, captured.data)
        )
    chunker = LangChainChunker()
    for corrupt in (["same"], ["wrong"], [""], []):
        monkeypatch.setattr(chunker._splitter, "split_text", lambda text, result=corrupt: result)
        with pytest.raises(ValueError, match="Splitter"):
            next(chunker.chunk(captured.revision, captured.data))
    with pytest.raises(ValueError, match="smaller"):
        ChunkingSettings(chunk_characters=1, overlap_characters=1)


def test_capture_decode_chunk_pipeline_has_no_git_database_agent_or_model_imports():
    code = """
import sys
from synirmos.sources.text_document import capture_text, TextDocumentSource
from synirmos.parsing.chunking import LangChainChunker
for name in sys.modules:
    assert not name.startswith(("synirmos.sources.git", "synirmos.sources.github", "synirmos.storage", "synirmos.processing", "pygit2", "gestaltdb", "langchain_openai")), name
"""
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "src")),
        check=True,
    )
