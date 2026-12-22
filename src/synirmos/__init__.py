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
    "KnowledgePublisher",
    "KnowledgeStore",
    "LabelingSettings",
    "LinkingSettings",
    "OntologyGateway",
    "OrchestrationSettings",
    "PublicationTrace",
    "PublishedRelease",
    "RepositorySpec",
    "RuntimeConfig",
    "Session",
    "Synirmos",
    "TimeWindow",
    "TrustedAccess",
    "ValidatedProposal",
    "load_config",
]


def __getattr__(name: str):
    if name in _FACADE_EXPORTS:
        return getattr(import_module(".facade", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | _FACADE_EXPORTS)
