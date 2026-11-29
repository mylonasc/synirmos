"""Thin document run composition over existing capture/parse/chunk/mapping pieces."""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib.metadata import version

from ..core.contracts import json_fingerprint
from ..core.documents import ChunkOccurrence, DocumentLimits, DocumentRevision
from ..core.models import CoverageGap, CoverageStatus
from ..core.parsing import ParsedDocument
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
    revisions: tuple[DocumentRevision, ...]
    parsed: tuple[ParsedDocument, ...]
    chunks: tuple[tuple[ChunkOccurrence, ...], ...]
    config_fingerprint: str
    continuation: str | None = None
    gaps: tuple[CoverageGap, ...] = ()

    @property
    def status(self) -> CoverageStatus:
        return CoverageStatus.PARTIAL if self.continuation or self.gaps else CoverageStatus.COMPLETE


def run_standalone(
    source: TextDocumentSource, config: DocumentRunConfig, *, continuation: str | None = None
) -> DocumentRun:
    """Process one bounded page; expose a configuration/frozen-source-bound resume.

    This is not a persistent cumulative run ledger. Callers must retain the
    same frozen source/configuration and persist usage before resuming work.
    """
    if source.source_instance != config.source_instance:
        raise ValueError("Source instance does not match the run config")
    parser, chunker = TextParser(config.parsing), LangChainChunker(config.chunking)
    binding = json_fingerprint(
        {
            "format": "document-run-v2",
            "source_instance": config.source_instance,
            "native_keys": list(config.native_keys),
            "limits": config.limits.model_dump(mode="json"),
            "max_bytes": config.max_bytes,
            "parsing": config.parsing.model_dump(mode="json"),
            "parser": "synirmos.parsing.text:TextParser-v1",
            "markdown_it_version": version("markdown-it-py"),
            "chunker": chunker.artifact.model_dump(mode="json"),
        }
    )
    source_continuation = None
    if continuation is not None:
        if not isinstance(continuation, str):
            raise ValueError("Continuation must be a document run token")
        prefix, separator, source_continuation = continuation.partition("|")
        if not separator or prefix != binding or not source_continuation:
            raise ValueError("Continuation does not match this document run configuration")
    page = source.capture(
        native_keys=config.native_keys, limits=config.limits, continuation=source_continuation
    )
    revisions, parsed_docs, chunk_groups = [], [], []
    for revision in page.revisions:
        data = source.read(revision.content, max_bytes=config.max_bytes)
        parsed = parser.parse(revision, data)
        chunk_groups.append(tuple(chunker.chunk(revision, data)))
        revisions.append(revision)
        parsed_docs.append(parsed)
    gaps = tuple(page.gaps)
    if page.continuation is not None:
        gaps += (
            CoverageGap(
                code="document-run-truncated",
                status=CoverageStatus.PARTIAL,
                source=config.source_instance,
                retryable=True,
                message="Capture page is incomplete; resume with DocumentRun.continuation",
            ),
        )
    return DocumentRun(
        revisions=tuple(revisions),
        parsed=tuple(parsed_docs),
        chunks=tuple(chunk_groups),
        config_fingerprint=binding,
        continuation=None if page.continuation is None else f"{binding}|{page.continuation}",
        gaps=gaps,
    )


def mapping_items(run: DocumentRun, mapper: DocumentMapper, data_by_revision: dict) -> tuple:
    items = []
    for revision, parsed, chunks in zip(run.revisions, run.parsed, run.chunks, strict=True):
        items.extend(
            list(mapper.project(revision, parsed, chunks, data_by_revision[revision.revision_id]))
        )
    return tuple(items)


__all__ = ["DocumentRun", "DocumentRunConfig", "mapping_items", "run_standalone"]
