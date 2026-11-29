"""LangChain recursive partition adapter with unambiguous original-byte spans."""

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

    def __init__(self, settings: ChunkingSettings | None = None) -> None:
        settings = settings or ChunkingSettings()
        self.settings = settings
        self.artifact = ArtifactSpec(
            implementation="synirmos.parsing.chunking:LangChainChunker",
            implementation_version="1",
            config_fingerprint=json_fingerprint(
                {
                    "settings": settings.model_dump(mode="json"),
                    "library": "langchain-text-splitters",
                    "library_version": version("langchain-text-splitters"),
                    "algorithm": "recursive-partition-prefix-overlap-v1",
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
        # split_text returns a list: bounded source size limits its input, but
        # this adapter does not claim streaming library internals or hard RSS.
        pieces = self._splitter.split_text(decoded.text)
        if len(pieces) > self.settings.max_chunks:
            raise DocumentLimitError("Chunk output exceeds max_chunks")
        cursor = 0
        for piece in pieces:
            end = cursor + len(piece)
            if not piece or decoded.text[cursor:end] != piece:
                raise ValueError("Splitter did not preserve an exact sequential source partition")
            cursor = end
        if cursor != len(decoded.text):
            raise ValueError("Splitter omitted source content")
        cursor = 0
        for piece in pieces:
            end = cursor + len(piece)
            start = max(0, cursor - self.settings.overlap_characters)
            span = decoded.span(start, end)
            yield ChunkOccurrence(
                chunk=ChunkContent(
                    content=ContentReference.from_bytes(data[span.start : span.end]),
                    chunker=self.artifact,
                ),
                span=span,
            )
            cursor = end
