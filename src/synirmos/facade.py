"""Simplified public API over the merged ontology internals (Stage 6).

`Synirmos.open` is the one obvious entry point. The facade composes stores,
documents, bundles, scoped sessions and retrieval; it never invents
principals, policies, or approvals — the host supplies every trust input.
All lower-level mappers, readers, pins and policies remain importable for
advanced use.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType

from .core.context import EvidenceRecord, ExposureSet
from .core.contracts import SourceKey, contract_id, json_fingerprint
from .core.documents import ChunkOccurrence, DocumentRevision, SourceSpan, TextDocument
from .core.extraction import (
    ExtractionCandidates,
    ExtractionLimits,
    ExtractionOperation,
    ExtractionSubject,
    ReviewDecision,
)
from .core.graph import (
    ApprovalStatus,
    Properties,
    ScopeGrant,
    ScopeRequest,
    Visibility,
    WriteLimits,
)
from .core.limits import ReadLimits
from .core.models import CoverageGap, ensure_utc
from .core.parsing import ParsedDocument, TextSection
from .core.ports.documents import DocumentChunker, DocumentParser
from .core.ports.extraction import Extractor
from .core.reasoning import PointReasoningLimits, ReasoningSession, RulePack, WorldAccessibility
from .core.supports import (
    ReviewedEqualityMerge,
    ReviewedEqualityUnmerge,
    ReviewedSupportChange,
)
from .core.synthesis import SynthesisDecision, SynthesisRetraction
from .core.temporal import ReadPoint, RevisionTiming, ValidInterval
from .extraction.profiles import profile_for_extractor, propose_and_validate
from .parsing.chunking import ChunkingSettings, LangChainChunker
from .parsing.text import TextParser
from .processing.ontology.compiler import compile_schema
from .processing.ontology.document import OntologyDocument
from .processing.ontology.models import OntologyClass, OntologyRelease, OntologyStatus
from .processing.ontology.rdf import import_ontology_document
from .processing.ontology.registry import OntologyRegistry
from .resolution import ResolutionMap
from .retrieval.retriever import retrieve
from .runtime.publication import PublicationReceipt, publish_approved
from .sources.text_document import capture_bytes, capture_text
from .staging.store import StagingStore
from .storage.batches import MappingItem, iter_write_batches
from .storage.composition import open_graph_store, publish_items, scoped_session
from .storage.mappings.document import DocumentMapper
from .storage.mappings.evidence import EvidenceMapper
from .storage.write_policy import WritePolicy

__all__ = [
    "IngestedDocument",
    "KnowledgePublisher",
    "KnowledgeStore",
    "OntologyGateway",
    "PublicationTrace",
    "PublishedRelease",
    "Session",
    "Synirmos",
    "TrustedAccess",
    "ValidatedProposal",
]


@dataclass(frozen=True)
class TrustedAccess:
    """Host-issued read authority; constructing it grants nothing by itself."""

    principal_id: str
    authorization_fingerprint: str
    source_instances: tuple[str, ...]
    collection_ids: tuple[str, ...]
    approvals: tuple[ApprovalStatus, ...] = (ApprovalStatus.APPROVED,)
    limits: ReadLimits = ReadLimits()


@dataclass(frozen=True)
class PublishedRelease:
    """A release plus the activation ID that selects it exactly."""

    release: OntologyRelease
    activation_id: str


@dataclass(frozen=True)
class IngestedDocument:
    """Reusable captured, parsed, and chunked result from ``KnowledgeStore.ingest_document``."""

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
        """Build a byte-grounded ``ExtractionSubject`` for a chunk, section, or span."""

        if isinstance(target, ChunkOccurrence):
            span = target.span
            occurrence_id = (
                target.occurrence_id if chunk_occurrence_id is None else chunk_occurrence_id
            )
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
            occurrence_id = chunk_occurrence_id
            if occurrence_id is None:
                covering = [
                    chunk.occurrence_id
                    for chunk in self.chunks
                    if chunk.span.start <= span.start and span.end <= chunk.span.end
                ]
                if len(covering) == 1:
                    occurrence_id = covering[0]
        text = span.extract(self.data).decode(self.revision.encoding)
        return ExtractionSubject(
            revision=self.revision,
            span=span,
            text=text,
            visibility=self.visibility,
            chunk_occurrence_id=occurrence_id,
        )


@dataclass(frozen=True)
class ValidatedProposal:
    """Validated unapproved proposals plus their captured source bytes; nothing published."""

    candidates: ExtractionCandidates
    gaps: tuple[CoverageGap, ...]
    original: bytes


@dataclass(frozen=True)
class PublicationTrace:
    """Audit trail of one explicitly reviewed publication; inspectable on demand."""

    staged_id: str
    receipt: PublicationReceipt
    decision_id: str
    status: ApprovalStatus


class KnowledgePublisher:
    """Reusable per-run write composer over existing mappers, staging, and resolution.

    Holds write policy and writers only; never invents read authority, approvals,
    or identity merges. Proposing requires an explicit host-opened read ``Session``;
    publishing requires an explicit host ``ReviewDecision``.
    """

    def __init__(
        self,
        store,
        *,
        ontology: PublishedRelease,
        policy: WritePolicy,
        staging_path: str | Path,
        resolution: ResolutionMap | None = None,
        source_instance: str = "resolution:canonical",
        run_id: str = "synirmos",
        limits: WriteLimits | None = None,
    ) -> None:
        from .storage.mappings.resolved import ResolvedMapper

        self._store = store
        self._ontology = ontology
        self._policy = policy
        self._run_id = run_id
        self._source_instance = source_instance
        self._schema = compile_schema(ontology.release)
        predicates = tuple(
            prop.property_id
            for prop in ontology.release.properties
            if prop.datatype is None and prop.status == OntologyStatus.ACTIVE
        )
        self._claims = ResolvedMapper(
            source_instance=source_instance,
            domain_predicates=predicates,
        )
        self._evidence = EvidenceMapper()
        self._resolved_writer = store.writer(
            profile=self._claims.profile, policy=policy, limits=limits
        )
        self._evidence_writer = store.writer(
            profile=self._evidence.profile, policy=policy, limits=limits
        )
        self._staging = StagingStore(staging_path)
        self._resolution = resolution if resolution is not None else ResolutionMap()

    @property
    def schema(self):
        return self._schema

    @property
    def staging(self) -> StagingStore:
        return self._staging

    @property
    def resolution(self) -> ResolutionMap:
        return self._resolution

    @property
    def source_instance(self) -> str:
        return self._source_instance

    @property
    def claims_collection_id(self) -> str:
        return self._claims.collection_id

    def propose(
        self,
        target: IngestedDocument | ExtractionSubject,
        extractor: Extractor,
        *,
        session: Session,
        span: ChunkOccurrence | TextSection | SourceSpan | None = None,
        exposure: ExposureSet | None = None,
        original: bytes | None = None,
        limits: ExtractionLimits | None = None,
        run_id: str | None = None,
    ) -> ValidatedProposal:
        """Run any ``Extractor`` through validation under an explicit host read session."""

        belongs_to = getattr(session.reader, "belongs_to", None)
        if not callable(belongs_to) or not belongs_to(self._store):
            raise ValueError("proposal session belongs to a different knowledge store")
        if session.scope.snapshot.ontology_release != self._ontology.activation_id:
            raise ValueError("proposal session ontology pin differs from this publisher release")
        if isinstance(target, IngestedDocument):
            subject = target.subject(span)
            raw = target.data
        elif isinstance(target, ExtractionSubject):
            if span is not None:
                raise ValueError("span cannot be combined with an explicit ExtractionSubject")
            if original is None:
                raise ValueError(
                    "original bytes are required when proposing from ExtractionSubject"
                )
            subject = target
            raw = original
        else:
            raise TypeError("target must be an IngestedDocument or ExtractionSubject")
        effective_exposure = exposure if exposure is not None else ExposureSet(scope=session.scope)
        if effective_exposure.scope != session.scope:
            raise ValueError("exposure scope differs from the proposal session scope")
        profile = profile_for_extractor(
            extractor,
            self._schema,
            ontology_release=self._ontology.activation_id,
            limits=limits,
        )
        operation = ExtractionOperation(
            subject=subject,
            profile=profile,
            exposure=effective_exposure,
        )
        candidates, gaps = propose_and_validate(
            operation,
            extractor,
            self._schema,
            raw,
            run_id=run_id or self._run_id,
        )
        return ValidatedProposal(candidates=candidates, gaps=gaps, original=raw)

    def stage(self, proposal: ValidatedProposal) -> str:
        """Persist validated proposals to staging without approving or publishing."""

        return self._staging.stage(proposal.candidates, proposal.gaps)

    def review(self, staged_id: str, decision: ReviewDecision) -> dict:
        """Record an explicit review decision; exact duplicate decisions replay idempotently."""

        current = self._staging.get(staged_id)
        for existing in current["reviews"]:
            if existing.decision_id == decision.decision_id:
                if existing == decision:
                    return current
                break
        return self._staging.review(staged_id, decision)

    def publish(
        self,
        target: ValidatedProposal | str,
        *,
        decision: ReviewDecision,
        original: bytes | None = None,
        run_id: str | None = None,
        prepare_reads: bool = True,
    ) -> PublicationTrace:
        """Apply one explicit review decision and publish approved claims via reused writers."""

        if isinstance(target, ValidatedProposal):
            staged_id = self.stage(target)
            raw = target.original
        elif isinstance(target, str):
            staged_id = target
            if original is None:
                raise ValueError("original bytes are required when publishing by staged_id")
            raw = original
        else:
            raise TypeError("target must be a ValidatedProposal or staged_id")
        staged = self.review(staged_id, decision)
        revision_id = staged["candidates"].operation.subject.revision.revision_id
        receipt = publish_approved(
            staging=self._staging,
            staged_id=staged_id,
            resolution=self._resolution,
            mapper=self._claims,
            evidence_mapper=self._evidence,
            schema=self._schema,
            reads={revision_id: raw},
            resolved_writer=self._resolved_writer,
            evidence_writer=self._evidence_writer,
            run_id=run_id or self._run_id,
        )
        if prepare_reads:
            self._store.prepare_reads()
        return PublicationTrace(
            staged_id=staged_id,
            receipt=receipt,
            decision_id=decision.decision_id,
            status=decision.status,
        )

    def prepare_reads(self) -> None:
        """Explicit index-readiness barrier after batched ``publish(..., prepare_reads=False)``."""

        self._store.prepare_reads()


class OntologyGateway:
    """Straightforward ontology import, authoring, publication and export."""

    def __init__(self, store, *, run_id: str) -> None:
        self._store = store
        self._run_id = run_id

    def blank(self, *, at: datetime) -> OntologyRegistry:
        """Start authoring from an empty working set."""

        return OntologyRegistry(updated_at=ensure_utc(at))

    def load(self, directory: str | Path, name: str) -> OntologyDocument:
        """Read a verified canonical pair from `<name>.ttl` + `<name>.policy.json`."""

        return OntologyDocument.read(directory, name)

    def import_document(self, document: bytes, *, manifest: dict) -> OntologyRegistry:
        """Validate an interchange pair and open it as a mutable builder."""

        return import_ontology_document(
            document, base_iri=manifest["base_iri"], manifest=manifest
        ).registry

    def publish(
        self,
        document: OntologyDocument,
        *,
        at: datetime,
        policy: WritePolicy,
        run_id: str | None = None,
    ) -> PublishedRelease:
        """Publish the original pair at the host's approval/publication time."""

        from .storage.mappings.ontology_bundle import OntologyBundleMapper

        mapper = OntologyBundleMapper()
        release = document.release(at=at, created_by=policy.principal_id)
        publish_items(
            self._store,
            mapper.project(release, document=document),
            mapper=mapper,
            policy=policy,
            run_id=run_id or self._run_id,
            capture_id=release.version,
        )
        return PublishedRelease(release=release, activation_id=mapper.release_id(release.version))

    def export(self, document: OntologyDocument, directory: str | Path, name: str):
        """Write a canonical pair for interchange or review."""

        return document.write(directory, name)


