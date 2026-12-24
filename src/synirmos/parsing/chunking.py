"""LangChain recursive partition adapter with unambiguous original-byte spans."""

from bisect import bisect_left
from collections.abc import Iterator
from importlib.metadata import version
from typing import Self

from langchain_text_splitters import RecursiveCharacterTextSplitter
from pydantic import Field, StrictInt, model_validator

from ..core.contracts import ArtifactSpec, ContractModel, json_fingerprint
from ..core.documents import (
    ChunkContent,
    ChunkOccurrence,
    ContentReference,
    DocumentLimitError,
    DocumentRevision,
)
from ..core.ports.documents import DocumentParser
from .text import decode_utf8


class ChunkingSettings(ContractModel):
    max_input_bytes: StrictInt = Field(default=2 * 1024 * 1024, ge=1)
    chunk_characters: StrictInt = Field(default=1200, ge=1)
    overlap_characters: StrictInt = Field(default=120, ge=0)
    max_chunks: StrictInt = Field(default=10_000, ge=1)

    @model_validator(mode="after")
    def valid_overlap(self) -> Self:
        if self.overlap_characters >= self.chunk_characters:
            raise ValueError("overlap_characters must be smaller than chunk_characters")
        return self


class LangChainChunker:
    """Reuse recursive splitting, not LangChain Document IDs or guessed offsets.

    The library partitions without overlap or whitespace stripping. Each piece
    must match the next exact source slice. We then prepend at most the requested
    preceding characters, giving deterministic exact overlap and bounded chunk
    length even in repeated text. Character limits are not model token limits.
    """

    def __init__(
        self,
        settings: ChunkingSettings | None = None,
        *,
        section_parser: DocumentParser | None = None,
    ) -> None:
        settings = settings or ChunkingSettings()
        self.settings = settings
        self._section_parser = section_parser
        self.artifact = ArtifactSpec(
            implementation="synirmos.parsing.chunking:LangChainChunker",
            implementation_version="1",
            config_fingerprint=json_fingerprint(
                {
                    "settings": settings.model_dump(mode="json"),
                    "library": "langchain-text-splitters",
                    "library_version": version("langchain-text-splitters"),
                    # Section alignment changes the emitted partitions, so it is
                    # part of the chunker's own identity: hosts fingerprinting
                    # runs by ``chunker.artifact`` must not collide the two modes
                    # (Refs #119). The exact section parser fingerprint is bound
                    # into each emitted chunk artifact during ``chunk()``.
                    "algorithm": (
                        "reset-partition-and-overlap-at-section-starts-v2"
                        if section_parser is not None
                        else "recursive-partition-prefix-overlap-v1"
                    ),
                    "section_parser": section_parser is not None,
                    "source_map": "utf8-original-bytes-v1",
                    "separators": ["\n\n", "\n", " ", ""],
                    "strip_whitespace": False,
                    "keep_separator": "start",
                    "tokenizer": None,
                }
            ),
        )
        self._splitter = RecursiveCharacterTextSplitter(
            separators=["\n\n", "\n", " ", ""],
            keep_separator="start",
            strip_whitespace=False,
            chunk_size=settings.chunk_characters - settings.overlap_characters,
            chunk_overlap=0,
        )

    def chunk(self, revision: DocumentRevision, data: bytes) -> Iterator[ChunkOccurrence]:
        decoded = decode_utf8(revision, data, max_bytes=self.settings.max_input_bytes)
        artifact = self.artifact
        boundaries = [0]
        if self._section_parser is not None:
            parsed = self._section_parser.parse(revision, data)
            if parsed.truncated or parsed.text_span != decoded.span(0, len(decoded.text)):
                raise ValueError(
                    "Section-aligned chunking requires a complete parse of this revision"
                )
            whole_end = decoded.span(0, len(decoded.text)).end
            expected_end: int | None = None
            for section in parsed.sections:
                offset = bisect_left(decoded.byte_offsets, section.span.start)
                if not (
                    boundaries[-1] <= offset < len(decoded.text)
                    and decoded.byte_offsets[offset] == section.span.start
                ):
                    raise ValueError("Invalid section boundary for UTF-8 chunking")
                end = bisect_left(decoded.byte_offsets, section.span.end)
                if not (
                    offset < end <= len(decoded.text)
                    and decoded.byte_offsets[end] == section.span.end
                ):
                    raise ValueError("Invalid section boundary for UTF-8 chunking")
                # Chunks must never straddle a section end, so custom parsers
                # must describe a contiguous, non-overlapping cover of the
                # parsed text after any preamble (Refs #119).
                if expected_end is not None and section.span.start != expected_end:
                    raise ValueError(
                        "Section-aligned chunking requires contiguous non-overlapping sections"
                    )
                expected_end = section.span.end
                if offset > boundaries[-1]:
                    boundaries.append(offset)
            if expected_end is not None and expected_end != whole_end:
                raise ValueError(
                    "Section-aligned chunking requires contiguous non-overlapping sections"
                )
            artifact = ArtifactSpec(
                implementation=self.artifact.implementation,
                implementation_version=self.artifact.implementation_version,
                config_fingerprint=json_fingerprint(
                    {
                        "base_chunker": self.artifact.fingerprint,
                        "section_parser": parsed.parser.fingerprint,
                        "algorithm": "reset-partition-and-overlap-at-section-starts-v2",
                    }
                ),
            )
        boundaries.append(len(decoded.text))
        # split_text returns a list: bounded source size limits its input, but
        # this adapter does not claim streaming library internals or hard RSS.
        ranges = []
        for first, last in zip(boundaries, boundaries[1:], strict=False):
            pieces = self._splitter.split_text(decoded.text[first:last])
            if len(ranges) + len(pieces) > self.settings.max_chunks:
                raise DocumentLimitError("Chunk output exceeds max_chunks")
            cursor = first
            for piece in pieces:
                end = cursor + len(piece)
                if not piece or end > last or decoded.text[cursor:end] != piece:
                    raise ValueError(
                        "Splitter did not preserve an exact sequential source partition"
                    )
                ranges.append((max(first, cursor - self.settings.overlap_characters), end))
                cursor = end
            if cursor != last:
                raise ValueError("Splitter omitted source content")
        for start, end in ranges:
            span = decoded.span(start, end)
            yield ChunkOccurrence(
                chunk=ChunkContent(
                    content=ContentReference.from_bytes(data[span.start : span.end]),
                    chunker=artifact,
                ),
                span=span,
            )
