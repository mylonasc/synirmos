"""Enrichment ingestion, streaming multi-document ingest, observations, and resumable ingest."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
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
from .models import (
    IngestManyReport,
    Observation,
    StructureReport,
    WithdrawalReport,
)
from .preparation import ordered_preparation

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
) -> StructureReport:
    """Persist one observation, parsing once or reusing a pre-parsed contribution.

    Supply the original capture for byte spans; native observations carry
    their capture timestamp explicitly so retries cannot change knowledge time.
    A fact another observation already recorded keeps one current version whose
    supports accumulate; its merge becomes visible from now, never before.
    ``limits`` bounds the whole neutral observation. ``batch_limits`` may
    tighten each temporal commit without splitting the observation transaction.
    """
    t_start = perf_counter()
    parse_ms = 0.0
    if isinstance(source, Enrichment):
        if any(
            value is not None for value in (parser, source_instance, revision_id, parser_artifact)
        ):
            raise ValueError("An enrichment already supplies parser output and source identity")
        batch = source
    else:
        if parser is None or capture is not None:
            raise ValueError("Supply a parser for an input, or capture= for a pre-parsed batch")
        if isinstance(source, CapturedDocument):
            capture = source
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
    )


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
    on_passage_done: Callable[[int, int, bool], None] | None = None,
    on_commit_start: Callable[[], None] | None = None,
    _prepared_run: PipelineRun | None = None,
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
) -> IngestManyReport:
    """Ingest a bounded stream of captured documents via a language-agnostic registry.

    Each matched document is a separate observation. Its physical groups share
    one transaction; earlier observations survive a later document failure.

    With workers > 1, reserve equal byte slots for max_in_flight documents
    (default: workers). Set parallel_callbacks only for thread-safe parsers,
    fallback and extractors safe to invoke speculatively. Graph and hybrid
    extraction always runs in publication order on the calling thread.
    """
    if type(max_observations) is not int or max_observations < 1:
        raise ValueError("max_observations must be a positive integer")
    active = registry if registry is not None else ParserRegistry.default()
    if type(parallel_callbacks) is not bool:
        raise TypeError("parallel_callbacks must be a boolean")
    if workers != 1 and not parallel_callbacks and (registry is not None or fallback is not None):
        raise ValueError("Custom parallel parsers require parallel_callbacks=True")
    if pipeline is not None and not isinstance(pipeline, Pipeline):
        raise TypeError("pipeline must be a Pipeline instance")
    extract_ahead = (
        workers != 1
        and parallel_callbacks
        and pipeline is not None
        and pipeline.context in {"none", "structural"}
    )
    ontology = self._ontology

    def admitted():
        matched = 0
        for source in sources:
            if not isinstance(source, CapturedDocument):
                raise TypeError("ingest_many expects CapturedDocument items")
            if fallback is not None or active.resolve(source) is not None:
                matched += 1
                if matched > max_observations:
                    raise ValueError("Source stream exceeds max_observations")
            yield source

    def prepare(source: CapturedDocument, stop: Event):
        batch = active.parse(source, fallback=fallback)
        if batch is None or not extract_ahead:
            return batch
        _check_timing(source.revision.timing)
        return enrich_with_pipeline(
            batch,
            capture=source,
            ontology=ontology,
            pipeline=pipeline,
            observation_metadata=metadata,
            cancel_event=stop,
        )

    prepared = ordered_preparation(
        admitted(),
        prepare,
        workers=workers,
        max_in_flight=max_in_flight,
        max_in_flight_bytes=max_in_flight_bytes,
        cancel_event=cancel_event,
    )
    observations = entities = relationships = passages = skipped = 0
    new_s = supported_s = recorded_s = 0
    diagnostics: list[str] = []
    rejected: list[str] = []
    links: list[LinkSuggestion] = []
    exposure_fps: list[str] = []
    effective_context = "none"
    t_start = perf_counter()
    with log_stage("kb.ingest_many", max_observations=max_observations), closing(prepared):
        for source, result in prepared:
            if result is None:
                skipped += 1
                continue
            report = ingest_enrichment(
                self,
                result.enrichment if isinstance(result, PipelineRun) else result,
                _prepared_run=result if isinstance(result, PipelineRun) else None,
                cancel_event=cancel_event,
                capture=source,
                pipeline=pipeline,
                metadata=metadata,
                limits=limits,
                batch_limits=batch_limits,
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
            for code in report.diagnostics:
                if code not in diagnostics:
                    diagnostics.append(code)
            rejected.extend(report.rejected)
        elapsed_ms = (perf_counter() - t_start) * 1000.0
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