class Session:
    """An open scoped session with same-pin ontology policy and retrieval."""

    def __init__(self, session, *, ontology: PublishedRelease) -> None:
        self._session = session
        self._ontology = ontology

    @property
    def scope(self):
        return self._session.scope

    @property
    def reader(self):
        """Borrowed reader for advanced same-pin reads; prefer retrieve()."""

        return self._session.reader

    def retrieve(self, text: str, **bounds) -> dict:
        """Cited retrieval under the session's exact scope and ontology pin."""

        from .storage.mappings.ontology import GraphOntologyContextProvider

        return retrieve(
            text,
            self._session.scope,
            reader=self._session.reader,
            ontology=GraphOntologyContextProvider(expected_release=self._ontology.release),
            expected_release_id=self._ontology.activation_id,
            **bounds,
        )

    def reasoning(
        self, *, frozen_reads: Mapping[str, bytes], limits: PointReasoningLimits | None = None
    ) -> ReasoningSession:
        """Borrow bounded point entailment at this pin, with host-supplied frozen bytes."""
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.point_reasoning import GestaltPointReasoningSession

        return GestaltPointReasoningSession(
            self.reader,
            GraphOntologyContextProvider(expected_release=self._ontology.release),
            frozen_reads=frozen_reads,
            limits=limits,
        )


