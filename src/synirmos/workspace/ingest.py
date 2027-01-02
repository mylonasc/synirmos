"""Enrichment ingestion, streaming multi-document ingest, observations, and resumable ingest."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence, Sized
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, RLock
from time import perf_counter
from typing import TYPE_CHECKING, Any, TypeVar

from ..core.context import ContextRequest, KnowledgeQuery, ResultStatus
from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import ApprovalStatus, GraphWriteBatch, Visibility, WriteLimits
from ..core.limits import ReadLimits
from ..core.logging import get_logger, log_stage
from ..core.primitives import ensure_utc
from ..core.temporal import RevisionTiming, ValidInterval
from ..extraction.prior_context import (
    BatchPriorContextCache,
    LinkSuggestion,
    select_prior_context,
)
from ..ontology import Ontology
from ..parsing.enrichment import Enricher, Enrichment, parse_enriched
from ..parsing.registry import ParserRegistry
from ..pipeline import (
    CachedPassageExtraction,
    IngestCancelledError,
    Pipeline,
    PipelineRun,
    enrich_with_pipeline,
)
from ..resumable import (
    IngestCheckpointStore,
    IngestHandle,
    IngestProgress,
    ResumableIngestReport,
    start_batches_ingest,
    start_docling_ingest,
)
from ..sources.text_document import CapturedDocument
from ..storage.batches import iter_write_batches
from ..storage.errors import ReadIntegrityError
from ..storage.local_supports import (
    SUPPORT_READ_LIMITS,
    SupportStats,
    merge_supports,
    withdrawal,
)
from ..storage.mappings.enrichment import OBSERVATION_LABEL, map_enrichment, observation_id
from ..storage.mappings.local_ontology import (
    chunk_ids_for,
    definition_id,
    definition_writes,
    read_definition,
)
from .corpus import (
    CorpusLinkReport,
    CorpusLinkSuggestion,
    CorpusManifest,
    CorpusObservationEntry,
    IngestStrategy,
    build_corpus_manifest,
    corpus_linker_fingerprint,
    link_corpus,
    validate_corpus_preflight,
)
from .models import (
    IngestManyReport,
    Observation,
    StructureReport,
    WithdrawalReport,
)
from .preparation import ordered_preparation
from .progress import (
    ProgressCallback,
    ProgressPhase,
    ProgressUpdate,
    emit_progress,
    validate_cancel_event,
    validate_progress_callback,
)

if TYPE_CHECKING:
    from ..integrations.docling.client import DoclingServeClient
    from ..integrations.docling.models import DoclingConvertOptions
    from .kb import KnowledgeBase

_Source = TypeVar("_Source")
_LOGGER = get_logger(__name__)


def _availability(kb: KnowledgeBase, instant: datetime) -> Visibility:
    return Visibility(
        source_instance=kb._source,
        collection_ids=kb._collection_ids,
        approval=ApprovalStatus.PROPOSED,
        timing=RevisionTiming(
            valid=ValidInterval(start=instant), observed_at=instant, info_horizon=instant
        ),
    )


def _binding_limits(limits: WriteLimits) -> ReadLimits:
    return ReadLimits(max_results=2, max_output_bytes=limits.max_payload_bytes)


def _write_chunked_definition(
    kb: KnowledgeBase,
    def_writes: tuple,
    *,
    fingerprint: str | None,
    limits: WriteLimits,
) -> None:
    from ..core.contracts import contract_id
    from ..core.graph import GraphProfile, WriteContext
    from ..storage.mappings.enrichment import _MAPPING
    from ..storage.mappings.local_ontology import CHUNK_LABEL, LABEL

    profile = GraphProfile(
        profile_id="local-ontology-definition",
        version="1",
        identity_version="local-ontology-v2",
        mapping=_MAPPING,
        labels=(LABEL, CHUNK_LABEL),
        predicates=(),
    )
    context = WriteContext(
        operation_id=contract_id("local-ontology-write", fingerprint or "unbound"),
        run_id=kb._graph.run_id,
        mapping=_MAPPING,
        profile_fingerprint=profile.fingerprint,
    )
    writer = kb._graph.writer(profile=profile, limits=limits)
    for sub_batch in iter_write_batches(
        def_writes,
        context=context,
        limits=limits,
        payload_size=writer.encoded_payload_bytes,
    ):
        if isinstance(sub_batch, GraphWriteBatch):
            writer.write(sub_batch)
    kb._graph.prepare_reads()


def _read_definition_at(kb: KnowledgeBase, record, fingerprint: str, instant: datetime):
    cids = chunk_ids_for(record)
    if not cids:
        return read_definition(record, fingerprint)
    chunk_limits = ReadLimits(
        max_results=max(4, len(cids) + 2),
        max_output_bytes=max(WriteLimits().max_payload_bytes, len(cids) * 512 * 1024),
    )
    with kb._read_at(instant, limits=chunk_limits) as reader:
        result = reader.read(
            ContextRequest(
                subject_id="local:ontology-chunks",
                scope=reader.scope,
                query=KnowledgeQuery(entity_ids=cids, relationship_ids=()),
            )
        )
        if result.status != ResultStatus.COMPLETE or result.gaps:
            raise ReadIntegrityError("Incomplete chunked local ontology definition read")
        chunks_by_id = {entity.entity_id: entity for entity in result.entities}
    return read_definition(record, fingerprint, chunks=chunks_by_id)


def _ontology_binding(
    kb: KnowledgeBase,
    visibility: Visibility,
    limits: WriteLimits,
    *,
    ontology: Ontology | None = None,
):
    active = ontology if ontology is not None else kb._ontology
    if active is None:
        return None, None
    fingerprint = active.fingerprint
    observed_at = visibility.timing.observed_at
    bound_since = kb._bound_ontologies.get(fingerprint)
    if bound_since is not None and observed_at >= bound_since:
        return fingerprint, None
    def_id = definition_id(fingerprint)
    if kb._graph.current_node(def_id) is None:
        return fingerprint, definition_writes(active._release, visibility)
    with kb._read_at(observed_at, limits=_binding_limits(limits)) as reader:
        existing = kb._record_at(def_id, reader)
    if existing is not None:
        _read_definition_at(kb, existing, fingerprint, observed_at)
        if bound_since is None or observed_at < bound_since:
            kb._bound_ontologies[fingerprint] = observed_at
        return fingerprint, None
    return fingerprint, definition_writes(active._release, visibility)


def _check_cancelled(cancel_event: Event | None, message: str) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise IngestCancelledError(message)


def _parser_label(
    parser: Callable[..., Any] | None,
    parser_artifact: ArtifactSpec | None,
    batch: Enrichment | None = None,
) -> str | None:
    if batch is not None and batch.parser_artifact is not None:
        return batch.parser_artifact.implementation
    if parser_artifact is not None:
        return parser_artifact.implementation
    if parser is not None:
        return getattr(parser, "__name__", None) or type(parser).__name__
    return None


@dataclass(frozen=True, slots=True)
class _ItemMeta:
    item_index: int
    source_key: str
    revision_id: str
    media_type: str
    parser_name: str | None
    language: str | None
    started_at: float


@dataclass
class _StreamProgress:
    """Thread-safe per-run accumulator emitting immutable ProgressUpdate snapshots."""

    on_progress: ProgressCallback
    total_items: int | None
    t_start: float
    _lock: RLock = field(default_factory=RLock)
    observations: int = 0
    skipped: int = 0
    entities: int = 0
    relationships: int = 0
    passages: int = 0
    new_s: int = 0
    supported_s: int = 0
    recorded_s: int = 0
    diagnostics_count: int = 0
    rejected_count: int = 0
    items: dict[int, _ItemMeta] = field(default_factory=dict)
    passage_counts: dict[int, tuple[int, int]] = field(default_factory=dict)

    def register_item(
        self,
        index: int,
        source: CapturedDocument,
        *,
        parser_name: str | None = None,
        language: str | None = None,
    ) -> _ItemMeta:
        meta = _ItemMeta(
            item_index=index,
            source_key=source.revision.document.key.native_key,
            revision_id=source.revision.revision_id,
            media_type=source.revision.media_type,
            parser_name=parser_name,
            language=language,
            started_at=perf_counter(),
        )
        with self._lock:
            self.items[index] = meta
        return meta

    def get_item(self, index: int) -> _ItemMeta | None:
        with self._lock:
            return self.items.get(index)

    def drop_item(self, index: int) -> None:
        with self._lock:
            self.items.pop(index, None)
            self.passage_counts.pop(index, None)

    def record_passages(self, index: int, done: int, total_p: int) -> None:
        with self._lock:
            self.passage_counts[index] = (done, total_p)

    def emit(
        self,
        phase: ProgressPhase,
        *,
        item: _ItemMeta | None = None,
        fallback_index: int | None = None,
        completed_passages: int | None = None,
        total_passages: int | None = None,
        message: str = "",
        error: str | None = None,
        item_elapsed_ms: float | None = None,
    ) -> None:
        with self._lock:
            if item is not None and completed_passages is None and total_passages is None:
                counts = self.passage_counts.get(item.item_index)
                if counts is not None:
                    completed_passages, total_passages = counts
            update = ProgressUpdate(
                operation="ingest_many",
                phase=phase,
                item_index=item.item_index if item is not None else fallback_index,
                source_key=None if item is None else item.source_key,
                revision_id=None if item is None else item.revision_id,
                media_type=None if item is None else item.media_type,
                parser_name=None if item is None else item.parser_name,
                language=None if item is None else item.language,
                completed_items=self.observations,
                skipped_items=self.skipped,
                processed_items=self.observations + self.skipped,
                total_items=self.total_items,
                completed_passages=completed_passages,
                total_passages=total_passages,
                entities=self.entities,
                relationships=self.relationships,
                passages=self.passages,
                supports=SupportStats(
                    new=self.new_s,
                    supported=self.supported_s,
                    recorded=self.recorded_s,
                ),
                diagnostics_count=self.diagnostics_count,
                rejected_count=self.rejected_count,
                elapsed_ms=(perf_counter() - self.t_start) * 1000.0,
                item_elapsed_ms=item_elapsed_ms,
                message=message,
                error=error,
            )
            emit_progress(self.on_progress, update)

    def make_item_hooks(self, meta: _ItemMeta):
        def _on_extract_start(total_p: int) -> None:
            self.record_passages(meta.item_index, 0, total_p)
            self.emit(
                "extracting",
                item=meta,
                completed_passages=0,
                total_passages=total_p,
                message=f"Extracting 0/{total_p} passage(s) for {meta.source_key}",
            )

        def _on_passage_done(done: int, total_p: int, _from_cache: bool) -> None:
            self.record_passages(meta.item_index, done, total_p)
            self.emit(
                "extracting",
                item=meta,
                completed_passages=done,
                total_passages=total_p,
                message=f"Extracted {done}/{total_p} passage(s) for {meta.source_key}",
            )

        def _on_commit_start() -> None:
            self.emit("committing", item=meta, message=f"Committing {meta.source_key}")

        return _on_extract_start, _on_passage_done, _on_commit_start


def ingest(
    self: KnowledgeBase,
    source: _Source | Enrichment,
    *,
    parser: Callable[[_Source, Enricher], None] | None = None,
    source_instance: str | None = None,
    revision_id: str | None = None,
    parser_artifact: ArtifactSpec | None = None,
    capture: CapturedDocument | None = None,
    observed_at: datetime | None = None,
    pipeline: Pipeline | None = None,
    metadata: Mapping[str, Any] | None = None,
    limits: WriteLimits | None = None,
    batch_limits: WriteLimits | None = None,
    on_progress: ProgressCallback | None = None,
    cancel_event: Event | None = None,
) -> StructureReport:
    """Persist one observation, parsing once or reusing a pre-parsed contribution.

    Supply the original capture for byte spans; native observations carry
    their capture timestamp explicitly so retries cannot change knowledge time.
    A fact another observation already recorded keeps one current version whose
    supports accumulate; its merge becomes visible from now, never before.
    ``limits`` bounds the whole neutral observation. ``batch_limits`` may
    tighten each temporal commit without splitting the observation transaction.
    """
    validate_progress_callback(on_progress)
    validate_cancel_event(cancel_event)
    t_start = perf_counter()
    parse_ms = 0.0
    if isinstance(source, Enrichment):
        if any(
            value is not None for value in (parser, source_instance, revision_id, parser_artifact)
        ):
            raise ValueError("An enrichment already supplies parser output and source identity")
    else:
        if parser is None or capture is not None:
            raise ValueError("Supply a parser for an input, or capture= for a pre-parsed batch")
        if isinstance(source, CapturedDocument):
            capture = source

    if on_progress is None:
        _check_cancelled(cancel_event, "Ingestion cancelled before parsing")
        if isinstance(source, Enrichment):
            batch = source
        else:
            assert parser is not None
            t_parse = perf_counter()
            batch = parse_enriched(
                source,
                parser,
                source_instance=source_instance,
                revision_id=revision_id,
                parser_artifact=parser_artifact,
            )
            parse_ms = (perf_counter() - t_parse) * 1000.0
        return ingest_enrichment(
            self,
            batch,
            capture=capture,
            observed_at=observed_at,
            pipeline=pipeline,
            metadata=metadata,
            limits=limits,
            batch_limits=batch_limits,
            parse_ms=parse_ms,
            t_start=t_start,
            cancel_event=cancel_event,
        )

    source_key = capture.revision.document.key.native_key if capture is not None else None
    active_rev_id = (
        source.revision_id
        if isinstance(source, Enrichment)
        else (capture.revision.revision_id if capture is not None else revision_id)
    )
    media_type = capture.revision.media_type if capture is not None else None
    parser_name = _parser_label(
        parser,
        parser_artifact,
        source if isinstance(source, Enrichment) else None,
    )
    completed_passages: int | None = None
    total_passages: int | None = None

    def _emit_single(
        phase: ProgressPhase,
        *,
        completed_items: int = 0,
        report: StructureReport | None = None,
        item_elapsed_ms: float | None = None,
        message: str = "",
        error: str | None = None,
    ) -> None:
        emit_progress(
            on_progress,
            ProgressUpdate(
                operation="ingest",
                phase=phase,
                item_index=0,
                source_key=source_key,
                revision_id=active_rev_id,
                media_type=media_type,
                parser_name=parser_name,
                completed_items=completed_items,
                processed_items=completed_items,
                total_items=1,
                completed_passages=completed_passages,
                total_passages=total_passages,
                entities=0 if report is None else report.entities,
                relationships=0 if report is None else report.relationships,
                passages=0 if report is None else report.passages,
                supports=SupportStats() if report is None else report.supports,
                diagnostics_count=0 if report is None else len(report.diagnostics),
                rejected_count=0 if report is None else len(report.rejected),
                elapsed_ms=(perf_counter() - t_start) * 1000.0,
                item_elapsed_ms=item_elapsed_ms,
                message=message,
                error=error,
            ),
        )

    def _on_extract_start(total_p: int) -> None:
        nonlocal completed_passages, total_passages
        completed_passages = 0
        total_passages = total_p
        _emit_single("extracting", message=f"Extracting 0/{total_p} passage(s)")

    def _on_passage_done(done: int, total_p: int, _from_cache: bool) -> None:
        nonlocal completed_passages, total_passages
        completed_passages = done
        total_passages = total_p
        _emit_single("extracting", message=f"Extracted {done}/{total_p} passage(s)")

    def _on_commit_start() -> None:
        _emit_single("committing", message=f"Committing {source_key or active_rev_id or 'batch'}")

    _emit_single("started", message=f"Starting ingest for {source_key or active_rev_id or 'input'}")
    try:
        _check_cancelled(cancel_event, "Ingestion cancelled before parsing")
        if isinstance(source, Enrichment):
            batch = source
        else:
            assert parser is not None
            _emit_single("parsing", message=f"Parsing {source_key or active_rev_id or 'input'}")
            t_parse = perf_counter()
            batch = parse_enriched(
                source,
                parser,
                source_instance=source_instance,
                revision_id=revision_id,
                parser_artifact=parser_artifact,
            )
            parse_ms = (perf_counter() - t_parse) * 1000.0
            active_rev_id = batch.revision_id
            parser_name = _parser_label(parser, parser_artifact, batch)
        report = ingest_enrichment(
            self,
            batch,
            capture=capture,
            observed_at=observed_at,
            pipeline=pipeline,
            metadata=metadata,
            limits=limits,
            batch_limits=batch_limits,
            parse_ms=parse_ms,
            t_start=t_start,
            cancel_event=cancel_event,
            on_extract_start=_on_extract_start,
            on_passage_done=_on_passage_done,
            on_commit_start=_on_commit_start,
        )
        elapsed_ms = (perf_counter() - t_start) * 1000.0
        _emit_single(
            "completed",
            completed_items=1,
            report=report,
            item_elapsed_ms=elapsed_ms,
            message=(
                f"Ingested {source_key or report.revision_id} "
                f"({report.entities} entities, {report.relationships} relations)"
            ),
        )
        return report
    except IngestCancelledError as exc:
        _emit_single("cancelled", message=str(exc), error=str(exc))
        raise
    except Exception as exc:
        _emit_single("failed", message=f"Failed: {exc}", error=f"{type(exc).__name__}: {exc}")
        raise


def _check_timing(timing: RevisionTiming) -> None:
    if timing.observed_at > datetime.now(UTC):
        raise ValueError("An observation cannot come from the future")
    if timing.info_horizon != timing.observed_at:
        raise ValueError("Local ingestion does not authenticate earlier source availability")


def ingest_enrichment(
    self: KnowledgeBase,
    batch: Enrichment,
    *,
    capture: CapturedDocument | None = None,
    observed_at: datetime | None = None,
    pipeline: Pipeline | None = None,
    metadata: Mapping[str, Any] | None = None,
    limits: WriteLimits | None = None,
    batch_limits: WriteLimits | None = None,
    parse_ms: float = 0.0,
    t_start: float | None = None,
    load_passage: Callable[[int, str], CachedPassageExtraction | None] | None = None,
    save_passage: Callable[[int, str, CachedPassageExtraction], None] | None = None,
    cancel_event: Event | None = None,
    on_extract_start: Callable[[int], None] | None = None,
    on_passage_done: Callable[[int, int, bool], None] | None = None,
    on_commit_start: Callable[[], None] | None = None,
    _prepared_run: PipelineRun | None = None,
    _scope_mentions_by_revision: bool = False,
) -> StructureReport:
    t_start = perf_counter() if t_start is None else t_start
    if capture is not None:
        revision = capture.revision
        if (batch.source_instance, batch.revision_id) != (
            revision.document.key.source_instance,
            revision.revision_id,
        ):
            raise ValueError("Capture does not match the enrichment observation")
        if observed_at is not None:
            raise ValueError("A captured document already supplies its observation time")
        timing = revision.timing
    else:
        if observed_at is None:
            raise ValueError("Native observations require observed_at for exact replay")
        instant = ensure_utc(observed_at)
        timing = RevisionTiming(
            valid=ValidInterval(start=instant), observed_at=instant, info_horizon=instant
        )
    _check_timing(timing)
    visibility = Visibility(
        source_instance=self._source,
        collection_ids=self._collection_ids,
        timing=timing,
        approval=ApprovalStatus.PROPOSED,
    )
    if pipeline is not None and not isinstance(pipeline, Pipeline):
        raise TypeError("pipeline must be a Pipeline instance")
    effective_ontology = (
        pipeline.ontology
        if pipeline is not None and pipeline.ontology is not None
        else self._ontology
    )
    with log_stage("kb.ingest", revision_id=batch.revision_id[:24]):
        rejected: tuple[str, ...] = ()
        effective_context = "none"
        exposure_fingerprint: str | None = None
        link_candidates: tuple[LinkSuggestion, ...] = ()
        pipeline_ms = 0.0
        run = _prepared_run
        if pipeline is not None and run is None:
            prior_provider = None
            if pipeline.context in {"graph", "hybrid"}:
                strategy = pipeline.context
                prior_cache = BatchPriorContextCache()

                def _prior(passage_text: str):
                    return select_prior_context(
                        self._graph,
                        self._index_dir,
                        strategy=strategy,
                        passage_text=passage_text,
                        observed_at=timing.observed_at,
                        embedder=self._embeddings,
                        ontology_fingerprint=(
                            None if effective_ontology is None else effective_ontology.fingerprint
                        ),
                        ontology_release=(
                            None if effective_ontology is None else effective_ontology._release
                        ),
                        filters=pipeline.context_filters,
                        top_k=pipeline.context_top_k,
                        hops=pipeline.context_hops,
                        max_tokens=pipeline.context_max_tokens,
                        reasoning=pipeline.context_reasoning,
                        on_missing_index=pipeline.on_missing_index,
                        batch_cache=prior_cache,
                    )

                prior_provider = _prior

            t_pipe = perf_counter()
            if on_extract_start is not None and pipeline.extractor is not None and batch.passages:
                _check_cancelled(cancel_event, "Ingestion cancelled before extraction")
                on_extract_start(len(batch.passages))
            run = enrich_with_pipeline(
                batch,
                capture=capture,
                ontology=self._ontology,
                pipeline=pipeline,
                prior_provider=prior_provider,
                observation_metadata=metadata,
                load_passage=load_passage,
                save_passage=save_passage,
                cancel_event=cancel_event,
                on_passage_done=on_passage_done,
                scope_mentions_by_revision=_scope_mentions_by_revision,
            )
            pipeline_ms = (perf_counter() - t_pipe) * 1000.0
        if run is not None:
            batch = run.enrichment
            rejected = run.rejected
            effective_context = run.effective_context
            exposure_fingerprint = run.exposure_fingerprint
            link_candidates = run.link_candidates
        if cancel_event is not None and cancel_event.is_set():
            raise IngestCancelledError("Ingestion cancelled before committing batch")
        if on_commit_start is not None:
            on_commit_start()
        effective_limits = limits if limits is not None else WriteLimits()
        with self._write_lock:
            t_map = perf_counter()
            ontology_fingerprint, definition = _ontology_binding(
                self, visibility, effective_limits, ontology=effective_ontology
            )
            # Write chunked large ontology definitions in bounded sub-batches (chunks
            # first, manifest last) so multi-MiB ontologies never exceed single-batch
            # max_payload_bytes; keep single inline definitions in the observation batch.
            if definition is not None and isinstance(definition, tuple) and len(definition) > 1:
                _write_chunked_definition(
                    self,
                    definition,
                    fingerprint=ontology_fingerprint,
                    limits=effective_limits,
                )
                definition = None
            profile, writes = map_enrichment(
                batch,
                capture=capture,
                visibility=visibility,
                run_id=self._graph.run_id,
                limits=effective_limits,
                ontology_fingerprint=ontology_fingerprint,
                definition=definition,
                observation_metadata=dict(metadata) if metadata is not None else None,
            )
            map_ms = (perf_counter() - t_map) * 1000.0
            t_merge = perf_counter()
            now = datetime.now(UTC)
            evidenced_nodes = [row.entity_id for row in writes.entities if row.evidence_ids]
            evidenced_edges = [
                row.relationship_id for row in writes.relationships if row.evidence_ids
            ]
            present_nodes, present_edges = self._graph.existing_current_ids(
                evidenced_nodes, evidenced_edges
            )
            if present_nodes or present_edges:
                with self._read_at(now, limits=SUPPORT_READ_LIMITS) as reader:
                    writes, supports = merge_supports(
                        reader,
                        writes,
                        at=now,
                        candidate_node_ids=present_nodes,
                        candidate_edge_ids=present_edges,
                    )
            else:
                writes, supports = merge_supports(
                    None,
                    writes,
                    at=now,
                    candidate_node_ids=(),
                    candidate_edge_ids=(),
                )
            merge_ms = (perf_counter() - t_merge) * 1000.0
            t_write = perf_counter()
            written_records = len(writes.entities) + len(writes.relationships)
            if writes.entities or writes.relationships:
                writer = self._graph.writer(profile=profile, limits=effective_limits)
                writer.write_packed(writes, batch_limits=batch_limits)
                self._graph.prepare_reads()
            if ontology_fingerprint is not None:
                prev_bound = self._bound_ontologies.get(ontology_fingerprint)
                if prev_bound is None or timing.observed_at < prev_bound:
                    self._bound_ontologies[ontology_fingerprint] = timing.observed_at
            write_ms = (perf_counter() - t_write) * 1000.0
        total_ms = (perf_counter() - t_start) * 1000.0
        _LOGGER.info(
            "Ingested observation in %.1fms (parse=%.1fms pipeline=%.1fms map=%.1fms "
            "merge=%.1fms write=%.1fms): entities=%d relations=%d passages=%d "
            "write_records=%d supports(new=%d,supported=%d,recorded=%d)",
            total_ms,
            parse_ms,
            pipeline_ms,
            map_ms,
            merge_ms,
            write_ms,
            len(batch.entities),
            len(batch.relations),
            len(batch.passages),
            written_records,
            supports.new,
            supports.supported,
            supports.recorded,
        )
        if batch.diagnostics or rejected:
            _LOGGER.warning(
                "Observation completed with diagnostics=%s rejected=%d",
                list(batch.diagnostics),
                len(rejected),
            )
    return StructureReport(
        batch.revision_id,
        len(batch.entities),
        len(batch.relations),
        len(batch.passages),
        batch.diagnostics,
        supports,
        rejected,
        effective_context,
        exposure_fingerprint,
        link_candidates,
        self.index_ready,
    )


def _validate_ingest_many_options(
    *,
    max_observations: int,
    total: int | None,
    on_progress: ProgressCallback | None,
    cancel_event: Event | None,
    parallel_callbacks: bool,
    workers: int,
    max_in_flight: int | None,
    max_in_flight_bytes: int,
    registry: ParserRegistry | None,
    fallback: Callable[[CapturedDocument, Enricher], None] | None,
    pipeline: Pipeline | None,
) -> None:
    if type(max_observations) is not int or max_observations < 1:
        raise ValueError("max_observations must be a positive integer")
    if total is not None and (type(total) is not int or total < 0):
        raise ValueError("total must be a non-negative integer")
    validate_progress_callback(on_progress)
    validate_cancel_event(cancel_event)
    if type(parallel_callbacks) is not bool:
        raise TypeError("parallel_callbacks must be a boolean")
    if workers != 1 and not parallel_callbacks and (registry is not None or fallback is not None):
        raise ValueError("Custom parallel parsers require parallel_callbacks=True")
    if pipeline is not None and not isinstance(pipeline, Pipeline):
        raise TypeError("pipeline must be a Pipeline instance")
    window = workers if max_in_flight is None else max_in_flight
    for name, value in (
        ("workers", workers),
        ("max_in_flight", window),
        ("max_in_flight_bytes", max_in_flight_bytes),
    ):
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} must be a positive integer")


def _resolve_item_meta(
    tracker: _StreamProgress,
    idx: int,
    source: CapturedDocument,
    active: ParserRegistry,
    fallback: Callable[[CapturedDocument, Enricher], None] | None,
) -> _ItemMeta:
    meta = tracker.get_item(idx)
    if meta is not None:
        return meta
    resolved = active.resolve(source)
    return tracker.register_item(
        idx,
        source,
        parser_name=(
            resolved.name
            if resolved is not None
            else ("fallback" if fallback is not None else None)
        ),
        language=None if resolved is None else resolved.language,
    )


def _prepare_stream_item(
    idx: int,
    source: CapturedDocument,
    stop: Event,
    *,
    active: ParserRegistry,
    fallback: Callable[[CapturedDocument, Enricher], None] | None,
    extract_ahead: bool,
    ontology: Ontology | None,
    pipeline: Pipeline | None,
    metadata: Mapping[str, Any] | None,
    tracker: _StreamProgress | None,
    scope_mentions_by_revision: bool = False,
):
    if tracker is None:
        batch = active.parse(source, fallback=fallback)
        if batch is None or not extract_ahead:
            return batch
        _check_timing(source.revision.timing)
        assert pipeline is not None
        return enrich_with_pipeline(
            batch,
            capture=source,
            ontology=ontology,
            pipeline=pipeline,
            observation_metadata=metadata,
            cancel_event=stop,
            scope_mentions_by_revision=scope_mentions_by_revision,
        )
    meta = _resolve_item_meta(tracker, idx, source, active, fallback)
    matched = active.resolve(source)
    parser_fn = matched.parser if matched is not None else fallback
    if parser_fn is None:
        return None
    tracker.emit("parsing", item=meta, message=f"Parsing {meta.source_key}")
    batch = parse_enriched(source, parser_fn)
    if not extract_ahead:
        return batch
    _check_timing(source.revision.timing)
    assert pipeline is not None
    on_extract_start, on_passage_done, _ = tracker.make_item_hooks(meta)
    if pipeline.extractor is not None and batch.passages:
        _check_cancelled(stop, "Ingestion cancelled before extraction")
        on_extract_start(len(batch.passages))
    return enrich_with_pipeline(
        batch,
        capture=source,
        ontology=ontology,
        pipeline=pipeline,
        observation_metadata=metadata,
        cancel_event=stop,
        on_passage_done=on_passage_done,
        scope_mentions_by_revision=scope_mentions_by_revision,
    )


def ingest_many(
    self: KnowledgeBase,
    sources: Iterable[CapturedDocument],
    *,
    registry: ParserRegistry | None = None,
    fallback: Callable[[CapturedDocument, Enricher], None] | None = None,
    pipeline: Pipeline | None = None,
    metadata: Mapping[str, Any] | None = None,
    max_observations: int = 1024,
    workers: int = 1,
    max_in_flight: int | None = None,
    max_in_flight_bytes: int = 64 << 20,
    parallel_callbacks: bool = False,
    cancel_event: Event | None = None,
    limits: WriteLimits | None = None,
    batch_limits: WriteLimits | None = None,
    total: int | None = None,
    on_progress: ProgressCallback | None = None,
    strategy: IngestStrategy = "incremental",
    corpus_top_k: int = 5,
    corpus_hops: int = 1,
    corpus_page_size: int = 64,
    corpus_max_suggestions: int | None = None,
    corpus_candidate_threshold: float = 0.70,
    corpus_ambiguity_margin: float = 0.15,
    allow_same_source_revisions: bool = False,
    corpus_sink: Callable[[CorpusLinkSuggestion], None] | None = None,
) -> IngestManyReport:
    """Ingest a bounded stream of captured documents via a language-agnostic registry.

    Each matched document is a separate observation. Its physical groups share
    one transaction; earlier observations survive a later document failure.

    With workers > 1, reserve equal byte slots for max_in_flight documents
    (default: workers). Set parallel_callbacks only for thread-safe parsers,
    fallback and extractors safe to invoke speculatively. Graph and hybrid
    extraction always runs in publication order on the calling thread.

    Pass ``strategy="corpus"`` to opt into two-pass corpus ingestion: pass one
    extracts mentions with revision- and passage-scoped identities independently
    (requiring ``pipeline.context`` in ``{"none", "structural"}``), then pass two
    pins the post-publication graph boundary, synchronizes the ABox index once,
    and produces suggestion-only cross-document link proposals without merging.

    Pass ``on_progress`` to receive structured :class:`ProgressUpdate` snapshots
    (never invoked while holding ``KnowledgeBase._write_lock``). When ``total``
    is omitted, ``total_items`` is inferred automatically if ``sources`` is
    :class:`collections.abc.Sized`, and ``None`` for streaming iterators.
    """
    if strategy not in {"incremental", "corpus"}:
        raise ValueError("strategy must be 'incremental' or 'corpus'")
    _validate_ingest_many_options(
        max_observations=max_observations,
        total=total,
        on_progress=on_progress,
        cancel_event=cancel_event,
        parallel_callbacks=parallel_callbacks,
        workers=workers,
        max_in_flight=max_in_flight,
        max_in_flight_bytes=max_in_flight_bytes,
        registry=registry,
        fallback=fallback,
        pipeline=pipeline,
    )
    corpus_mode = strategy == "corpus"
    if corpus_mode:
        validate_corpus_preflight(
            self,
            pipeline=pipeline,
            top_k=corpus_top_k,
            hops=corpus_hops,
            page_size=corpus_page_size,
            candidate_threshold=corpus_candidate_threshold,
            ambiguity_margin=corpus_ambiguity_margin,
            allow_same_source_revisions=allow_same_source_revisions,
            sink=corpus_sink,
        )
    active = registry if registry is not None else ParserRegistry.default()
    extract_ahead = (
        workers != 1
        and parallel_callbacks
        and pipeline is not None
        and pipeline.context in {"none", "structural"}
    )
    ontology = self._ontology
    t_start = perf_counter()
    tracker: _StreamProgress | None = None
    if on_progress is not None:
        inferred_total = (
            total if total is not None else (len(sources) if isinstance(sources, Sized) else None)
        )
        tracker = _StreamProgress(
            on_progress=on_progress,
            total_items=inferred_total,
            t_start=t_start,
        )
        tracker.emit(
            "started",
            message=(
                f"Starting ingestion of {inferred_total} source(s)"
                if inferred_total is not None
                else "Starting streaming ingestion"
            ),
        )

    def admitted():
        matched = 0
        for idx, source in enumerate(sources):
            if not isinstance(source, CapturedDocument):
                raise TypeError("ingest_many expects CapturedDocument items")
            resolved = active.resolve(source)
            if tracker is not None:
                _resolve_item_meta(tracker, idx, source, active, fallback)
            if fallback is not None or resolved is not None:
                matched += 1
                if matched > max_observations:
                    raise ValueError("Source stream exceeds max_observations")
            yield source

    def prepare(idx: int, source: CapturedDocument, stop: Event):
        return _prepare_stream_item(
            idx,
            source,
            stop,
            active=active,
            fallback=fallback,
            extract_ahead=extract_ahead,
            ontology=ontology,
            pipeline=pipeline,
            metadata=metadata,
            tracker=tracker,
            scope_mentions_by_revision=corpus_mode,
        )

    observations = entities = relationships = passages = skipped = 0
    new_s = supported_s = recorded_s = 0
    diagnostics: list[str] = []
    rejected: list[str] = []
    links: list[LinkSuggestion] = []
    exposure_fps: list[str] = []
    corpus_entries: list[CorpusObservationEntry] = []
    effective_context = "none"
    next_item_idx = 0
    with log_stage("kb.ingest_many", max_observations=max_observations):
        try:
            prepared = ordered_preparation(
                admitted(),
                prepare,
                workers=workers,
                max_in_flight=max_in_flight,
                max_in_flight_bytes=max_in_flight_bytes,
                cancel_event=cancel_event,
            )
            with closing(prepared):
                for idx, source, result in prepared:
                    next_item_idx = idx
                    if result is None:
                        skipped += 1
                        if tracker is not None:
                            meta = tracker.get_item(idx) or tracker.register_item(idx, source)
                            with tracker._lock:
                                tracker.skipped = skipped
                            tracker.emit(
                                "skipped",
                                item=meta,
                                item_elapsed_ms=(perf_counter() - meta.started_at) * 1000.0,
                                message=f"Skipped unsupported source {meta.source_key}",
                            )
                            tracker.drop_item(idx)
                        next_item_idx = idx + 1
                        continue
                    item_hooks = (None, None, None)
                    meta = None
                    if tracker is not None:
                        meta = tracker.get_item(idx) or tracker.register_item(idx, source)
                        item_hooks = tracker.make_item_hooks(meta)
                    report = ingest_enrichment(
                        self,
                        result.enrichment if isinstance(result, PipelineRun) else result,
                        _prepared_run=result if isinstance(result, PipelineRun) else None,
                        _scope_mentions_by_revision=corpus_mode,
                        cancel_event=cancel_event,
                        capture=source,
                        pipeline=pipeline,
                        metadata=metadata,
                        limits=limits,
                        batch_limits=batch_limits,
                        on_extract_start=item_hooks[0],
                        on_passage_done=item_hooks[1],
                        on_commit_start=item_hooks[2],
                    )
                    observations += 1
                    entities += report.entities
                    relationships += report.relationships
                    passages += report.passages
                    new_s += report.supports.new
                    supported_s += report.supports.supported
                    recorded_s += report.supports.recorded
                    effective_context = report.effective_context
                    if report.exposure_fingerprint is not None:
                        exposure_fps.append(report.exposure_fingerprint)
                    links.extend(report.link_candidates)
                    if corpus_mode:
                        rev = source.revision
                        si = rev.document.key.source_instance
                        corpus_entries.append(
                            CorpusObservationEntry(
                                source_instance=si,
                                source_key=rev.document.key.native_key,
                                revision_id=rev.revision_id,
                                observation_id=observation_id(si, rev.revision_id),
                                observed_at=rev.timing.observed_at.isoformat(),
                                exposure_fingerprint=report.exposure_fingerprint,
                            )
                        )
                    for code in report.diagnostics:
                        if code not in diagnostics:
                            diagnostics.append(code)
                    rejected.extend(report.rejected)
                    if tracker is not None and meta is not None:
                        with tracker._lock:
                            tracker.observations = observations
                            tracker.entities = entities
                            tracker.relationships = relationships
                            tracker.passages = passages
                            tracker.new_s = new_s
                            tracker.supported_s = supported_s
                            tracker.recorded_s = recorded_s
                            tracker.diagnostics_count = len(diagnostics)
                            tracker.rejected_count = len(rejected)
                        tracker.emit(
                            "item_completed",
                            item=meta,
                            item_elapsed_ms=(perf_counter() - meta.started_at) * 1000.0,
                            message=(
                                f"Ingested {meta.source_key} "
                                f"({report.entities} entities, {report.relationships} relations)"
                            ),
                        )
                        tracker.drop_item(idx)
                    next_item_idx = idx + 1
            elapsed_ms = (perf_counter() - t_start) * 1000.0
            if tracker is not None:
                tracker.emit(
                    "completed",
                    message=(
                        f"Ingested {observations} observation(s) "
                        f"(skipped={skipped}) in {elapsed_ms:.1f}ms"
                    ),
                )
            _LOGGER.info(
                "Ingested %d observations (skipped=%d) in %.1fms: entities=%d relations=%d "
                "passages=%d supports(new=%d,supported=%d,recorded=%d) diagnostics=%d rejected=%d",
                observations,
                skipped,
                elapsed_ms,
                entities,
                relationships,
                passages,
                new_s,
                supported_s,
                recorded_s,
                len(diagnostics),
                len(rejected),
            )
        except IngestCancelledError as exc:
            if tracker is not None:
                failed_meta = tracker.get_item(next_item_idx)
                tracker.emit(
                    "cancelled",
                    item=failed_meta,
                    fallback_index=next_item_idx if failed_meta is None else None,
                    message=str(exc),
                    error=str(exc),
                )
            raise
        except Exception as exc:
            if tracker is not None:
                failed_meta = tracker.get_item(next_item_idx)
                tracker.emit(
                    "failed",
                    item=failed_meta,
                    fallback_index=next_item_idx if failed_meta is None else None,
                    message=f"Failed: {exc}",
                    error=f"{type(exc).__name__}: {exc}",
                )
            raise

    corpus_manifest: CorpusManifest | None = None
    corpus_links: CorpusLinkReport | None = None
    if corpus_mode:
        active_ontology = (
            pipeline.ontology
            if pipeline is not None and pipeline.ontology is not None
            else self._ontology
        )
        linker_fp = corpus_linker_fingerprint(
            top_k=corpus_top_k,
            hops=corpus_hops,
            candidate_threshold=corpus_candidate_threshold,
            ambiguity_margin=corpus_ambiguity_margin,
            allow_same_source_revisions=allow_same_source_revisions,
        )
        corpus_manifest = build_corpus_manifest(
            self,
            corpus_entries,
            skipped=skipped,
            ontology_fingerprint=None if active_ontology is None else active_ontology.fingerprint,
            linker_fingerprint=linker_fp,
        )
        corpus_links = link_corpus(
            self,
            corpus_manifest,
            top_k=corpus_top_k,
            hops=corpus_hops,
            page_size=corpus_page_size,
            max_suggestions=corpus_max_suggestions,
            candidate_threshold=corpus_candidate_threshold,
            ambiguity_margin=corpus_ambiguity_margin,
            allow_same_source_revisions=allow_same_source_revisions,
            sink=corpus_sink,
            on_progress=on_progress,
            cancel_event=cancel_event,
        )

    return IngestManyReport(
        observations=observations,
        entities=entities,
        relationships=relationships,
        passages=passages,
        skipped=skipped,
        supports=SupportStats(new=new_s, supported=supported_s, recorded=recorded_s),
        diagnostics=tuple(diagnostics),
        rejected=tuple(rejected),
        effective_context=effective_context,
        exposure_fingerprint=json_fingerprint(exposure_fps) if exposure_fps else None,
        link_candidates=tuple(links),
        index_ready=self.index_ready,
        strategy=strategy,
        corpus_manifest=corpus_manifest,
        corpus_links=corpus_links,
    )


def read_observation(
    self: KnowledgeBase, source_instance: str, revision_id: str, *, at: datetime | None = None
) -> Observation | None:
    """Read a pinned local structural observation and the exact definition it used."""
    instant = datetime.now(UTC) if at is None else ensure_utc(at)
    with self._read_at(instant, limits=_binding_limits(WriteLimits())) as reader:
        selected = self._record_at(observation_id(source_instance, revision_id), reader)
        if selected is None:
            return None
        props = selected.properties.to_dict()
        if selected.labels != (OBSERVATION_LABEL,) or (
            props["source_instance"],
            props["revision_id"],
        ) != (source_instance, revision_id):
            raise ReadIntegrityError("Stored structural observation does not match its identity")
        fingerprint = props.get("ontology_fingerprint")
        record = self._record_at(definition_id(fingerprint), reader) if fingerprint else None
    ontology = (
        Ontology(_read_definition_at(self, record, fingerprint, instant))
        if fingerprint is not None
        else None
    )
    artifact = props.get("parser_artifact")
    return Observation(
        source_instance,
        revision_id,
        selected.visibility.timing.observed_at,
        ArtifactSpec.model_validate(artifact) if artifact is not None else None,
        ontology,
        tuple(props["diagnostics"]),
    )


def withdraw_observation(
    self: KnowledgeBase, source_instance: str, revision_id: str, *, at: datetime | None = None
) -> WithdrawalReport | None:
    """Retire one observation's supports and only the facts left without any support."""
    now = datetime.now(UTC)
    instant = now if at is None else ensure_utc(at)
    if instant > now:
        raise ValueError("A withdrawal cannot come from the future")
    limits = WriteLimits()
    t_start = perf_counter()
    with log_stage("kb.withdraw", revision_id=revision_id[:24]):
        with self._write_lock:
            # Always authenticate active supports at write time (`now`) so a backdated
            # timestamp can never hide a newer observation's independent support.
            with self._read_at(now, limits=SUPPORT_READ_LIMITS) as reader:
                planned = withdrawal(
                    self._graph,
                    reader,
                    source_instance=source_instance,
                    revision_id=revision_id,
                    visibility=_availability(self, instant),
                    run_id=self._graph.run_id,
                    limits=limits,
                )
            if planned is None:
                _LOGGER.debug("No active observation found for withdrawal")
                return None
            profile, batch, stats = planned
            self._graph.writer(profile=profile, limits=limits).write(batch)
            self._graph.prepare_reads()
        elapsed_ms = (perf_counter() - t_start) * 1000.0
        _LOGGER.info(
            "Withdrew observation in %.1fms: supports=%d rows_retired=%d rows_reinforced=%d",
            elapsed_ms,
            stats.supports,
            stats.rows_retired,
            stats.rows_reinforced,
        )
    return WithdrawalReport(revision_id, stats, self.index_ready)


