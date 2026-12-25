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
    from .facade import (
        IngestedDocument,
        KnowledgePublisher,
        KnowledgeStore,
        OntologyGateway,
        PublicationTrace,
        PublishedRelease,
        Session,
        Synirmos,
        TrustedAccess,
        ValidatedProposal,
    )
    from .ontology import Ontology
    from .pipeline import Pipeline
    from .retrieval.context import RetrievalContext
    from .workspace import KnowledgeBase

_FACADE_EXPORTS = frozenset(
    {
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
    }
)

__all__ = [
    "Budgets",
    "ContentSettings",
    "CoverageGap",
    "CoverageStatus",
    "EventKind",
    "GitHubSettings",
    "GitSettings",
    "GraphSettings",
    "IngestEvent",
    "IngestedDocument",
    "KnowledgeBase",
    "KnowledgePublisher",
    "KnowledgeStore",
    "LOG_LEVEL_ENV",
    "LabelingSettings",
    "LinkingSettings",
    "Ontology",
    "OntologyGateway",
    "OrchestrationSettings",
    "Pipeline",
    "PublicationTrace",
    "PublishedRelease",
    "RepositorySpec",
    "RetrievalContext",
    "RuntimeConfig",
    "Session",
    "Synirmos",
    "TimeWindow",
    "TrustedAccess",
    "ValidatedProposal",
    "configure_logging",
    "get_log_level",
    "get_logger",
    "load_config",
    "log_stage",
    "set_log_level",
]


def __getattr__(name: str):
    if name == "Ontology":
        return import_module(".ontology", __name__).Ontology
    if name == "KnowledgeBase":
        return import_module(".workspace", __name__).KnowledgeBase
    if name == "Pipeline":
        return import_module(".pipeline", __name__).Pipeline
    if name == "RetrievalContext":
        return import_module(".retrieval.context", __name__).RetrievalContext
    if name in _FACADE_EXPORTS:
        return getattr(import_module(".facade", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