class KnowledgeStore:
    """An open knowledge store; owns the native lifetime, nothing else."""

    def __init__(self, store, *, run_id: str) -> None:
        self._store = store
        self._run_id = run_id
        self.ontologies = OntologyGateway(store, run_id=run_id)

    def close(self) -> None:
        self._store.close()

    def revise_support(
        self,
        session: Session,
        change: ReviewedSupportChange,
        *,
        policy: WritePolicy,
        frozen_reads: Mapping[str, bytes] | None = None,
        source_instance: str = "resolution:canonical",
    ):
        """Record a trusted reviewed correction or retraction of one published support."""
        from .runtime.supports import revise_published_support
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.mappings.resolved import ResolvedMapper

        reader = self._review_reader(session)
        ontology = GraphOntologyContextProvider(
            expected_release=session._ontology.release
        ).select_pinned(reader=reader)
        mapper = ResolvedMapper(
            source_instance=source_instance,
            domain_predicates=tuple(
                p.property_id
                for p in ontology.release.properties
                if p.datatype is None and p.status.value == "active"
            ),
        )
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        return revise_published_support(
            change,
            reader=reader,
            ontology=ontology,
            mapper=mapper,
            writer=writer,
            run_id=self._run_id,
            frozen_reads=frozen_reads,
        )

    def merge_entities(
        self,
        session: Session,
        decision: ReviewedEqualityMerge,
        *,
        policy: WritePolicy,
        source_instance: str = "resolution:reviewed-identity",
    ):
        """Publish one host-approved identity decision as an audited temporal record."""
        from .runtime.equality import merge_reviewed_equality
        from .storage.mappings.equality import EqualityMapper
        from .storage.mappings.ontology import GraphOntologyContextProvider

        reader = self._review_reader(session)
        ontology = GraphOntologyContextProvider(
            expected_release=session._ontology.release
        ).select_pinned(reader=reader)
        mapper = EqualityMapper(source_instance=source_instance)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        return merge_reviewed_equality(
            decision,
            reader=reader,
            ontology=ontology,
            mapper=mapper,
            writer=writer,
            run_id=self._run_id,
        )

    def unmerge_entities(
        self,
        session: Session,
        decision: ReviewedEqualityUnmerge,
        *,
        policy: WritePolicy,
        source_instance: str = "resolution:reviewed-identity",
    ):
        """Retract one exact approved identity decision; separation is restored on read."""
        from .runtime.equality import unmerge_reviewed_equality
        from .storage.mappings.equality import EqualityMapper
        from .storage.mappings.ontology import GraphOntologyContextProvider

        reader = self._review_reader(session)
        ontology = GraphOntologyContextProvider(
            expected_release=session._ontology.release
        ).select_pinned(reader=reader)
        mapper = EqualityMapper(source_instance=source_instance)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        return unmerge_reviewed_equality(
            decision,
            reader=reader,
            ontology=ontology,
            mapper=mapper,
            writer=writer,
            run_id=self._run_id,
        )

    def record_synthesis(
        self,
        session: Session,
        decision: SynthesisDecision,
        revisions: Mapping[str, bytes],
        *,
        policy: WritePolicy,
        source_instance: str = "synthesis:reviewed",
    ):
        """Publish one host-approved cross-chunk synthesis as an audited temporal record.

        ``revisions`` must carry the frozen bytes of every cited source revision;
        each span is re-verified against its own revision before anything is written.
        """
        from .runtime.synthesis import record_reviewed_synthesis
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.mappings.synthesis import SynthesisMapper

        reader = self._review_reader(session)
        ontology = GraphOntologyContextProvider(
            expected_release=session._ontology.release
        ).select_pinned(reader=reader)
        mapper = SynthesisMapper(source_instance=source_instance)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        return record_reviewed_synthesis(
            decision,
            reader=reader,
            ontology=ontology,
            revisions=dict(revisions),
            mapper=mapper,
            writer=writer,
            run_id=self._run_id,
        )

    def retract_synthesis(
        self,
        session: Session,
        retraction: SynthesisRetraction,
        *,
        policy: WritePolicy,
        source_instance: str = "synthesis:reviewed",
    ):
        """Retract one exact approved synthesis version; nothing observed is rewritten."""
        from .runtime.synthesis import retract_reviewed_synthesis
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.mappings.synthesis import SynthesisMapper

        reader = self._review_reader(session)
        ontology = GraphOntologyContextProvider(
            expected_release=session._ontology.release
        ).select_pinned(reader=reader)
        mapper = SynthesisMapper(source_instance=source_instance)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        return retract_reviewed_synthesis(
            retraction,
            reader=reader,
            ontology=ontology,
            mapper=mapper,
            writer=writer,
            run_id=self._run_id,
        )

    def _review_reader(self, session: Session):
        reader = session.reader
        belongs_to = getattr(reader, "belongs_to", None)
        if not callable(belongs_to) or not belongs_to(self._store):
            raise ValueError("review session belongs to a different knowledge store")
        return reader

    def __enter__(self) -> KnowledgeStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def collections_for(
        *source_instances: str,
        include_ontology: bool = True,
        include_resolved: bool = False,
        resolved_source: str = "resolution:canonical",
    ) -> tuple[str, ...]:
        """Compute deterministic collection IDs for host grants; grants no authority itself."""

        from .storage.mappings.ontology_bundle import OntologyBundleMapper
        from .storage.mappings.resolved import ResolvedMapper

        ids: list[str] = []
        if include_ontology:
            ids.append(OntologyBundleMapper().collection_id)
        for source in source_instances:
            ids.append(DocumentMapper(source).collection_id)
        if include_resolved:
            ids.append(ResolvedMapper(source_instance=resolved_source).collection_id)
        return tuple(dict.fromkeys(ids))

    def publisher(
        self,
        *,
        ontology: PublishedRelease,
        policy: WritePolicy,
        staging_path: str | Path,
        resolution: ResolutionMap | None = None,
        source_instance: str = "resolution:canonical",
        run_id: str | None = None,
        limits: WriteLimits | None = None,
    ) -> KnowledgePublisher:
        """Create one reusable per-run extraction-review-publication composer."""

        return KnowledgePublisher(
            self._store,
            ontology=ontology,
            policy=policy,
            staging_path=staging_path,
            resolution=resolution,
            source_instance=source_instance,
            run_id=run_id or self._run_id,
            limits=limits,
        )

    def publish_records(
        self,
        items: Iterable[MappingItem],
        *,
        mapper,
        policy: WritePolicy,
        capture_id: str,
        run_id: str | None = None,
        limits: WriteLimits | None = None,
        on_gap: Callable[[CoverageGap], None] | None = None,
    ) -> None:
        """Direct structured-record write route; no extraction, model, or dummy profile."""

        publish_items(
            self._store,
            items,
            mapper=mapper,
            policy=policy,
            run_id=run_id or self._run_id,
            capture_id=capture_id,
            limits=limits,
            on_gap=on_gap,
        )

    def ingest_document(
        self,
        key: str,
        title: str,
        body: str | bytes,
        *,
        source_instance: str,
        policy: WritePolicy,
        timing: RevisionTiming,
        parser: DocumentParser | None = None,
        chunker: DocumentChunker | None = None,
        run_id: str | None = None,
        approval: ApprovalStatus = ApprovalStatus.PROPOSED,
        media_type: str = "text/markdown",
        limits: WriteLimits | None = None,
        prepare_reads: bool = True,
    ) -> IngestedDocument:
        """Capture, parse, chunk and stream one document with byte-backed evidence.

        Accepts injected ``DocumentParser`` and ``DocumentChunker`` ports (defaulting
        to ``TextParser`` and ``LangChainChunker``), defaults to ``PROPOSED``
        visibility, streams bounded write batches without materializing all writes
        at once, and returns an ``IngestedDocument`` ready for extraction or replay.
        """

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
        policy.check(visibility)
        document = TextDocument(
            key=SourceKey(source_instance=source_instance, native_key=key),
            title=title,
        )
        if isinstance(body, bytes):
            captured = capture_bytes(
                body,
                document=document,
                timing=timing,
                media_type=media_type,
            )
        else:
            captured = capture_text(
                body,
                document=document,
                timing=timing,
                media_type=media_type,
            )
        parsed = active_parser.parse(captured.revision, captured.data)
        chunks = tuple(active_chunker.chunk(captured.revision, captured.data))
        evidence_mapper = EvidenceMapper()
        evidence_ids = {
            chunk.occurrence_id: (contract_id("evidence", chunk.occurrence_id),) for chunk in chunks
        }
        revision_id = captured.revision.revision_id
        effective_run_id = run_id or self._run_id
        doc_stream = mapper.project(
            captured.revision, parsed, chunks, captured.data, chunk_evidence_ids=evidence_ids
        )

        def evidence_stream():
            for chunk in chunks:
                evidence_id = evidence_ids[chunk.occurrence_id][0]
                record = EvidenceRecord(
                    evidence_id=evidence_id,
                    version_id=contract_id("capture", chunk.occurrence_id, approval.value),
                    visibility=visibility,
                    span=chunk.span,
                    properties=Properties(
                        {
                            "quote": chunk.span.extract(captured.data).decode(
                                captured.revision.encoding
                            )
                        }
                    ),
                )
                yield evidence_mapper.project(record)

        evidence_writer = self._store.writer(
            profile=evidence_mapper.profile, policy=policy, limits=limits
        )
        doc_writer = self._store.writer(profile=mapper.profile, policy=policy, limits=limits)
        batches_written = 0
        for batch in iter_write_batches(
            evidence_stream(),
            context=evidence_mapper.context(run_id=effective_run_id, operation_id=revision_id),
            payload_size=evidence_writer.encoded_payload_bytes,
            limits=limits,
        ):
            evidence_writer.write(batch)
            batches_written += 1
        for batch in iter_write_batches(
            doc_stream,
            context=mapper.context(run_id=effective_run_id, capture_id=revision_id),
            payload_size=doc_writer.encoded_payload_bytes,
            limits=limits,
        ):
            doc_writer.write(batch)
            batches_written += 1
        if prepare_reads:
            self._store.prepare_reads()
        return IngestedDocument(
            document_id=captured.revision.document.document_id,
            revision=captured.revision,
            data=captured.data,
            parsed=parsed,
            chunks=chunks,
            collection_id=mapper.collection_id,
            visibility=visibility,
            chunk_evidence_ids=MappingProxyType(evidence_ids),
            batches_written=batches_written,
        )

    def ingest_text(
        self,
        key: str,
        title: str,
        body: str,
        *,
        source_instance: str,
        policy: WritePolicy,
        run_id: str | None = None,
        timing: RevisionTiming,
        approval: ApprovalStatus = ApprovalStatus.PROPOSED,
        media_type: str = "text/markdown",
        parser: DocumentParser | None = None,
        chunker: DocumentChunker | None = None,
        limits: WriteLimits | None = None,
        prepare_reads: bool = True,
    ) -> str:
        """Capture, parse, chunk and publish one text document with evidence.

        Ingested content defaults to PROPOSED: the host opts into APPROVED
        explicitly. Returns the logical document ID; use ``ingest_document`` to
        retain the parsed sections, chunks and captured bytes for extraction.
        """

        return self.ingest_document(
            key,
            title,
            body,
            source_instance=source_instance,
            policy=policy,
            run_id=run_id,
            timing=timing,
            approval=approval,
            media_type=media_type,
            parser=parser,
            chunker=chunker,
            limits=limits,
            prepare_reads=prepare_reads,
        ).document_id

    @contextmanager
    def session(
        self,
        *,
        ontology: PublishedRelease,
        access: TrustedAccess,
        known_at: ReadPoint,
        ontology_profile=None,
        rule_pack_id: str | None = None,
        event_end: datetime | None = None,
    ) -> Iterator[Session]:
        """Capture the current native pin; retrieval verifies the full release there."""

        with self._scoped_read(
            activation_id=ontology.activation_id,
            access=access,
            known_at=known_at,
            ontology_profile=ontology_profile,
            rule_pack_id=rule_pack_id,
            event_end=event_end,
        ) as inner:
            yield Session(inner, ontology=ontology)

    def select_release(
        self,
        *,
        access: TrustedAccess,
        known_at: ReadPoint,
        activation_id: str | None = None,
        ontology_profile=None,
    ) -> PublishedRelease:
        """Resolve an approved release from an existing store under a fresh pin."""

        from .storage.mappings.ontology import GraphOntologyContextProvider

        with self._scoped_read(
            activation_id=activation_id,
            access=access,
            known_at=known_at,
            ontology_profile=ontology_profile,
        ) as inner:
            provider = GraphOntologyContextProvider()
            select = provider.select if activation_id is None else provider.select_pinned
            selected = select(reader=inner.reader)
            return PublishedRelease(release=selected.release, activation_id=selected.activation_id)

    @contextmanager
    def _scoped_read(
        self,
        *,
        activation_id,
        access,
        known_at,
        ontology_profile,
        rule_pack_id=None,
        event_end=None,
    ):
        from .storage.mappings.ontology_bundle import OntologyBundleMapper
        from .storage.readers import GestaltReadSessionFactory

        profile = ontology_profile or OntologyBundleMapper().profile
        factory = GestaltReadSessionFactory(self._store)
        pin = factory.pin(
            point=known_at,
            graph_profile_fingerprint=profile.fingerprint,
            ontology_release=activation_id,
            rule_pack_id=rule_pack_id,
            event_end=event_end,
        )
        grant = ScopeGrant(
            principal_id=access.principal_id,
            authorization_fingerprint=access.authorization_fingerprint,
            snapshot=pin,
            collection_ids=tuple(access.collection_ids),
            source_instances=tuple(access.source_instances),
            approvals=tuple(access.approvals),
            limits=access.limits,
        )
        with scoped_session(
            self._store,
            grant=grant,
            request=ScopeRequest(
                point=known_at, limits=grant.limits, approvals=tuple(access.approvals)
            ),
        ) as inner:
            yield inner

    def publish_rule_pack(
        self, pack: RulePack, *, policy: WritePolicy, source_instance: str = "reasoning:rule-packs"
    ) -> str:
        """Explicit trusted publication of an immutable, approved rule artifact."""
        from .core.graph import GraphWriteBatch
        from .storage.mappings.rule_pack import RulePackMapper

        mapper = RulePackMapper(source_instance=source_instance)
        record = mapper.project(pack)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        writer.write(
            GraphWriteBatch(
                context=mapper.context(run_id=self._run_id, record_id=record.entity_id),
                entities=(record,),
            )
        )
        return record.entity_id

    def publish_world_accessibility(
        self,
        link: WorldAccessibility,
        *,
        timing: RevisionTiming,
        policy: WritePolicy,
        source_instance: str = "reasoning:world-access",
    ) -> str:
        """Explicitly approve an accessibility link; holder fields never create one."""
        from .core.graph import GraphWriteBatch
        from .storage.mappings.accessibility import WorldAccessMapper

        mapper = WorldAccessMapper(source_instance)
        record = mapper.project(link, timing)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        writer.write(
            GraphWriteBatch(
                context=mapper.context(run_id=self._run_id, record_id=record.entity_id),
                entities=(record,),
            )
        )
        return record.entity_id


