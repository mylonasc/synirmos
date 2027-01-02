"""Modular local workspace package: KnowledgeBase coordinator and report models."""

from .corpus import (
    CorpusLinkCandidate,
    CorpusLinkingError,
    CorpusLinkReport,
    CorpusLinkSuggestion,
    CorpusManifest,
    CorpusObservationEntry,
    IngestStrategy,
)
from .kb import KnowledgeBase
from .models import (
    IngestManyReport,
    IngestReport,
    LocalDocument,
    Observation,
    StructureReport,
    WithdrawalReport,
)
from .progress import (
    ProgressCallback,
    ProgressOperation,
    ProgressPhase,
    ProgressUpdate,
)

__all__ = [
    "CorpusLinkCandidate",
    "CorpusLinkReport",
    "CorpusLinkSuggestion",
    "CorpusLinkingError",
    "CorpusManifest",
    "CorpusObservationEntry",
    "IngestManyReport",
    "IngestReport",
    "IngestStrategy",
    "KnowledgeBase",
    "LocalDocument",
    "Observation",
    "ProgressCallback",
    "ProgressOperation",
    "ProgressPhase",
    "ProgressUpdate",
    "StructureReport",
    "WithdrawalReport",
]
