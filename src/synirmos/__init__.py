"""Ontology-enabled knowledge graph construction, hybrid indexing, and retrieval.

Specialized source adapters preserve evidence for graph construction. Agents and
other applications can retrieve scoped, cited context. Importing the package
does not require model credentials or an open database.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

from .core.config import RuntimeConfig, load_config
from .core.events import EventKind, IngestEvent
from .core.logging import (
    LOG_LEVEL_ENV,
    configure_logging,
    get_log_level,
    get_logger,
    log_stage,
    set_log_level,
)
from .core.models import (
    Budgets,
    ContentSettings,
    CoverageGap,
    CoverageStatus,
    GitHubSettings,
    GitSettings,
    GraphSettings,
    LabelingSettings,
    LinkingSettings,
    OrchestrationSettings,
    RepositorySpec,
    TimeWindow,
)

if TYPE_CHECKING:
    from .extraction.ontology_selection import (
        FullOntologySelector,
        HybridOntologySelector,
        OntologySelector,
        TwoPassSlicedExtractor,
    )
    from .ontology import Ontology
    from .pipeline import IngestCancelledError, Pipeline
    from .processing.agentic.loop_extractor import (
        AgenticLoopExtractor,
        AgenticLoopLimits,
        AgenticLoopReport,
    )
    from .processing.ontology.hybrid_index import (
        OntologyHybridIndex,
        OntologyIndexBuildReport,
        OntologySearchHit,
        OntologyTermCard,
    )
    from .resumable import IngestHandle, IngestProgress, ResumableIngestReport
    from .retrieval.context import RetrievalContext
    from .retrieval.subgraph import StaleSubgraphCursorError, SubgraphPage
    from .retrieval.unified_search import (
        GraphEntityCard,
        KnowledgeSearchService,
        TBoxExposureReceipt,
        UnifiedContextResult,
    )
    from .workspace import (
        CorpusLinkCandidate,
        CorpusLinkingError,
        CorpusLinkReport,
        CorpusLinkSuggestion,
        CorpusManifest,
        CorpusObservationEntry,
        IngestStrategy,
        KnowledgeBase,
        ProgressCallback,
        ProgressOperation,
        ProgressPhase,
        ProgressUpdate,
    )

__all__ = [
    "AgenticLoopExtractor",
    "AgenticLoopLimits",
    "AgenticLoopReport",
    "Budgets",
    "ContentSettings",
    "CorpusLinkCandidate",
    "CorpusLinkReport",
    "CorpusLinkSuggestion",
    "CorpusLinkingError",
    "CorpusManifest",
    "CorpusObservationEntry",
    "CoverageGap",
    "CoverageStatus",
    "EventKind",
    "FullOntologySelector",
    "GitHubSettings",
    "GitSettings",
    "GraphEntityCard",
    "GraphSettings",
    "HybridOntologySelector",
    "IngestCancelledError",
    "IngestEvent",
    "IngestHandle",
    "IngestProgress",
    "IngestStrategy",
    "KnowledgeBase",
    "KnowledgeSearchService",
    "LOG_LEVEL_ENV",
    "LabelingSettings",
    "LinkingSettings",
    "Ontology",
    "OntologyHybridIndex",
    "OntologyIndexBuildReport",
    "OntologySearchHit",
    "OntologySelector",
    "OntologyTermCard",
    "OrchestrationSettings",
    "Pipeline",
    "ProgressCallback",
    "ProgressOperation",
    "ProgressPhase",
    "ProgressUpdate",
    "RepositorySpec",
    "ResumableIngestReport",
    "RetrievalContext",
    "RuntimeConfig",
    "StaleSubgraphCursorError",
    "SubgraphPage",
    "TBoxExposureReceipt",
    "TimeWindow",
    "TwoPassSlicedExtractor",
    "UnifiedContextResult",
    "configure_logging",
    "get_log_level",
    "get_logger",
    "load_config",
    "log_stage",
    "set_log_level",
]


def __getattr__(name: str):
    if name in {"AgenticLoopExtractor", "AgenticLoopLimits", "AgenticLoopReport"}:
        return getattr(import_module(".processing.agentic.loop_extractor", __name__), name)
    if name in {
        "FullOntologySelector",
        "HybridOntologySelector",
        "OntologySelector",
        "TwoPassSlicedExtractor",
    }:
        return getattr(import_module(".extraction.ontology_selection", __name__), name)
    if name == "Ontology":
        return import_module(".ontology", __name__).Ontology
    if name in {
        "OntologyHybridIndex",
        "OntologyIndexBuildReport",
        "OntologySearchHit",
        "OntologyTermCard",
    }:
        return getattr(import_module(".processing.ontology.hybrid_index", __name__), name)
    if name == "KnowledgeBase":
        return import_module(".workspace", __name__).KnowledgeBase
    if name in {"ProgressCallback", "ProgressOperation", "ProgressPhase", "ProgressUpdate"}:
        return getattr(import_module(".workspace.progress", __name__), name)
    if name in {
        "CorpusLinkCandidate",
        "CorpusLinkReport",
        "CorpusLinkSuggestion",
        "CorpusLinkingError",
        "CorpusManifest",
        "CorpusObservationEntry",
        "IngestStrategy",
    }:
        return getattr(import_module(".workspace.corpus", __name__), name)
    if name == "Pipeline":
        return import_module(".pipeline", __name__).Pipeline
    if name == "IngestCancelledError":
        return import_module(".pipeline", __name__).IngestCancelledError
    if name in {"IngestHandle", "IngestProgress", "ResumableIngestReport"}:
        return getattr(import_module(".resumable", __name__), name)
    if name == "RetrievalContext":
        return import_module(".retrieval.context", __name__).RetrievalContext
    if name in {"StaleSubgraphCursorError", "SubgraphPage"}:
        return getattr(import_module(".retrieval.subgraph", __name__), name)
    if name in {
        "GraphEntityCard",
        "KnowledgeSearchService",
        "TBoxExposureReceipt",
        "UnifiedContextResult",
    }:
        return getattr(import_module(".retrieval.unified_search", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
