"""Captured studio documents with render-ready character geometry.

Every document is an immutable capture plus a parsed structure and deterministic
chunks produced by the library adapters. The browser works in character offsets
while authoritative spans stay in UTF-8 bytes, so this module owns the only
byte-to-character mapping used by the studio.
"""

from __future__ import annotations

import bisect
import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from synirmos.core.contracts import SourceKey
from synirmos.core.documents import DocumentRevision, SourceSpan, TextDocument
from synirmos.core.parsing import ParsedDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import ParsingSettings, TextParser, decode_utf8
from synirmos.sources.text_document import CapturedDocument, capture_text

from .config import MAX_TEXT_CHARS
from .models import ChunkingConfig

STUDIO_SOURCE = "kg-studio:upload"
STUDIO_COLLECTION = "kg-studio:documents"


@dataclass(frozen=True, slots=True)
class StudioChunk:
    """One renderable chunk with exact source coordinates."""

    id: str
    index: int
    char_start: int
    char_end: int
    byte_start: int
    byte_end: int
    heading: str | None
    slug: str | None
    text: str

    def span(self, revision: DocumentRevision) -> SourceSpan:
        return SourceSpan(
            revision_id=revision.revision_id,
            content=revision.content,
            start=self.byte_start,
            end=self.byte_end,
        )


@dataclass(frozen=True, slots=True)
class ManualAnnotation:
    """Review-only annotation; distinct from extracted proposals."""

    id: str
    action: str
    created_at: str
    payload: dict[str, Any]


@dataclass(slots=True)
class StudioDocument:
    id: str
    title: str
    media_type: str
    data: bytes
    text: str
    revision: DocumentRevision
    parsed: ParsedDocument
    chunks: tuple[StudioChunk, ...]
    byte_offsets: tuple[int, ...]
    annotations: list[ManualAnnotation] = field(default_factory=list)
    created_at: str = ""

    # -- geometry -----------------------------------------------------------

    def char_range(self, byte_start: int, byte_end: int) -> tuple[int, int]:
        """Map an authoritative byte span to browser character offsets."""

        start = bisect.bisect_left(self.byte_offsets, byte_start)
        end = bisect.bisect_left(self.byte_offsets, byte_end)
        return max(0, start), max(0, end)

    def byte_range(self, char_start: int, char_end: int) -> tuple[int, int]:
        return self.byte_offsets[char_start], self.byte_offsets[char_end]

    def chunk_for_char(self, char_start: int) -> StudioChunk | None:
        for chunk in self.chunks:
            if chunk.char_start <= char_start < chunk.char_end:
                return chunk
        return self.chunks[-1] if self.chunks else None

    # -- serialisation ------------------------------------------------------

    def info(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "media_type": self.media_type,
            "char_count": len(self.text),
            "byte_count": len(self.data),
            "chunk_count": len(self.chunks),
            "revision_id": self.revision.revision_id,
            "content_digest": self.revision.content.digest,
            "created_at": self.created_at,
            "annotations": [annotation_to_dict(item) for item in self.annotations],
        }

    def detail(self) -> dict[str, Any]:
        payload = self.info()
        payload.update(
            {
                "text": self.text,
                "chunks": [chunk_to_dict(chunk) for chunk in self.chunks],
                "sections": [
                    {
                        "ordinal": section.ordinal,
                        "heading": section.heading,
                        "level": section.level,
                        "slug": section.slug,
                        "char_start": self.char_range(section.span.start, section.span.end)[0],
                        "char_end": self.char_range(section.span.start, section.span.end)[1],
                    }
                    for section in self.parsed.sections
                ],
                "parser": {
                    "implementation": self.parsed.parser.implementation,
                    "version": self.parsed.parser.implementation_version,
                    "fingerprint": self.parsed.parser.config_fingerprint,
                },
            }
        )
        return payload


def chunk_to_dict(chunk: StudioChunk) -> dict[str, Any]:
    return {
        "id": chunk.id,
        "index": chunk.index,
        "char_start": chunk.char_start,
        "char_end": chunk.char_end,
        "byte_start": chunk.byte_start,
        "byte_end": chunk.byte_end,
        "heading": chunk.heading,
        "slug": chunk.slug,
        "text": chunk.text,
    }


def annotation_to_dict(annotation: ManualAnnotation) -> dict[str, Any]:
    return {
        "id": annotation.id,
        "action": annotation.action,
        "created_at": annotation.created_at,
        **annotation.payload,
    }


def _heading_for(parsed: ParsedDocument, char_start: int) -> tuple[str | None, str | None]:
    heading = None
    slug = None
    for section in parsed.sections:
        if section.span.start <= char_start:
            heading = section.heading or heading
            slug = section.slug or slug
        else:
            break
    return heading, slug


