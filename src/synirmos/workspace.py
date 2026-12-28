"""Single-owner local acquisition. Shared applications use the trusted host facade."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, RLock
from time import perf_counter
from typing import TYPE_CHECKING, Any, Self, TypeVar
from uuid import UUID, uuid4

from .core.context import ContextRequest, KnowledgeQuery, ResultStatus
from .core.contracts import ArtifactSpec, SourceKey, json_fingerprint
from .core.documents import ContentReference, TextDocument
from .core.graph import ApprovalStatus, GraphWriteBatch, Visibility, WriteLimits
from .core.limits import ReadLimits
from .core.logging import get_logger, log_stage
from .core.primitives import ensure_utc
from .core.temporal import ReadPoint, RevisionTiming, ValidInterval
from .embeddings.hybrid import EmbeddingModel, ItemKind
from .extraction.prior_context import (
    BatchPriorContextCache,
    LinkSuggestion,
    select_prior_context,
)
from .ontology import Ontology
from .parsing.enrichment import Enricher, Enrichment, parse_enriched
from .parsing.registry import ParserRegistry
from .pipeline import (
    CachedPassageExtraction,
    IngestCancelledError,
    Pipeline,
    enrich_with_pipeline,
)
from .processing.ontology.hybrid_index import (
    OntologyHybridIndex,
    OntologyIndexBuildReport,
    OntologySearchHit,
    OntologyTermKind,
)
from .processing.ontology.vocabulary import OntologySlice
from .resumable import (
    IngestCheckpointStore,
    IngestHandle,
    IngestProgress,
    ResumableIngestReport,
    start_batches_ingest,
    start_docling_ingest,
)
from .retrieval.context import RetrievalContext, RetrievalMode
from .retrieval.local import (
    _local_view,
    local_index_status,
    prune_local_indexes,
    retire_local_index,
    retrieve_local,
    sync_local_index,
)
from .retrieval.subgraph import SubgraphPage, read_local_subgraph
from .retrieval.unified_search import (
    KnowledgeSearchService,
    TBoxExposureReceipt,
)
from .sources.text_document import CapturedDocument, capture_text
from .storage.batches import iter_write_batches
from .storage.composition import LEGACY_WORKSPACE_MARKER, LOCAL_WORKSPACE_MARKER, open_graph_store
from .storage.document import document_profile
from .storage.document_ingest import ingest_document
from .storage.errors import ReadIntegrityError
from .storage.index_sync import (
    ANN_AUTO_THRESHOLD,
    IndexStatus,
    PruneReport,
    SyncReport,
    VectorSearchPolicy,
)
from .storage.local_replacement import document_records, lexical_projection, replacement_batch
from .storage.local_supports import (
    SUPPORT_READ_LIMITS,
    SupportStats,
    WithdrawalStats,
    merge_supports,
    withdrawal,
)
from .storage.mappings.document import DocumentMapper
from .storage.mappings.enrichment import OBSERVATION_LABEL, map_enrichment, observation_id
from .storage.mappings.local_ontology import (
    chunk_ids_for,
    definition_id,
    definition_writes,
    read_definition,
)
from .storage.readers import GestaltReadSessionFactory

if TYPE_CHECKING:
    from .integrations.docling.client import DoclingServeClient
    from .integrations.docling.models import DoclingConvertOptions
    from .storage.backends.gestaltdb import GestaltGraphStore

_Source = TypeVar("_Source")
_LOGGER = get_logger(__name__)


@dataclass(frozen=True)
class LocalDocument:
    """Summary of one unreviewed local observation, without the captured bytes."""

    document_id: str
    revision_id: str
    content_digest: str
    byte_length: int
    valid_from: datetime
    observed_at: datetime
    approval: ApprovalStatus
    supersedes_revision_id: str | None = None


@dataclass(frozen=True)
class IngestReport:
    document: LocalDocument
    chunks: int
    sections: int
    diagnostics: tuple[str, ...]
    effective_context: str = "none"
    exposure_fingerprint: str | None = None
    link_candidates: tuple[LinkSuggestion, ...] = ()
    index_ready: bool = False


@dataclass(frozen=True)
class StructureReport:
    revision_id: str
    entities: int
    relationships: int
    passages: int
    diagnostics: tuple[str, ...]
    supports: SupportStats
    rejected: tuple[str, ...] = ()
    effective_context: str = "none"
    exposure_fingerprint: str | None = None
    link_candidates: tuple[LinkSuggestion, ...] = ()
    index_ready: bool = False


@dataclass(frozen=True)
class IngestManyReport:
    observations: int
    entities: int
    relationships: int
    passages: int
    skipped: int
    supports: SupportStats
    diagnostics: tuple[str, ...]
    rejected: tuple[str, ...] = ()
    effective_context: str = "none"
    exposure_fingerprint: str | None = None
    link_candidates: tuple[LinkSuggestion, ...] = ()
    index_ready: bool = False


@dataclass(frozen=True)
class WithdrawalReport:
    revision_id: str
    supports: WithdrawalStats
    index_ready: bool = False


@dataclass(frozen=True)
class Observation:
    source_instance: str
    revision_id: str
    observed_at: datetime
    parser_artifact: ArtifactSpec | None
    ontology: Ontology | None
    diagnostics: tuple[str, ...]


class KnowledgeBase:
    """An isolated local workspace; the caller owns and trusts the directory."""

    def __init__(
        self,
        graph: GestaltGraphStore,
        identity: UUID,
        ontology: Ontology | None = None,
        *,
        root: Path | None = None,
        embeddings: EmbeddingModel | None = None,
    ) -> None:
        self._graph = graph
        self._ontology = ontology
        self._root = root
        self._embeddings = embeddings
        self._last_sync: SyncReport | None = None
        self._last_ontology_sync: OntologyIndexBuildReport | None = None
        self._ontology_index_cache: OntologyHybridIndex | None = None
        self._bound_ontologies: dict[str, datetime] = {}
        self._write_lock = RLock()
        self._sync_lock = RLock()
        self._source = f"local:{identity}"
        self._collection_ids = (DocumentMapper(self._source).collection_id,)

    @property
    def graph(self) -> GestaltGraphStore:
        """Underlying embedded graph store."""
        return self._graph

    @property
    def source_instance(self) -> str:
        """Workspace default source instance identifier."""
        return self._source

    @property
    def collection_ids(self) -> tuple[str, ...]:
        """Workspace default document collection identifiers."""
        return self._collection_ids

    @property
    def ontology(self) -> Ontology | None:
        """Currently bound ontology definition, if any."""
        return self._ontology

    @classmethod
    @contextmanager
    def open(
        cls,
        path: str | Path,
        *,
        ontology: Ontology | None = None,
        embeddings: EmbeddingModel | None = None,
        run_id: str = "local",
    ) -> Iterator[Self]:
        """Open a local workspace with an optional ontology and embedding model.

        Opening a workspace never invokes the embedding model or builds an index.
        """
        if ontology is not None and not isinstance(ontology, Ontology):
            raise TypeError("ontology must be an Ontology definition")
        if embeddings is not None and not (
            callable(getattr(embeddings, "embed_documents", None))
            and callable(getattr(embeddings, "embed_query", None))
        ):
            raise TypeError("embeddings must implement embed_documents and embed_query")
        root = Path(path)
        if root.is_symlink():
            raise ValueError("Expected a local workspace directory, not a symlink")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        graph = root / "graph"
        manifest = root / LOCAL_WORKSPACE_MARKER
        marker = graph / LOCAL_WORKSPACE_MARKER
        if any(
            (directory / LEGACY_WORKSPACE_MARKER).exists()
            or (directory / LEGACY_WORKSPACE_MARKER).is_symlink()
            for directory in (root, graph)
        ):
            raise ValueError("Unsupported local workspace v1; choose a new workspace directory")
        fresh = not any(root.iterdir())
        if fresh:
            identity = uuid4()
            graph.mkdir(mode=0o700)
        else:
            if (
                graph.is_symlink()
                or not graph.is_dir()
                or marker.is_symlink()
                or not marker.is_file()
                or marker.stat().st_size != 32
                or manifest.is_symlink()
                or not manifest.is_file()
                or manifest.stat().st_size != 32
                or manifest.read_bytes() != marker.read_bytes()
            ):
                raise ValueError("Expected an empty directory or an intact local workspace")
            identity = UUID(hex=marker.read_text(encoding="ascii"))
        with open_graph_store(
            graph, profile=document_profile(), run_id=run_id, reopen=True
        ) as store:
            if fresh:
                for target in (marker, manifest):
                    with target.open("x", encoding="ascii") as file:
                        file.write(identity.hex)
            yield cls(store, identity, ontology, root=root, embeddings=embeddings)

    def ingest(
        self,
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
    ) -> StructureReport:
        """Persist one observation, parsing once or reusing a pre-parsed contribution.

        Supply the original capture for byte spans; native observations carry
        their capture timestamp explicitly so retries cannot change knowledge time.
        A fact another observation already recorded keeps one current version whose
        supports accumulate; its merge becomes visible from now, never before.
        The isolated local view stores proposed records only.
        """
        t_start = perf_counter()
        parse_ms = 0.0
        if isinstance(source, Enrichment):
            if any(
                value is not None
                for value in (parser, source_instance, revision_id, parser_artifact)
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
        return self._ingest_enrichment(
            batch,
            capture=capture,
            observed_at=observed_at,
            pipeline=pipeline,
            metadata=metadata,
            limits=limits,
            parse_ms=parse_ms,
            t_start=t_start,
        )

    def _ingest_enrichment(
        self,
        batch: Enrichment,
        *,
        capture: CapturedDocument | None = None,
        observed_at: datetime | None = None,
        pipeline: Pipeline | None = None,
        metadata: Mapping[str, Any] | None = None,
        limits: WriteLimits | None = None,
        parse_ms: float = 0.0,
        t_start: float | None = None,
        load_passage: Callable[[int, str], CachedPassageExtraction | None] | None = None,
        save_passage: Callable[[int, str, CachedPassageExtraction], None] | None = None,
        cancel_event: Event | None = None,
        on_passage_done: Callable[[int, int, bool], None] | None = None,
        on_commit_start: Callable[[], None] | None = None,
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
        if timing.observed_at > datetime.now(UTC):
            raise ValueError("An observation cannot come from the future")
        if timing.info_horizon != timing.observed_at:
            raise ValueError("Local ingestion does not authenticate earlier source availability")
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
            if pipeline is not None:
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
                                None
                                if effective_ontology is None
                                else effective_ontology.fingerprint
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
                ontology_fingerprint, definition = self._ontology_binding(
                    visibility, effective_limits, ontology=effective_ontology
                )
                # Write chunked large ontology definitions in bounded sub-batches (chunks
                # first, manifest last) so multi-MiB ontologies never exceed single-batch
                # max_payload_bytes; keep single inline definitions in the observation batch.
                if definition is not None and isinstance(definition, tuple) and len(definition) > 1:
                    self._write_chunked_definition(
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
                    if writer.encoded_payload_bytes(writes) <= effective_limits.max_payload_bytes:
                        writer.write(writes)
                    else:
                        for sub_batch in iter_write_batches(
                            (*writes.entities, *writes.relationships),
                            context=writes.context,
                            limits=effective_limits,
                            payload_size=writer.encoded_payload_bytes,
                        ):
                            if isinstance(sub_batch, GraphWriteBatch):
                                writer.write(sub_batch)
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
        self,
        sources: Iterable[CapturedDocument],
        *,
        registry: ParserRegistry | None = None,
        fallback: Callable[[CapturedDocument, Enricher], None] | None = None,
        pipeline: Pipeline | None = None,
        metadata: Mapping[str, Any] | None = None,
        max_observations: int = 1024,
        limits: WriteLimits | None = None,
    ) -> IngestManyReport:
        """Ingest a bounded stream of captured documents via a language-agnostic registry.

        Each matched document commits atomically as its own observation, so large
        multi-language repositories stay within per-transaction limits without
        buffering a whole-corpus Python graph.
        """
        if type(max_observations) is not int or max_observations < 1:
            raise ValueError("max_observations must be a positive integer")
        active = registry if registry is not None else ParserRegistry.default()
        observations = entities = relationships = passages = skipped = 0
        new_s = supported_s = recorded_s = 0
        diagnostics: list[str] = []
        rejected: list[str] = []
        links: list[LinkSuggestion] = []
        exposure_fps: list[str] = []
        effective_context = "none"
        t_start = perf_counter()
        with log_stage("kb.ingest_many", max_observations=max_observations):
            for source in sources:
                if not isinstance(source, CapturedDocument):
                    raise TypeError("ingest_many expects CapturedDocument items")
                batch = active.parse(source, fallback=fallback)
                if batch is None:
                    skipped += 1
                    continue
                if observations >= max_observations:
                    raise ValueError("Source stream exceeds max_observations")
                report = self.ingest(
                    batch, capture=source, pipeline=pipeline, metadata=metadata, limits=limits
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

    def _write_chunked_definition(
        self,
        def_writes: tuple,
        *,
        fingerprint: str | None,
        limits: WriteLimits,
    ) -> None:
        from .core.contracts import contract_id
        from .core.graph import GraphProfile, WriteContext
        from .storage.mappings.enrichment import _MAPPING
        from .storage.mappings.local_ontology import CHUNK_LABEL, LABEL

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
            run_id=self._graph.run_id,
            mapping=_MAPPING,
            profile_fingerprint=profile.fingerprint,
        )
        writer = self._graph.writer(profile=profile, limits=limits)
        for sub_batch in iter_write_batches(
            def_writes,
            context=context,
            limits=limits,
            payload_size=writer.encoded_payload_bytes,
        ):
            if isinstance(sub_batch, GraphWriteBatch):
                writer.write(sub_batch)
        self._graph.prepare_reads()

    def _read_definition_at(self, record, fingerprint: str, instant: datetime):
        cids = chunk_ids_for(record)
        if not cids:
            return read_definition(record, fingerprint)
        chunk_limits = ReadLimits(
            max_results=max(4, len(cids) + 2),
            max_output_bytes=max(WriteLimits().max_payload_bytes, len(cids) * 512 * 1024),
        )
        with self._read_at(instant, limits=chunk_limits) as reader:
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

    def _ontology_binding(self, visibility, limits, *, ontology: Ontology | None = None):
        active = ontology if ontology is not None else self._ontology
        if active is None:
            return None, None
        fingerprint = active.fingerprint
        observed_at = visibility.timing.observed_at
        bound_since = self._bound_ontologies.get(fingerprint)
        if bound_since is not None and observed_at >= bound_since:
            return fingerprint, None
        def_id = definition_id(fingerprint)
        if self._graph.current_node(def_id) is None:
            return fingerprint, definition_writes(active._release, visibility)
        with self._read_at(observed_at, limits=self._binding_limits(limits)) as reader:
            existing = self._record_at(def_id, reader)
        if existing is not None:
            self._read_definition_at(existing, fingerprint, observed_at)
            if bound_since is None or observed_at < bound_since:
                self._bound_ontologies[fingerprint] = observed_at
            return fingerprint, None
        return fingerprint, definition_writes(active._release, visibility)

    @staticmethod
    def _binding_limits(limits):
        return ReadLimits(max_results=2, max_output_bytes=limits.max_payload_bytes)

    def observation(
        self, source_instance: str, revision_id: str, *, at: datetime | None = None
    ) -> Observation | None:
        """Read a pinned local structural observation and the exact definition it used."""
        instant = datetime.now(UTC) if at is None else ensure_utc(at)
        with self._read_at(instant, limits=self._binding_limits(WriteLimits())) as reader:
            selected = self._record_at(observation_id(source_instance, revision_id), reader)
            if selected is None:
                return None
            props = selected.properties.to_dict()
            if selected.labels != (OBSERVATION_LABEL,) or (
                props["source_instance"],
                props["revision_id"],
            ) != (source_instance, revision_id):
                raise ReadIntegrityError(
                    "Stored structural observation does not match its identity"
                )
            fingerprint = props.get("ontology_fingerprint")
            record = self._record_at(definition_id(fingerprint), reader) if fingerprint else None
        ontology = (
            Ontology(self._read_definition_at(record, fingerprint, instant))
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
        self, source_instance: str, revision_id: str, *, at: datetime | None = None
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
                        visibility=self._availability(instant),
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

    def _availability(self, instant: datetime) -> Visibility:
        return Visibility(
            source_instance=self._source,
            collection_ids=self._collection_ids,
            approval=ApprovalStatus.PROPOSED,
            timing=RevisionTiming(
                valid=ValidInterval(start=instant), observed_at=instant, info_horizon=instant
            ),
        )

    def cypher(self, query: str, *, params: dict | None = None):
        """Read the trusted local native graph. Not scoped agent or as-of context."""
        return self._graph.query_local(query, params)

    @property
    def _index_dir(self) -> Path:
        if self._root is None:
            raise ValueError("Workspace root directory is required for local search indexing")
        return self._root / "index"

    @property
    def _ontology_index_dir(self) -> Path:
        if self._root is None:
            raise ValueError("Workspace root directory is required for ontology indexing")
        return self._root / "ontology_index"

    @property
    def last_ontology_sync(self) -> OntologyIndexBuildReport | None:
        """Operational report of the most recent ``sync_ontology_index()`` call."""
        return self._last_ontology_sync

    def sync_ontology_index(
        self,
        *,
        ontology: Ontology | None = None,
        embeddings: EmbeddingModel | None = None,
        vector_search: VectorSearchPolicy = "auto",
        ann_threshold: int = ANN_AUTO_THRESHOLD,
        include_retired: bool = False,
        force_rebuild: bool = False,
    ) -> OntologyIndexBuildReport:
        """Build or reuse a standalone hybrid index for the workspace ontology.

        Stored under ``<workspace>/ontology_index/<ontology_fingerprint>/`` with
        zero dependency on GestaltDB commits. Reopening an unchanged ontology
        issues zero embedding calls.
        """
        target_ontology = self._ontology if ontology is None else ontology
        if target_ontology is None:
            raise ValueError(
                "sync_ontology_index() requires an Ontology configured on KnowledgeBase "
                "or passed via ontology="
            )
        active_embedder = self._embeddings if embeddings is None else embeddings
        if active_embedder is None:
            raise ValueError(
                "sync_ontology_index() requires an embedding model configured on KnowledgeBase "
                "or passed via embeddings="
            )
        with self._sync_lock:
            index, report = OntologyHybridIndex.sync(
                self._ontology_index_dir,
                target_ontology,
                embeddings=active_embedder,
                vector_search=vector_search,
                ann_threshold=ann_threshold,
                include_retired=include_retired,
                force_rebuild=force_rebuild,
            )
            if target_ontology is self._ontology:
                self._ontology_index_cache = index
            self._last_ontology_sync = report
            return report

    def ontology_index(
        self,
        *,
        ontology: Ontology | None = None,
        embeddings: EmbeddingModel | None = None,
    ) -> OntologyHybridIndex | None:
        """Reopen an existing synced ontology hybrid index without re-embedding."""
        target_ontology = self._ontology if ontology is None else ontology
        if target_ontology is None or self._root is None:
            return None
        active_embedder = self._embeddings if embeddings is None else embeddings
        if (
            target_ontology is self._ontology
            and embeddings is None
            and self._ontology_index_cache is not None
            and self._ontology_index_cache.ontology.fingerprint == target_ontology.fingerprint
        ):
            return self._ontology_index_cache
        opened = OntologyHybridIndex.open_current(
            self._ontology_index_dir,
            target_ontology,
            embeddings=active_embedder,
        )
        if opened is not None and target_ontology is self._ontology and embeddings is None:
            self._ontology_index_cache = opened
        return opened

    def search_service(
        self,
        *,
        ontology_index: OntologyHybridIndex | None = None,
        embeddings: EmbeddingModel | None = None,
    ) -> KnowledgeSearchService:
        """Create a unified read-only hybrid + graph search service over TBox and ABox."""
        return KnowledgeSearchService.from_kb(
            self,
            ontology_index=ontology_index,
            embeddings=embeddings,
        )

    def search_ontology(
        self,
        query: str,
        *,
        top_k: int = 10,
        mode: str = "hybrid",
        kind: OntologyTermKind | None = None,
        branch: str | None = None,
        subset: str | None = None,
        namespace: str | None = None,
        expand_hops: int = 0,
        max_classes: int = 20,
        max_predicates: int = 8,
    ) -> tuple[tuple[OntologySearchHit, ...], OntologySlice | None, TBoxExposureReceipt]:
        """Convenience wrapper around :meth:`KnowledgeSearchService.search_ontology`."""
        return self.search_service().search_ontology(
            query,
            top_k=top_k,
            mode=mode,  # type: ignore[arg-type]
            kind=kind,
            branch=branch,
            subset=subset,
            namespace=namespace,
            expand_hops=expand_hops,
            max_classes=max_classes,
            max_predicates=max_predicates,
        )

    @property
    def last_sync(self) -> SyncReport | None:
        """Operational report of the most recent ``sync_index()`` call on this handle."""
        return self._last_sync

    @property
    def index_ready(self) -> bool:
        """Whether the current view has a ready, unretired LanceDB generation."""
        if self._root is None:
            return False
        return self.index_status().ready

    def index_status(
        self,
        *,
        as_of: datetime | None = None,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
    ) -> IndexStatus:
        """Inspect index readiness without mutating files or invoking the embedding model."""
        return local_index_status(
            self._graph,
            self._index_dir,
            embedder=self._embeddings,
            ontology_fingerprint=None if self._ontology is None else self._ontology.fingerprint,
            as_of=as_of,
            valid_time=valid_time,
            info_horizon=info_horizon,
        )

    def retire_index(self, generation_id: str) -> None:
        """Logically retire a generation (fail closed even after reopen; files preserved)."""
        retire_local_index(self._index_dir, generation_id)

    def prune_retired_indexes(self) -> PruneReport:
        """Reclaim disk space for retired generations not referenced by active pins."""
        with self._sync_lock:
            return prune_local_indexes(self._index_dir)

    def sync_index(
        self,
        *,
        as_of: datetime | None = None,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        force_rebuild: bool = False,
        retire_previous: bool = False,
        prune_retired: bool = False,
        vector_search: VectorSearchPolicy = "exact",
        ann_threshold: int = ANN_AUTO_THRESHOLD,
    ) -> str:
        """Incrementally sync or rebuild a sealed LanceDB generation; returns generation_id."""
        with self._sync_lock:
            report = sync_local_index(
                self._graph,
                self._index_dir,
                embedder=self._embeddings,
                ontology_fingerprint=None if self._ontology is None else self._ontology.fingerprint,
                as_of=as_of,
                valid_time=valid_time,
                info_horizon=info_horizon,
                force_rebuild=force_rebuild,
                retire_previous=retire_previous,
                prune_retired=prune_retired,
                vector_search=vector_search,
                ann_threshold=ann_threshold,
            )
            self._last_sync = report
            return report.generation_id

    def retrieve(
        self,
        query: str = "",
        *,
        mode: RetrievalMode = "hybrid",
        top_k: int = 5,
        hops: int = 1,
        fanout: int = 10,
        max_tokens: int | None = None,
        as_of: datetime | None = None,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        seed_kinds: tuple[ItemKind, ...] = ("chunk", "entity", "relation"),
        entity_ids: Iterable[str] | None = None,
        relationship_ids: Iterable[str] | None = None,
        labels: Iterable[str] | None = None,
        predicates: Iterable[str] | None = None,
        relations: Iterable[str] | None = None,
        filters: Mapping[str, Any] | None = None,
        seed_filters: Mapping[str, Any] | None = None,
        entity_types: Iterable[str] | None = None,
        include_subclasses: bool = True,
        reasoning: bool = False,
        max_inferences: int = 100,
        max_reasoning_steps: int = 3,
        candidate_k: int | None = None,
        passage_budget_ratio: float = 0.35,
    ) -> RetrievalContext:
        """Retrieve bounded, cited context across lexical, vector, hybrid, or graph modes."""
        return retrieve_local(
            self._graph,
            self._index_dir,
            query,
            mode=mode,
            embedder=self._embeddings,
            ontology_fingerprint=None if self._ontology is None else self._ontology.fingerprint,
            ontology_release=None if self._ontology is None else self._ontology._release,
            top_k=top_k,
            hops=hops,
            fanout=fanout,
            max_tokens=max_tokens,
            as_of=as_of,
            valid_time=valid_time,
            info_horizon=info_horizon,
            seed_kinds=seed_kinds,
            entity_ids=entity_ids,
            relationship_ids=relationship_ids,
            labels=labels,
            predicates=predicates,
            relations=relations,
            filters=filters,
            seed_filters=seed_filters,
            entity_types=entity_types,
            include_subclasses=include_subclasses,
            reasoning=reasoning,
            max_inferences=max_inferences,
            max_reasoning_steps=max_reasoning_steps,
            candidate_k=candidate_k,
            passage_budget_ratio=passage_budget_ratio,
        )

    def subgraph(
        self,
        *,
        document_id: str | None = None,
        revision_id: str | None = None,
        filters: Mapping[str, Any] | None = None,
        entity_types: Iterable[str] | None = None,
        include_subclasses: bool = True,
        labels: Iterable[str] | None = None,
        predicates: Iterable[str] | None = None,
        seed_entity_ids: Iterable[str] | None = None,
        query: str | None = None,
        query_mode: RetrievalMode = "graph",
        top_k: int = 10,
        hops: int = 1,
        fanout: int = 25,
        include_structure: bool = False,
        include_evidence: bool = True,
        limit: int = 100,
        max_edges: int = 250,
        cursor: str | None = None,
        as_of: datetime | None = None,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
    ) -> SubgraphPage:
        """Read a scoped, deterministically paginated subgraph slice with bounded work."""
        return read_local_subgraph(
            self._graph,
            self._index_dir,
            embedder=self._embeddings,
            ontology_fingerprint=None if self._ontology is None else self._ontology.fingerprint,
            ontology_release=None if self._ontology is None else self._ontology._release,
            document_id=document_id,
            revision_id=revision_id,
            filters=filters,
            entity_types=entity_types,
            include_subclasses=include_subclasses,
            labels=labels,
            predicates=predicates,
            seed_entity_ids=seed_entity_ids,
            query=query,
            query_mode=query_mode,
            top_k=top_k,
            hops=hops,
            fanout=fanout,
            include_structure=include_structure,
            include_evidence=include_evidence,
            limit=limit,
            max_edges=max_edges,
            cursor=cursor,
            as_of=as_of,
            valid_time=valid_time,
            info_horizon=info_horizon,
        )

    def document(self, key: str, *, at: datetime | None = None) -> LocalDocument | None:
        """Read one document at an instant, using that instant as the knowledge cutoff."""
        instant = datetime.now(UTC) if at is None else ensure_utc(at)
        identifier = SourceKey(source_instance=self._source, native_key=key).identifier("document")
        with self._read_at(instant) as reader:
            entity = self._document_record(identifier, reader)
        return self._summary(entity) if entity is not None else None

    @contextmanager
    def _read_at(self, instant, *, limits: ReadLimits | None = None):
        scope = _local_view(
            self._graph,
            ReadPoint(valid_time=instant, info_horizon=instant),
            limits=limits or ReadLimits(),
        )
        with GestaltReadSessionFactory(self._graph).open(scope) as session:
            yield session.reader

    @staticmethod
    def _record_at(identifier, reader):
        result = reader.read(
            ContextRequest(
                scope=reader.scope,
                subject_id=identifier,
                query=KnowledgeQuery(entity_ids=(identifier,), relationship_ids=()),
            )
        )
        if result.status != ResultStatus.COMPLETE or result.gaps:
            raise ReadIntegrityError("Incomplete local record read")
        if not result.entities:
            return None
        (entity,) = result.entities
        return entity

    @classmethod
    def _document_record(cls, identifier, reader):
        entity = cls._record_at(identifier, reader)
        if entity is None:
            return None
        if entity.labels != ("Document",):
            raise ValueError("Key does not name a local text document")
        return entity

    @staticmethod
    def _summary(entity):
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

    def replace_text(
        self,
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
            current = self._document_record(identifier, reader)
            if current is None:
                raise ValueError("Cannot replace a missing local document")
            props = current.properties.to_dict()
            replay = (
                props.get("supersedes_revision_id") == replacing
                and props["content_digest"] == digest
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
        captured = capture_text(
            text, document=TextDocument(key=source_key, title=key), timing=timing
        )
        revision = captured.revision.model_copy(update={"supersedes_revision_id": replacing})
        captured = replace(captured, revision=revision)
        visibility = current.visibility.model_copy(update={"timing": timing})
        if prior is None:
            parsed, chunks, _ = lexical_projection(captured, visibility, limits=effective_limits)
            return IngestReport(
                self._summary(current),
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
        self,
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
            doc = ingest_document(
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

    def ingest_batches_async(
        self,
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
        """Ingest pre-built enrichment batches in the background with durable resume checkpoints.

        Per-passage extraction runs outside the write lock so concurrent ``retrieve()``
        and ``cypher()`` reads remain non-blocking. Re-invoking with the same ``run_id``
        after a transient failure or cancellation reuses already-checkpointed passages
        and already-committed batches.
        """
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
        self,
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
        """Convert via Docling once, checkpoint locally, and ingest page batches asynchronously.

        Conversion and per-passage extraction both execute without holding the write lock
        and are durably checkpointed so retries never re-run Docling conversion or
        already-completed passages.
        """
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
        self,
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
        self, *, checkpoint_dir: Path | str | None = None
    ) -> list[dict[str, Any]]:
        """List durable local ingest checkpoint states for this workspace."""
        root = Path(checkpoint_dir) if checkpoint_dir is not None else self._root
        if root is None:
            return []
        store_dir = root if checkpoint_dir is not None else root / ".ingest-checkpoints"
        return IngestCheckpointStore(store_dir).list_runs()

    def clear_ingest_checkpoint(
        self, run_id: str, *, checkpoint_dir: Path | str | None = None
    ) -> bool:
        """Delete one durable local ingest checkpoint directory."""
        root = Path(checkpoint_dir) if checkpoint_dir is not None else self._root
        if root is None:
            return False
        store_dir = root if checkpoint_dir is not None else root / ".ingest-checkpoints"
        return IngestCheckpointStore(store_dir).clear(run_id)

    # ------------------------------------------------------------------
    # Opt-in lifecycle, staging, ontology evolution, and reasoning seams
    # ------------------------------------------------------------------

    def ingest_document(
        self,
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
            return ingest_document(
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

    @contextmanager
    def read_view(
        self,
        *,
        as_of: datetime | None = None,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        ontology_release: str | None = None,
        rule_pack_id: str | None = None,
        event_end: datetime | None = None,
        through_commit: int | None = None,
        limits: ReadLimits | None = None,
        graph_profile_fingerprint: str | None = None,
    ):
        """Open a pinned neutral ``ReadView`` session over this workspace."""
        from .core.graph import ReadView
        from .retrieval.local import resolve_read_point
        from .storage.document import LOCAL_READ_PROFILE_FINGERPRINT

        point = resolve_read_point(
            as_of=as_of, valid_time=valid_time, info_horizon=info_horizon
        ).point
        active_limits = limits or ReadLimits()
        with GestaltReadSessionFactory(self._graph).open_pinned(
            point=point,
            graph_profile_fingerprint=graph_profile_fingerprint or LOCAL_READ_PROFILE_FINGERPRINT,
            scope_builder=lambda pin: ReadView(snapshot=pin, limits=active_limits),
            through_commit=through_commit,
            ontology_release=ontology_release,
            rule_pack_id=rule_pack_id,
            event_end=event_end,
        ) as session:
            yield session

    def publish_ontology(
        self,
        ontology_or_document,
        *,
        version: str | None = None,
        at: datetime | None = None,
        created_by: str = "local",
        supersedes: str | None = None,
        base_iri: str | None = None,
        limits: WriteLimits | None = None,
    ):
        """Persist one immutable ontology release into the workspace graph."""
        from .processing.ontology.document import OntologyDocument
        from .processing.ontology.rdf import DEFAULT_BASE_IRI
        from .processing.ontology.registry import OntologyRegistry
        from .staging.workflow import make_published_release
        from .storage.mappings.ontology_bundle import (
            OntologyBundleMapper,
            publish_bundle_release,
        )

        active_at = ensure_utc(at) if at is not None else datetime.now(UTC)
        if isinstance(ontology_or_document, OntologyDocument):
            doc = ontology_or_document
            release = doc.release(at=active_at, created_by=created_by)
        elif isinstance(ontology_or_document, Ontology):
            base_release = ontology_or_document._release
            reg = OntologyRegistry(
                classes=base_release.classes,
                properties=base_release.properties,
                updated_at=active_at,
            )
            doc = OntologyDocument.from_registry(
                reg,
                version=version or base_release.version,
                supersedes=supersedes,
                base_iri=base_iri or DEFAULT_BASE_IRI,
            )
            release = doc.release(at=active_at, created_by=created_by)
        elif isinstance(ontology_or_document, OntologyRegistry):
            if not version:
                raise ValueError("version is required when publishing an OntologyRegistry")
            doc = OntologyDocument.from_registry(
                ontology_or_document,
                version=version,
                supersedes=supersedes,
                base_iri=base_iri or DEFAULT_BASE_IRI,
            )
            release = doc.release(at=active_at, created_by=created_by)
        else:
            raise TypeError(
                "ontology_or_document must be an Ontology, OntologyDocument, or OntologyRegistry"
            )
        mapper = OntologyBundleMapper()
        with self._write_lock:
            publish_bundle_release(
                self._graph,
                release,
                mapper=mapper,
                run_id=self._graph.run_id,
                limits=limits,
                document=doc,
            )
        self._ontology = Ontology(release)
        return make_published_release(release, mapper.release_id(release.version))

    def select_ontology(
        self,
        *,
        as_of: datetime | None = None,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        activation_id: str | None = None,
        limits: ReadLimits | None = None,
    ):
        """Load the active or pinned ontology release from the workspace graph."""
        from .staging.workflow import make_published_release
        from .storage.mappings.ontology import GraphOntologyContextProvider

        provider = GraphOntologyContextProvider()
        with self.read_view(
            as_of=as_of,
            valid_time=valid_time,
            info_horizon=info_horizon,
            ontology_release=activation_id,
            limits=limits,
        ) as session:
            policy = (
                provider.select(reader=session.reader)
                if activation_id is None
                else provider.select_pinned(reader=session.reader)
            )
        return make_published_release(policy.release, policy.activation_id)

    def stage_ontology_induction(
        self,
        sample,
        *,
        at: datetime | None = None,
        ontology_release: str | None = None,
        model,
        prompt,
        propose,
        limits=None,
        brief: str = "",
        query=None,
        read_limits: ReadLimits | None = None,
    ):
        """Run bounded ontology induction and stage proposals without mutating the graph."""
        from .processing.ontology.induction import run_induction
        from .processing.ontology.induction_review import stage_induction
        from .storage.mappings.ontology import GraphOntologyContextProvider

        provider = GraphOntologyContextProvider()
        active_at = ensure_utc(at) if at is not None else datetime.now(UTC)
        with self.read_view(
            as_of=active_at,
            ontology_release=ontology_release,
            limits=read_limits,
        ) as session:
            policy = (
                provider.select(reader=session.reader)
                if ontology_release is None
                else provider.select_pinned(reader=session.reader)
            )
            if session.scope.snapshot.ontology_release != policy.activation_id:
                with self.read_view(
                    as_of=active_at,
                    ontology_release=policy.activation_id,
                    limits=read_limits,
                ) as pinned:
                    run = run_induction(
                        sample,
                        scope=pinned.scope,
                        release=policy.release,
                        release_id=policy.activation_id,
                        model=model,
                        prompt=prompt,
                        propose=propose,
                        limits=limits,
                        brief=brief,
                        reader=pinned.reader if query is not None else None,
                        query=query,
                    )
            else:
                run = run_induction(
                    sample,
                    scope=session.scope,
                    release=policy.release,
                    release_id=policy.activation_id,
                    model=model,
                    prompt=prompt,
                    propose=propose,
                    limits=limits,
                    brief=brief,
                    reader=session.reader if query is not None else None,
                    query=query,
                )
        staged = (
            stage_induction(run, base=policy.release, activation_id=policy.activation_id)
            if run.abstention is None and run.proposals
            else None
        )
        return run, staged

    def apply_ontology_induction(
        self,
        stage,
        review,
        *,
        version: str,
        at: datetime,
        audit_path: str | Path,
        base_iri: str | None = None,
    ):
        """Apply a reviewed staged ontology induction atomically as a new immutable release."""
        from .storage.mappings.induced_release import publish_induced_release
        from .storage.mappings.ontology_bundle import OntologyBundleMapper

        active_at = ensure_utc(at)
        mapper = OntologyBundleMapper()
        with self._write_lock:
            with self.read_view(
                as_of=active_at,
                graph_profile_fingerprint=mapper.profile.fingerprint,
            ) as session:
                reviewed = publish_induced_release(
                    self._graph,
                    stage,
                    review,
                    current_scope=session.scope,
                    mapper=mapper,
                    version=version,
                    at=active_at,
                    audit_path=Path(audit_path),
                    run_id=self._graph.run_id,
                    base_iri=base_iri,
                )
        self._ontology = Ontology(reviewed.release)
        return reviewed

    def staging(
        self,
        staging_path: str | Path,
        *,
        ontology: Ontology | None = None,
        release=None,
        source_instance: str = "resolution:canonical",
        resolution=None,
        limits: WriteLimits | None = None,
    ):
        """Open an opt-in ``KnowledgeStaging`` workflow for proposing, reviewing, and applying KG changes."""
        from .staging.workflow import KnowledgeStaging, PublishedRelease

        if release is not None:
            if not isinstance(release, PublishedRelease):
                raise TypeError("release must be a PublishedRelease")
            schema = release.schema
            release_id: str | None = release.activation_id
        else:
            active = ontology if ontology is not None else self._ontology
            if active is None:
                raise ValueError("staging requires an ontology or published release")
            schema = active.schema
            release_id = None
        return KnowledgeStaging(
            self._graph,
            staging_path=staging_path,
            schema=schema,
            ontology_release_id=release_id,
            run_id=self._graph.run_id,
            source_instance=source_instance,
            resolution=resolution,
            limits=limits,
        )

    def reasoning(self, session, *, frozen_reads: Mapping[str, bytes] | None = None, limits=None):
        """Open a bounded ``GestaltPointReasoningSession`` over a pinned read session."""
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.point_reasoning import GestaltPointReasoningSession

        return GestaltPointReasoningSession(
            session.reader,
            GraphOntologyContextProvider(),
            frozen_reads=dict(frozen_reads or {}),
            limits=limits,
        )

    def publish_rule_pack(
        self,
        pack,
        *,
        source_instance: str = "reasoning:rule-packs",
        limits: WriteLimits | None = None,
    ) -> str:
        """Persist a versioned reasoning ``RulePack`` into the workspace graph."""
        from .storage.composition import publish_items
        from .storage.mappings.rule_pack import RulePackMapper

        mapper = RulePackMapper(source_instance=source_instance)
        with self._write_lock:
            publish_items(
                self._graph,
                (mapper.project(pack),),
                mapper=mapper,
                run_id=self._graph.run_id,
                capture_id=pack.fingerprint,
                limits=limits,
            )
        return mapper.identifier(pack)

    def publish_world_accessibility(
        self,
        accessibility,
        *,
        timing: RevisionTiming | None = None,
        source_instance: str = "reasoning:world-access",
        limits: WriteLimits | None = None,
    ) -> str:
        """Persist a modal ``WorldAccessibility`` link into the workspace graph."""
        from .storage.composition import publish_items
        from .storage.mappings.accessibility import WorldAccessMapper

        active_timing = timing
        if active_timing is None:
            now = datetime.now(UTC)
            active_timing = RevisionTiming(
                valid=ValidInterval(start=now), observed_at=now, info_horizon=now
            )
        mapper = WorldAccessMapper(source_instance=source_instance)
        item = mapper.project(accessibility, active_timing)
        with self._write_lock:
            publish_items(
                self._graph,
                (item,),
                mapper=mapper,
                run_id=self._graph.run_id,
                capture_id=item.entity_id,
                limits=limits,
            )
        return item.entity_id

    def merge_entities(
        self,
        decision,
        *,
        ontology_release: str,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        source_instance: str = "resolution:equality",
        limits: WriteLimits | None = None,
        read_limits: ReadLimits | None = None,
    ):
        """Record a reversible entity equivalence merge at the current commit head."""
        from .runtime.equality import merge_reviewed_equality
        from .storage.mappings.equality import EqualityMapper
        from .storage.mappings.ontology import GraphOntologyContextProvider

        mapper = EqualityMapper(source_instance=source_instance)
        provider = GraphOntologyContextProvider()
        decided_at = decision.review.decided_at
        with self._write_lock:
            with self.read_view(
                valid_time=valid_time or decided_at,
                info_horizon=info_horizon or decided_at,
                ontology_release=ontology_release,
                limits=read_limits,
            ) as session:
                ont = provider.select_pinned(reader=session.reader)
                writer = self._graph.writer(profile=mapper.profile, limits=limits)
                receipt = merge_reviewed_equality(
                    decision,
                    reader=session.reader,
                    ontology=ont,
                    mapper=mapper,
                    writer=writer,
                    run_id=self._graph.run_id,
                )
            self._graph.prepare_reads()
        return receipt

    def unmerge_entities(
        self,
        decision,
        *,
        ontology_release: str,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        source_instance: str = "resolution:equality",
        limits: WriteLimits | None = None,
        read_limits: ReadLimits | None = None,
    ):
        """Reverse a previously recorded entity equivalence merge."""
        from .runtime.equality import unmerge_reviewed_equality
        from .storage.mappings.equality import EqualityMapper
        from .storage.mappings.ontology import GraphOntologyContextProvider

        mapper = EqualityMapper(source_instance=source_instance)
        provider = GraphOntologyContextProvider()
        decided_at = decision.review.decided_at
        with self._write_lock:
            with self.read_view(
                valid_time=valid_time or decided_at,
                info_horizon=info_horizon or decided_at,
                ontology_release=ontology_release,
                limits=read_limits,
            ) as session:
                ont = provider.select_pinned(reader=session.reader)
                writer = self._graph.writer(profile=mapper.profile, limits=limits)
                receipt = unmerge_reviewed_equality(
                    decision,
                    reader=session.reader,
                    ontology=ont,
                    mapper=mapper,
                    writer=writer,
                    run_id=self._graph.run_id,
                )
            self._graph.prepare_reads()
        return receipt

    def record_synthesis(
        self,
        decision,
        *,
        ontology_release: str,
        revisions: Mapping[str, bytes],
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        source_instance: str = "synthesis:reviewed",
        limits: WriteLimits | None = None,
        read_limits: ReadLimits | None = None,
    ):
        """Record a cross-passage synthesis claim grounded in multiple evidence passages."""
        from .runtime.synthesis import record_reviewed_synthesis
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.mappings.synthesis import SynthesisMapper

        provider = GraphOntologyContextProvider()
        mapper = SynthesisMapper(source_instance=source_instance)
        decided_at = decision.review.decided_at
        with self._write_lock:
            with self.read_view(
                valid_time=valid_time or decided_at,
                info_horizon=info_horizon or decided_at,
                ontology_release=ontology_release,
                limits=read_limits,
            ) as session:
                ont = provider.select_pinned(reader=session.reader)
                writer = self._graph.writer(profile=mapper.profile, limits=limits)
                receipt = record_reviewed_synthesis(
                    decision,
                    reader=session.reader,
                    ontology=ont,
                    revisions=dict(revisions),
                    mapper=mapper,
                    writer=writer,
                    run_id=self._graph.run_id,
                )
            self._graph.prepare_reads()
        return receipt

    def retract_synthesis(
        self,
        retraction,
        *,
        ontology_release: str,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        source_instance: str = "synthesis:reviewed",
        limits: WriteLimits | None = None,
        read_limits: ReadLimits | None = None,
    ):
        """Retract a previously recorded cross-passage synthesis claim."""
        from .runtime.synthesis import retract_reviewed_synthesis
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.mappings.synthesis import SynthesisMapper

        provider = GraphOntologyContextProvider()
        mapper = SynthesisMapper(source_instance=source_instance)
        decided_at = retraction.review.decided_at
        with self._write_lock:
            with self.read_view(
                valid_time=valid_time or decided_at,
                info_horizon=info_horizon or decided_at,
                ontology_release=ontology_release,
                limits=read_limits,
            ) as session:
                ont = provider.select_pinned(reader=session.reader)
                writer = self._graph.writer(profile=mapper.profile, limits=limits)
                receipt = retract_reviewed_synthesis(
                    retraction,
                    reader=session.reader,
                    ontology=ont,
                    mapper=mapper,
                    writer=writer,
                    run_id=self._graph.run_id,
                )
            self._graph.prepare_reads()
        return receipt

    def revise_support(
        self,
        change,
        *,
        ontology_release: str,
        valid_time: datetime | None = None,
        info_horizon: datetime | None = None,
        domain_predicates: tuple[str, ...] | None = None,
        source_instance: str = "resolution:canonical",
        frozen_reads: Mapping[str, bytes] | None = None,
        limits: WriteLimits | None = None,
        read_limits: ReadLimits | None = None,
    ):
        """Revise or retract one published support edge."""
        from .runtime.supports import revise_published_support
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.mappings.resolved import ResolvedMapper

        provider = GraphOntologyContextProvider()
        decided_at = change.review.decided_at
        with self._write_lock:
            with self.read_view(
                valid_time=valid_time or decided_at,
                info_horizon=info_horizon or decided_at,
                ontology_release=ontology_release,
                limits=read_limits,
            ) as session:
                ont = provider.select_pinned(reader=session.reader)
                predicates = (
                    domain_predicates
                    if domain_predicates is not None
                    else tuple(sorted(p.property_id for p in ont.release.properties))
                )
                mapper = ResolvedMapper(
                    source_instance=source_instance, domain_predicates=predicates
                )
                writer = self._graph.writer(profile=mapper.profile, limits=limits)
                receipt = revise_published_support(
                    change,
                    reader=session.reader,
                    ontology=ont,
                    mapper=mapper,
                    writer=writer,
                    run_id=self._graph.run_id,
                    frozen_reads=frozen_reads,
                )
            self._graph.prepare_reads()
        return receipt