def ingest_batches_async(
    self: KnowledgeBase,
    batches: Sequence[Enrichment],
    *,
    run_id: str | None = None,
    pipeline: Pipeline | None = None,
    metadata: Mapping[str, Any] | None = None,
    limits: WriteLimits | None = None,
    observed_at: datetime | None = None,
    capture: CapturedDocument | None = None,
    checkpoint_dir: Path | str | None = None,
    on_progress: Callable[[IngestProgress], None] | None = None,
) -> IngestHandle:
    """Ingest pre-built enrichment batches in the background with durable resume checkpoints."""
    return start_batches_ingest(
        self,
        batches,
        run_id=run_id,
        pipeline=pipeline,
        metadata=metadata,
        limits=limits,
        observed_at=observed_at,
        capture=capture,
        checkpoint_dir=checkpoint_dir,
        on_progress=on_progress,
    )


def ingest_docling_async(
    self: KnowledgeBase,
    source: Any,
    client: DoclingServeClient,
    *,
    options: DoclingConvertOptions | None = None,
    document_key: str | None = None,
    source_instance: str | None = None,
    base_revision_id: str | None = None,
    max_pages_per_batch: int = 10,
    run_id: str | None = None,
    pipeline: Pipeline | None = None,
    metadata: Mapping[str, Any] | None = None,
    limits: WriteLimits | None = None,
    observed_at: datetime | None = None,
    checkpoint_dir: Path | str | None = None,
    on_progress: Callable[[IngestProgress], None] | None = None,
) -> IngestHandle:
    """Convert via Docling once, checkpoint locally, and ingest page batches asynchronously."""
    return start_docling_ingest(
        self,
        source,
        client,
        options=options,
        document_key=document_key,
        source_instance=source_instance,
        base_revision_id=base_revision_id,
        max_pages_per_batch=max_pages_per_batch,
        run_id=run_id,
        pipeline=pipeline,
        metadata=metadata,
        limits=limits,
        observed_at=observed_at,
        checkpoint_dir=checkpoint_dir,
        on_progress=on_progress,
    )


