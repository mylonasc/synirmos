"""Lightweight, policy-free staging workflows for KG proposals and ontology releases."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ..core.context import ExposureSet
from ..core.documents import ChunkOccurrence, SourceSpan
from ..core.extraction import (
    ExtractionCandidates,
    ExtractionLimits,
    ExtractionOperation,
    ExtractionSubject,
    ReviewDecision,
)
from ..core.graph import ApprovalStatus, ReadView, WriteLimits
from ..core.models import CoverageGap
from ..core.parsing import TextSection
from ..core.ports.extraction import Extractor
from ..extraction.profiles import profile_for_extractor, propose_and_validate
from ..extraction.schema import ExtractionSchema
from ..processing.ontology.compiler import compile_schema
from ..processing.ontology.models import OntologyRelease
from ..resolution import ResolutionMap
from ..storage.document_ingest import IngestedDocument
from ..storage.mappings.evidence import EvidenceMapper
from ..storage.mappings.resolved import ResolvedMapper
from .store import StagingStore


@dataclass(frozen=True)
class PublishedRelease:
    """One immutable ontology release activated in a workspace."""

    release: OntologyRelease
    activation_id: str
    schema: ExtractionSchema
    compilation: object


@dataclass(frozen=True)
class ValidatedProposal:
    """Validated unapproved extraction proposals plus frozen source bytes; nothing committed."""

    candidates: ExtractionCandidates
    gaps: tuple[CoverageGap, ...]
    data: bytes
    document_id: str
    subject: ExtractionSubject


class KnowledgeStaging:
    """Opt-in staging workflow: propose, inspect/review, and apply atomically to a KnowledgeBase.

    Staged proposals live in ``StagingStore`` outside the committed graph until
    :meth:`apply` commits an approved review, so unpublished proposals never
    appear in graph queries, traversal, reasoning, or hybrid search indexes.
    """

    def __init__(
        self,
        store,
        *,
        staging_path: str | Path,
        schema: ExtractionSchema,
        ontology_release_id: str | None = None,
        run_id: str,
        source_instance: str = "resolution:canonical",
        resolution: ResolutionMap | None = None,
        limits: WriteLimits | None = None,
        approval: ApprovalStatus = ApprovalStatus.APPROVED,
    ) -> None:
        self._store = store
        self._staging = StagingStore(staging_path)
        self._schema = schema
        self._ontology_release_id = ontology_release_id
        self._run_id = run_id
        self._resolution = ResolutionMap() if resolution is None else resolution
        self._limits = limits
        self._evidence_mapper = EvidenceMapper()
        self._resolved_mapper = ResolvedMapper(
            source_instance=source_instance,
            approval=approval,
            domain_predicates=tuple(sorted(schema.allowed_predicates)),
        )
        self._reads: dict[str, bytes] = {}

    @property
    def schema(self) -> ExtractionSchema:
        return self._schema

    @property
    def staging(self) -> StagingStore:
        return self._staging

    @property
    def resolution(self) -> ResolutionMap:
        return self._resolution

    @property
    def source_instance(self) -> str:
        return self._resolved_mapper.source_instance

    @property
    def claims_collection_id(self) -> str:
        return self._resolved_mapper.collection_id

    def propose(
        self,
        document: IngestedDocument,
        extractor: Extractor,
        *,
        scope: ReadView | None = None,
        exposure: ExposureSet | None = None,
        target: ChunkOccurrence | TextSection | SourceSpan | None = None,
        chunk_occurrence_id: str | None = None,
        limits: ExtractionLimits | None = None,
        run_id: str | None = None,
    ) -> ValidatedProposal:
        """Validate one extractor call against the schema and frozen bytes; nothing committed."""
        if not isinstance(document, IngestedDocument):
            raise TypeError("document must be an IngestedDocument")
        if exposure is None:
            if scope is None:
                raise ValueError("propose requires either scope or exposure")
            exposure = ExposureSet(scope=scope)
        subject = document.subject(target, chunk_occurrence_id=chunk_occurrence_id)
        profile = profile_for_extractor(
            extractor,
            self._schema,
            ontology_release=self._ontology_release_id,
            limits=limits,
        )
        operation = ExtractionOperation(subject=subject, profile=profile, exposure=exposure)
        candidates, gaps = propose_and_validate(
            operation,
            extractor,
            self._schema,
            document.data,
            run_id=run_id or self._run_id,
        )
        self._reads[document.revision.revision_id] = document.data
        return ValidatedProposal(
            candidates=candidates,
            gaps=gaps,
            data=document.data,
            document_id=document.document_id,
            subject=subject,
        )

    def stage(self, proposal: ValidatedProposal) -> str:
        """Record a validated proposal in the external staging ledger without writing to the graph."""
        if not isinstance(proposal, ValidatedProposal):
            raise TypeError("proposal must be a ValidatedProposal")
        self._reads[proposal.subject.revision.revision_id] = proposal.data
        return self._staging.stage(proposal.candidates, proposal.gaps)

    def review(self, staged_id: str, decision: ReviewDecision) -> dict:
        """Record a durable review transition in the staging ledger."""
        return self._staging.review(staged_id, decision)

    def apply(
        self,
        staged_id_or_proposal: str | ValidatedProposal,
        *,
        decision: ReviewDecision | None = None,
        reads: Mapping[str, bytes] | None = None,
        run_id: str | None = None,
        prepare_reads: bool = True,
    ):
        """Commit an approved staged proposal atomically into the graph."""
        from ..runtime.publication import publish_approved

        if isinstance(staged_id_or_proposal, ValidatedProposal):
            staged_id = self.stage(staged_id_or_proposal)
            source_reads = {
                **self._reads,
                staged_id_or_proposal.subject.revision.revision_id: staged_id_or_proposal.data,
            }
        else:
            staged_id = staged_id_or_proposal
            source_reads = dict(self._reads)
        if reads:
            source_reads.update(reads)
        if decision is not None:
            self._staging.review(staged_id, decision)
        evidence_writer = self._store.writer(
            profile=self._evidence_mapper.profile, limits=self._limits
        )
        resolved_writer = self._store.writer(
            profile=self._resolved_mapper.profile, limits=self._limits
        )
        receipt = publish_approved(
            staging=self._staging,
            staged_id=staged_id,
            resolution=self._resolution,
            mapper=self._resolved_mapper,
            evidence_mapper=self._evidence_mapper,
            resolved_writer=resolved_writer,
            evidence_writer=evidence_writer,
            schema=self._schema,
            reads=source_reads,
            run_id=run_id or self._run_id,
        )
        if prepare_reads:
            self._store.prepare_reads()
        return receipt

    def list(self, *, limit: int = 100, offset: int = 0) -> tuple[tuple[dict, ...], int | None]:
        return self._staging.list(limit=limit, offset=offset)

    def get(self, staged_id: str) -> dict:
        return self._staging.get(staged_id)


def make_published_release(release: OntologyRelease, activation_id: str) -> PublishedRelease:
    from ..processing.ontology.native import NativeOntologyCompiler

    schema = compile_schema(release)
    compilation = NativeOntologyCompiler().compile(release).binding
    return PublishedRelease(
        release=release,
        activation_id=activation_id,
        schema=schema,
        compilation=compilation,
    )


__all__: Iterable[str] = (
    "KnowledgeStaging",
    "PublishedRelease",
    "ValidatedProposal",
    "make_published_release",
)