def _studio_id(revision: DocumentRevision) -> str:
    digest = hashlib.sha256(revision.revision_id.encode("utf-8")).hexdigest()[:16]
    return f"doc-{digest}"


def _manual_id() -> str:
    return f"anno-{secrets.token_hex(6)}"


def create_document(
    text: str,
    *,
    title: str,
    media_type: str,
    chunking: ChunkingConfig | None = None,
) -> StudioDocument:
    """Capture, parse and chunk one explicit UTF-8 text input."""

    if not text.strip():
        raise ValueError("document text must not be blank")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"document exceeds {MAX_TEXT_CHARS} characters")
    chunking = chunking or ChunkingConfig()
    captured = _capture(text, title=title, media_type=media_type)
    parsed = TextParser(ParsingSettings(max_input_bytes=MAX_TEXT_CHARS)).parse(
        captured.revision, captured.data
    )
    decoded = decode_utf8(captured.revision, captured.data, max_bytes=MAX_TEXT_CHARS)
    chunker = LangChainChunker(
        ChunkingSettings(
            max_input_bytes=MAX_TEXT_CHARS,
            chunk_characters=chunking.chunk_characters,
            overlap_characters=chunking.overlap_characters,
            max_chunks=chunking.max_chunks,
        )
    )
    occurrences = list(chunker.chunk(captured.revision, captured.data))
    if not occurrences:
        raise ValueError("chunking produced no chunks")
    chunks = []
    for index, occurrence in enumerate(occurrences):
        char_start = bisect.bisect_left(decoded.byte_offsets, occurrence.span.start)
        char_end = bisect.bisect_left(decoded.byte_offsets, occurrence.span.end)
        heading, slug = _heading_for(parsed, occurrence.span.start)
        chunks.append(
            StudioChunk(
                id=f"chunk-{index:03d}",
                index=index,
                char_start=char_start,
                char_end=char_end,
                byte_start=occurrence.span.start,
                byte_end=occurrence.span.end,
                heading=heading,
                slug=slug,
                text=decoded.text[char_start:char_end],
            )
        )
    document = StudioDocument(
        id=_studio_id(captured.revision),
        title=title.strip() or "Untitled document",
        media_type=media_type,
        data=captured.data,
        text=decoded.text,
        revision=captured.revision,
        parsed=parsed,
        chunks=tuple(chunks),
        byte_offsets=decoded.byte_offsets,
        created_at=datetime.now(UTC).isoformat(),
    )
    return document


def _capture(text: str, *, title: str, media_type: str) -> CapturedDocument:
    now = datetime.now(UTC)
    timing = RevisionTiming(
        valid=ValidInterval(start=now),
        observed_at=now,
        info_horizon=now,
    )
    key = SourceKey(
        source_instance=STUDIO_SOURCE,
        native_key=f"{title.strip() or 'document'}:{secrets.token_hex(6)}",
    )
    return capture_text(
        text,
        document=TextDocument(key=key, title=title.strip(), kind="text"),
        timing=timing,
        media_type=media_type,
    )


def add_mention_annotation(
    document: StudioDocument,
    *,
    name: str,
    class_id: str,
    char_start: int,
    char_end: int,
) -> ManualAnnotation:
    if not 0 <= char_start < char_end <= len(document.text):
        raise ValueError("annotation span is outside the document")
    quote = document.text[char_start:char_end]
    if quote != name:
        raise ValueError("annotation name must match the selected source text")
    annotation = ManualAnnotation(
        id=_manual_id(),
        action="add_mention",
        created_at=datetime.now(UTC).isoformat(),
        payload={
            "name": name,
            "class_id": class_id,
            "char_start": char_start,
            "char_end": char_end,
            "quote": quote,
            "source": "manual",
        },
    )
    document.annotations.append(annotation)
    return annotation


def add_relation_annotation(
    document: StudioDocument,
    *,
    subject_id: str,
    object_id: str,
    predicate_id: str,
    quote: str | None = None,
) -> ManualAnnotation:
    if subject_id == object_id:
        raise ValueError("a relation needs two different endpoints")
    annotation = ManualAnnotation(
        id=_manual_id(),
        action="add_relation",
        created_at=datetime.now(UTC).isoformat(),
        payload={
            "subject_id": subject_id,
            "object_id": object_id,
            "predicate_id": predicate_id,
            "quote": quote or "",
            "source": "manual",
        },
    )
    document.annotations.append(annotation)
    return annotation


def remove_annotation(document: StudioDocument, annotation_id: str) -> bool:
    before = len(document.annotations)
    document.annotations = [item for item in document.annotations if item.id != annotation_id]
    return len(document.annotations) != before