def ingest_docling_resumable(
    self: KnowledgeBase,
    source: Any,
    client: DoclingServeClient,
    *,
    options: DoclingConvertOptions | None = None,
    document_key: str | None = None,
    source_instance: str | None = None,
    base_revision_id: str | None = None,
    max_pages_per_batch: int = 10,
    run_id: str | None = None,
    pipeline: Pipeline | None = None,
    metadata: Mapping[str, Any] | None = None,
    limits: WriteLimits | None = None,
    observed_at: datetime | None = None,
    checkpoint_dir: Path | str | None = None,
    on_progress: Callable[[IngestProgress], None] | None = None,
    timeout: float | None = None,
) -> ResumableIngestReport:
    """Synchronous convenience wrapper over :meth:`ingest_docling_async`."""
    return self.ingest_docling_async(
        source,
        client,
        options=options,
        document_key=document_key,
        source_instance=source_instance,
        base_revision_id=base_revision_id,
        max_pages_per_batch=max_pages_per_batch,
        run_id=run_id,
        pipeline=pipeline,
        metadata=metadata,
        limits=limits,
        observed_at=observed_at,
        checkpoint_dir=checkpoint_dir,
        on_progress=on_progress,
    ).wait(timeout=timeout)


def list_ingest_checkpoints(
    self: KnowledgeBase, *, checkpoint_dir: Path | str | None = None
) -> list[dict[str, Any]]:
    """List durable local ingest checkpoint states for this workspace."""
    root = Path(checkpoint_dir) if checkpoint_dir is not None else self._root
    if root is None:
        return []
    store_dir = root if checkpoint_dir is not None else root / ".ingest-checkpoints"
    return IngestCheckpointStore(store_dir).list_runs()


def clear_ingest_checkpoint(
    self: KnowledgeBase, run_id: str, *, checkpoint_dir: Path | str | None = None
) -> bool:
    """Delete one durable local ingest checkpoint directory."""
    root = Path(checkpoint_dir) if checkpoint_dir is not None else self._root
    if root is None:
        return False
    store_dir = root if checkpoint_dir is not None else root / ".ingest-checkpoints"
    return IngestCheckpointStore(store_dir).clear(run_id)
