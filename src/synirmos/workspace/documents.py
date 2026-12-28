"""Text document capture, revision replacement, and byte-grounded document ingestion."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from time import perf_counter
from typing import TYPE_CHECKING, Any

from ..core.contracts import SourceKey
from ..core.documents import ContentReference, TextDocument
from ..core.graph import ApprovalStatus, Visibility, WriteLimits
from ..core.limits import ReadLimits
from ..core.logging import get_logger, log_stage
from ..core.primitives import ensure_utc
from ..core.temporal import RevisionTiming, ValidInterval
from ..extraction.prior_context import LinkSuggestion
from ..parsing.enrichment import Enricher
from ..pipeline import Pipeline
from ..sources.text_document import capture_text
from ..storage.document_ingest import ingest_document as _ingest_document_store
from ..storage.local_replacement import document_records, lexical_projection, replacement_batch
from .models import IngestReport, LocalDocument

if TYPE_CHECKING:
    from .kb import KnowledgeBase

_LOGGER = get_logger(__name__)


def _document_record(kb: KnowledgeBase, identifier: str, reader):
    entity = kb._record_at(identifier, reader)
    if entity is None:
        return None
    if entity.labels != ("Document",):
        raise ValueError("Key does not name a local text document")
    return entity


def _document_summary(entity) -> LocalDocument:
    props = entity.properties.to_dict()
    timing = entity.visibility.timing
    return LocalDocument(
        entity.entity_id,
        props["revision_id"],
        props["content_digest"],
        props["byte_length"],
        timing.valid.start,
        timing.observed_at,
        entity.visibility.approval,
        props.get("supersedes_revision_id"),
    )


def read_document(
    self: KnowledgeBase, key: str, *, at: datetime | None = None
) -> LocalDocument | None:
    """Read one document at an instant, using that instant as the knowledge cutoff."""
    instant = datetime.now(UTC) if at is None else ensure_utc(at)
    identifier = SourceKey(source_instance=self._source, native_key=key).identifier("document")
    with self._read_at(instant) as reader:
        entity = _document_record(self, identifier, reader)
    return _document_summary(entity) if entity is not None else None


def replace_text(
    self: KnowledgeBase,
    text: str,
    *,
    key: str,
    replacing: str,
    limits: WriteLimits | None = None,
) -> IngestReport:
    """Replace one exact text revision; retire its lexical projection in one commit."""
    now = datetime.now(UTC)
    source_key = SourceKey(source_instance=self._source, native_key=key)
    identifier = source_key.identifier("document")
    effective_limits = limits if limits is not None else WriteLimits()
    digest = ContentReference.from_bytes(text.encode()).digest
    read_limits = ReadLimits(
        max_results=effective_limits.max_records,
        max_output_bytes=effective_limits.max_payload_bytes,
    )
    with self._read_at(now, limits=read_limits) as reader:
        current = _document_record(self, identifier, reader)
        if current is None:
            raise ValueError("Cannot replace a missing local document")
        props = current.properties.to_dict()
        replay = (
            props.get("supersedes_revision_id") == replacing and props["content_digest"] == digest
        )
        if not replay and props["revision_id"] != replacing:
            raise ValueError("Local text has a different current revision")
        prior = (
            None
            if replay
            else document_records(
                self._graph, reader, identifier, replacing, limit=effective_limits.max_records
            )
        )
    timing = (
        current.visibility.timing
        if replay
        else RevisionTiming(
            valid=ValidInterval(start=now),
            observed_at=now,
            info_horizon=now,
        )
    )
    captured = capture_text(text, document=TextDocument(key=source_key, title=key), timing=timing)
    revision = captured.revision.model_copy(update={"supersedes_revision_id": replacing})
    captured = replace(captured, revision=revision)
    visibility = current.visibility.model_copy(update={"timing": timing})
    if prior is None:
        parsed, chunks, _ = lexical_projection(captured, visibility, limits=effective_limits)
        return IngestReport(
            _document_summary(current),
            len(chunks),
            len(parsed.sections),
            (),
            index_ready=self.index_ready,
        )
    t_start = perf_counter()
    with log_stage("kb.replace_text", key=key, replacing=replacing[:24]):
        with self._write_lock:
            profile, batch, chunks, sections = replacement_batch(
                captured, visibility, prior, run_id=self._graph.run_id, limits=effective_limits
            )
            self._graph.writer(profile=profile, limits=effective_limits).write(batch)
            self._graph.prepare_reads()
            self.withdraw_observation(self._source, replacing, at=now)
        elapsed_ms = (perf_counter() - t_start) * 1000.0
        _LOGGER.info(
            "Replaced text key=%r in %.1fms: new_revision=%s chunks=%d sections=%d",
            key,
            elapsed_ms,
            revision.revision_id[:24],
            chunks,
            sections,
        )
    return IngestReport(
        LocalDocument(
            identifier,
            revision.revision_id,
            revision.content.digest,
            revision.content.byte_length,
            now,
            now,
            visibility.approval,
            replacing,
        ),
        chunks,
        sections,
        (),
        index_ready=self.index_ready,
    )


def ingest_text(
    self: KnowledgeBase,
    text: str,
    *,
    key: str,
    valid_from: datetime | None = None,
    pipeline: Pipeline | None = None,
    metadata: Mapping[str, Any] | None = None,
    media_type: str = "text/plain",
    limits: WriteLimits | None = None,
) -> IngestReport:
    """Capture once per key. Reuse the original clock on exact redelivery."""
    if pipeline is not None and not isinstance(pipeline, Pipeline):
        raise TypeError("pipeline must be a Pipeline instance")
    source_key = SourceKey(source_instance=self._source, native_key=key)
    doc_identifier = source_key.identifier("document")
    prior = self.document(key) if self._graph.current_node(doc_identifier) is not None else None
    now = datetime.now(UTC)
    start = ensure_utc(valid_from) if valid_from is not None else now
    if start > now:
        raise ValueError("Local capture does not accept future validity")
    encoded_bytes = text.encode("utf-8")
    if prior is not None:
        if prior.content_digest != ContentReference.from_bytes(encoded_bytes).digest or (
            valid_from is not None and start != prior.valid_from
        ):
            raise ValueError("Document key already used; use replace_text or choose a new key")
        if prior.supersedes_revision_id is not None:
            return self.replace_text(
                text, key=key, replacing=prior.supersedes_revision_id, limits=limits
            )
        start, now = prior.valid_from, prior.observed_at
    timing = RevisionTiming(valid=ValidInterval(start=start), observed_at=now, info_horizon=now)
    diagnostics: list[str] = []
    effective_context = "none"
    exposure_fingerprint: str | None = None
    link_candidates: tuple[LinkSuggestion, ...] = ()
    text_limits = limits
    if pipeline is not None and pipeline.extractor is not None:
        captured = capture_text(
            text,
            document=TextDocument(key=source_key, title=key),
            timing=timing,
            media_type=media_type,
        )
        visibility = Visibility(
            source_instance=self._source,
            collection_ids=self._collection_ids,
            timing=timing,
            approval=ApprovalStatus.PROPOSED,
        )
        chunk_limits = (
            text_limits
            if text_limits is not None
            else WriteLimits.for_large_document(
                max_records=min(2048, max(256, len(encoded_bytes) // 128 + 128)),
                max_payload_bytes=min(
                    16 * 1024 * 1024, max(1024 * 1024, len(encoded_bytes) * 64 + 1024 * 1024)
                ),
            )
        )
        _, pre_chunks, _ = lexical_projection(captured, visibility, limits=chunk_limits)
        if pre_chunks:
            enrich_limits = (
                text_limits
                if text_limits is not None
                else WriteLimits.for_large_document(
                    max_records=min(2048, max(256, len(pre_chunks) * 16 + 64)),
                    max_payload_bytes=min(
                        16 * 1024 * 1024,
                        max(1024 * 1024, len(encoded_bytes) * 64 + 1024 * 1024),
                    ),
                )
            )
            out = Enricher.for_document(captured.revision, captured.data)
            owner = out.entity("Note", key=key, evidence=f"note:{key}", metadata={"key": key})
            for chunk in pre_chunks:
                out.passage(chunk.span, owner=owner, metadata={"key": key, "kind": "note"})
            extracted = self.ingest(
                out.finish(),
                capture=captured,
                pipeline=pipeline,
                metadata=metadata,
                limits=enrich_limits,
            )
            effective_context = extracted.effective_context
            exposure_fingerprint = extracted.exposure_fingerprint
            link_candidates = extracted.link_candidates
            for code in extracted.diagnostics:
                if code not in diagnostics:
                    diagnostics.append(code)
            if text_limits is None:
                text_limits = enrich_limits
    with self._write_lock:
        doc = _ingest_document_store(
            self._graph,
            key,
            key,
            text,
            media_type=media_type,
            source_instance=self._source,
            timing=timing,
            run_id=self._graph.run_id,
            limits=text_limits,
            evidence_metadata=dict(metadata) if metadata is not None else None,
        )
    revision = doc.revision
    if doc.parsed.truncated and "parse-truncated" not in diagnostics:
        diagnostics.insert(0, "parse-truncated")
    return IngestReport(
        LocalDocument(
            doc.document_id,
            revision.revision_id,
            revision.content.digest,
            revision.content.byte_length,
            start,
            now,
            doc.visibility.approval,
        ),
        len(doc.chunks),
        len(doc.parsed.sections),
        tuple(diagnostics),
        effective_context,
        exposure_fingerprint,
        link_candidates,
        self.index_ready,
    )


def ingest_document(
    self: KnowledgeBase,
    key: str,
    title: str,
    body: str | bytes,
    *,
    source_instance: str | None = None,
    timing: RevisionTiming | None = None,
    parser=None,
    chunker=None,
    approval: ApprovalStatus = ApprovalStatus.APPROVED,
    media_type: str = "text/markdown",
    limits: WriteLimits | None = None,
    prepare_reads: bool = True,
    evidence_metadata: Mapping[str, object] | None = None,
):
    """Capture, parse, chunk, and store a document with byte-grounded evidence."""
    active_timing = timing
    if active_timing is None:
        now = datetime.now(UTC)
        active_timing = RevisionTiming(
            valid=ValidInterval(start=now), observed_at=now, info_horizon=now
        )
    with self._write_lock:
        return _ingest_document_store(
            self._graph,
            key,
            title,
            body,
            source_instance=source_instance or self._source,
            timing=active_timing,
            parser=parser,
            chunker=chunker,
            run_id=self._graph.run_id,
            approval=approval,
            media_type=media_type,
            limits=limits,
            prepare_reads=prepare_reads,
            evidence_metadata=evidence_metadata,
        )
