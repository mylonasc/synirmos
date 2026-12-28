"""Shared capture-to-graph composition. Callers choose the scope and write status."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from ..core.contracts import SourceKey
from ..core.documents import ChunkOccurrence, DocumentRevision, SourceSpan, TextDocument
from ..core.extraction import ExtractionSubject
from ..core.graph import ApprovalStatus, Visibility, WriteLimits
from ..core.parsing import ParsedDocument, TextSection
from ..core.ports.documents import DocumentChunker, DocumentParser
from ..core.temporal import RevisionTiming
from ..parsing.chunking import ChunkingSettings, LangChainChunker
from ..parsing.text import TextParser
from ..sources.text_document import capture_bytes, capture_text
from .backends.gestaltdb import GestaltGraphStore
from .batches import iter_write_batches
from .mappings.document import DocumentMapper, chunk_evidence_ids, project_chunk_evidence
from .mappings.evidence import EvidenceMapper

if TYPE_CHECKING:
    from .write_policy import WritePolicy


@dataclass(frozen=True)
class IngestedDocument:
    """One captured, parsed and chunked document, reusable for byte-grounded extraction."""

    document_id: str
    revision: DocumentRevision
    data: bytes
    parsed: ParsedDocument
    chunks: tuple[ChunkOccurrence, ...]
    collection_id: str
    visibility: Visibility
    chunk_evidence_ids: Mapping[str, tuple[str, ...]]
    batches_written: int

    def subject(
        self,
        target: ChunkOccurrence | TextSection | SourceSpan | None = None,
        *,
        chunk_occurrence_id: str | None = None,
    ) -> ExtractionSubject:
        """Build a byte-grounded extraction subject for a chunk, section, or span."""
        occurrence_id = chunk_occurrence_id
        if isinstance(target, ChunkOccurrence):
            span = target.span
            if occurrence_id is None:
                occurrence_id = target.occurrence_id
        else:
            if target is None:
                span = self.parsed.text_span
            elif isinstance(target, TextSection):
                span = target.span
            elif isinstance(target, SourceSpan):
                span = target
            else:
                raise TypeError(
                    "target must be a ChunkOccurrence, TextSection, SourceSpan, or None"
                )
            if occurrence_id is None:
                covering = [
                    chunk.occurrence_id
                    for chunk in self.chunks
                    if chunk.span.start <= span.start and span.end <= chunk.span.end
                ]
                if len(covering) == 1:
                    occurrence_id = covering[0]
        return ExtractionSubject(
            revision=self.revision,
            span=span,
            text=span.extract(self.data).decode(self.revision.encoding),
            visibility=self.visibility,
            chunk_occurrence_id=occurrence_id,
        )


def ingest_document(
    store: GestaltGraphStore,
    key: str,
    title: str,
    body: str | bytes,
    *,
    source_instance: str,
    policy: WritePolicy | None = None,
    timing: RevisionTiming,
    parser: DocumentParser | None = None,
    chunker: DocumentChunker | None = None,
    run_id: str,
    approval: ApprovalStatus = ApprovalStatus.PROPOSED,
    media_type: str = "text/markdown",
    limits: WriteLimits | None = None,
    prepare_reads: bool = True,
    evidence_metadata: Mapping[str, object] | None = None,
) -> IngestedDocument:
    """Capture once and stream evidence before the lexical graph that references it."""
    active_parser = TextParser() if parser is None else parser
    active_chunker = LangChainChunker(ChunkingSettings()) if chunker is None else chunker
    if not isinstance(active_parser, DocumentParser):
        raise TypeError("parser must implement DocumentParser")
    if not isinstance(active_chunker, DocumentChunker):
        raise TypeError("chunker must implement DocumentChunker")
    mapper = DocumentMapper(source_instance, approval=approval)
    visibility = Visibility(
        source_instance=source_instance,
        collection_ids=(mapper.collection_id,),
        approval=approval,
        timing=timing,
    )
    if policy is not None:
        policy.check(visibility)
    document = TextDocument(
        key=SourceKey(source_instance=source_instance, native_key=key),
        title=title,
    )
    capture = capture_bytes if isinstance(body, bytes) else capture_text
    captured = capture(body, document=document, timing=timing, media_type=media_type)
    revision, data = captured.revision, captured.data
    parsed = active_parser.parse(revision, data)
    chunks = tuple(active_chunker.chunk(revision, data))
    evidence_mapper = EvidenceMapper()
    evidence_ids = chunk_evidence_ids(chunks)
    doc_stream = mapper.project(revision, parsed, chunks, data, chunk_evidence_ids=evidence_ids)

    evidence_writer = store.writer(profile=evidence_mapper.profile, policy=policy, limits=limits)
    doc_writer = store.writer(profile=mapper.profile, policy=policy, limits=limits)
    batches_written = 0
    for batch in iter_write_batches(
        project_chunk_evidence(
            revision, chunks, data, visibility, evidence_ids, metadata=evidence_metadata
        ),
        context=evidence_mapper.context(run_id=run_id, operation_id=revision.revision_id),
        payload_size=evidence_writer.encoded_payload_bytes,
        limits=limits,
    ):
        evidence_writer.write(batch)
        batches_written += 1
    for batch in iter_write_batches(
        doc_stream,
        context=mapper.context(run_id=run_id, capture_id=revision.revision_id),
        payload_size=doc_writer.encoded_payload_bytes,
        limits=limits,
    ):
        doc_writer.write(batch)
        batches_written += 1
    if prepare_reads:
        store.prepare_reads()
    return IngestedDocument(
        document_id=revision.document.document_id,
        revision=revision,
        data=data,
        parsed=parsed,
        chunks=chunks,
        collection_id=mapper.collection_id,
        visibility=visibility,
        chunk_evidence_ids=MappingProxyType(evidence_ids),
        batches_written=batches_written,
    )