class Synirmos:
    """One obvious entry point for opening a Synirmos knowledge store."""

    @classmethod
    @contextmanager
    def open(cls, path: str | Path, *, run_id: str = "synirmos") -> Iterator[KnowledgeStore]:
        """Open (creating if needed) a knowledge store with profile indexes."""

        from .storage.ontology import ontology_bundle_profile

        with open_graph_store(
            path, profile=ontology_bundle_profile(), run_id=run_id, reopen=True
        ) as store:
            yield KnowledgeStore(store, run_id=run_id)


def demo() -> dict:
    """Offline canonical flow: author, publish, ingest, retrieve with citations."""

    from datetime import UTC

    moment = datetime(2026, 11, 30, tzinfo=UTC)
    at = ReadPoint(valid_time=moment, info_horizon=moment)
    with TemporaryDirectory(prefix="synirmos-facade-demo-") as directory:
        with Synirmos.open(directory, run_id="demo") as kg:
            from .storage.mappings.document import DocumentMapper
            from .storage.mappings.ontology_bundle import OntologyBundleMapper

            onto_collection = OntologyBundleMapper().collection_id
            doc_collection = DocumentMapper("documents:demo").collection_id
            registry = kg.ontologies.blank(at=moment)
            registry, _ = registry.register_class(
                OntologyClass(class_id="onto:artifact", name="Artifact"), at=moment
            )
            document = OntologyDocument.from_registry(registry, version="v1")
            policy = WritePolicy(
                principal_id="demo",
                authorization_fingerprint=json_fingerprint("demo"),
                source_instances=("ontology:releases", "documents:demo"),
                collection_ids=(onto_collection, doc_collection),
                approvals=(ApprovalStatus.APPROVED,),
            )
            published = kg.ontologies.publish(document, at=moment, policy=policy, run_id="demo")
            kg.ingest_text(
                "guide",
                "Guide",
                "Ada holds the artifact.",
                source_instance="documents:demo",
                policy=policy,
                run_id="demo",
                timing=RevisionTiming(
                    valid=ValidInterval(start=moment), observed_at=moment, info_horizon=moment
                ),
                approval=ApprovalStatus.APPROVED,
            )
            access = TrustedAccess(
                principal_id="demo",
                authorization_fingerprint=json_fingerprint("demo"),
                source_instances=("ontology:releases", "documents:demo"),
                collection_ids=(onto_collection, doc_collection),
            )
            with kg.session(ontology=published, access=access, known_at=at) as session:
                result = session.retrieve("Ada holds")
    assert result["status"] == "complete" and not result["uncited_record_ids"]
    return {
        "release_fingerprint": published.release.fingerprint,
        "chunk_ids": result["chunk_ids"],
        "citations": len(result["citations"]),
    }


if __name__ == "__main__":
    import json as _json

    print(_json.dumps(demo(), indent=2, sort_keys=True))
