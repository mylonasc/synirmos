"""Immutable report and observation value types returned by KnowledgeBase."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from ..core.contracts import ArtifactSpec
from ..core.graph import ApprovalStatus
from ..extraction.prior_context import LinkSuggestion
from ..ontology import Ontology
from ..storage.local_supports import SupportStats, WithdrawalStats

if TYPE_CHECKING:
    from .corpus import CorpusLinkReport, CorpusManifest, IngestStrategy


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
    strategy: IngestStrategy = "incremental"
    corpus_manifest: CorpusManifest | None = None
    corpus_links: CorpusLinkReport | None = None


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
