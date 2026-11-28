"""Thin document run composition over existing capture/parse/chunk/mapping pieces."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..core.documents import DocumentLimits
from ..parsing.chunking import ChunkingSettings, LangChainChunker
from ..parsing.text import ParsingSettings, TextParser
from ..sources.text_document import TextDocumentSource
from ..storage.mappings.document import DocumentMapper


@dataclass(frozen=True)
class DocumentRunConfig:
    source_instance: str
    native_keys: tuple[str, ...]
    limits: DocumentLimits = field(default_factory=DocumentLimits)
    chunking: ChunkingSettings = field(default_factory=ChunkingSettings)
    parsing: ParsingSettings = field(default_factory=ParsingSettings)
    max_bytes: int = 2 * 1024 * 1024


@dataclass(frozen=True)
class DocumentRun:
    revisions: tuple
    parsed: tuple
    chunks: tuple[tuple, ...]
    gaps: tuple = ()


def run_standalone(source: TextDocumentSource, config: DocumentRunConfig) -> DocumentRun:
    if source.source_instance != config.source_instance:
        raise ValueError("Source instance does not match the run config")
    parser, chunker = TextParser(config.parsing), LangChainChunker(config.chunking)
    page = source.capture(native_keys=config.native_keys, limits=config.limits)
    revisions, parsed_docs, chunk_groups = [], [], []
    for revision in page.revisions:
        data = source.read(revision.content, max_bytes=config.max_bytes)
        parsed = parser.parse(revision, data)
        chunk_groups.append(tuple(chunker.chunk(revision, data)))
        revisions.append(revision)
        parsed_docs.append(parsed)
    return DocumentRun(
        revisions=tuple(revisions),
        parsed=tuple(parsed_docs),
        chunks=tuple(chunk_groups),
        gaps=tuple(page.gaps),
    )


def mapping_items(run: DocumentRun, mapper: DocumentMapper, data_by_revision: dict) -> tuple:
    items = []
    for revision, parsed, chunks in zip(run.revisions, run.parsed, run.chunks, strict=True):
        items.extend(
            list(mapper.project(revision, parsed, chunks, data_by_revision[revision.revision_id]))
        )
    return tuple(items)


__all__ = ["DocumentRun", "DocumentRunConfig", "mapping_items", "run_standalone"]
