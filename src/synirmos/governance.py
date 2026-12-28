"""Explicit application governance, review, and durable job-dispatch entry points.

Ordinary local construction and retrieval use :class:`synirmos.KnowledgeBase`,
:class:`synirmos.Ontology`, and :class:`synirmos.Pipeline` with zero job queues,
staging journals, write policies, or ontology release exports.

Import from :mod:`synirmos.governance` when an application or host needs:

- Explicit trust boundaries, policies, and approved publication
  (:class:`Synirmos`, :class:`KnowledgeStore`, :class:`KnowledgePublisher`,
  :class:`OntologyGateway`, :class:`Session`, :class:`TrustedAccess`,
  :class:`WritePolicy`, :class:`StagingStore`, :class:`ReviewDecision`).
- Reviewed support corrections, reversible merges, cross-passage synthesis,
  and specialist rule-pack / possible-world reasoning contracts.
- Durable SQLite job plans, worker dispatch, pause/recovery, and queued
  passage extraction/linking/staging (:class:`SqliteJobQueue`,
  :class:`JobDispatcher`, :class:`PassageArtifacts`, :class:`PassageJobHandlers`).

All exports are loaded lazily by subsystem so importing job-queue APIs never
pulls in GestaltDB or LanceDB, and importing ordinary :mod:`synirmos` never
loads governance or queue modules.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core.extraction import ReviewDecision
    from .core.reasoning import (
        EqualityPolicy,
        PointReasoningLimits,
        RulePack,
        WorldAccessibility,
    )
    from .core.supports import (
        ReviewedEqualityMerge,
        ReviewedEqualityUnmerge,
        ReviewedSupportChange,
    )
    from .core.synthesis import SynthesisDecision, SynthesisRetraction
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
    from .runtime.publication import PublicationError, PublicationReceipt, publish_approved
    from .staging.store import StagingError, StagingStore
    from .storage.write_policy import WritePolicy

_EXPORTS: dict[str, str] = {
    # Governed store, sessions, ontology administration, and reviewed publication
    "IngestedDocument": ".facade",
    "KnowledgePublisher": ".facade",
    "KnowledgeStore": ".facade",
    "OntologyGateway": ".facade",
    "PublicationTrace": ".facade",
    "PublishedRelease": ".facade",
    "Session": ".facade",
    "Synirmos": ".facade",
    "TrustedAccess": ".facade",
    "ValidatedProposal": ".facade",
    "WritePolicy": ".storage.write_policy",
    "StagingError": ".staging.store",
    "StagingStore": ".staging.store",
    "ReviewDecision": ".core.extraction",
    "PublicationError": ".runtime.publication",
    "PublicationReceipt": ".runtime.publication",
    "publish_approved": ".runtime.publication",
    # Support corrections, reversible merges, synthesis, and specialist reasoning
    "ReviewedSupportChange": ".core.supports",
    "ReviewedEqualityMerge": ".core.supports",
    "ReviewedEqualityUnmerge": ".core.supports",
    "SynthesisDecision": ".core.synthesis",
    "SynthesisRetraction": ".core.synthesis",
    "EqualityPolicy": ".core.reasoning",
    "PointReasoningLimits": ".core.reasoning",
    "RulePack": ".core.reasoning",
    "WorldAccessibility": ".core.reasoning",
}

__all__ = [
    "EqualityPolicy",
    "IngestedDocument",
    "KnowledgePublisher",
    "KnowledgeStore",
    "OntologyGateway",
    "PointReasoningLimits",
    "PublicationError",
    "PublicationReceipt",
    "PublicationTrace",
    "PublishedRelease",
    "ReviewDecision",
    "ReviewedEqualityMerge",
    "ReviewedEqualityUnmerge",
    "ReviewedSupportChange",
    "RulePack",
    "Session",
    "StagingError",
    "StagingStore",
    "Synirmos",
    "SynthesisDecision",
    "SynthesisRetraction",
    "TrustedAccess",
    "ValidatedProposal",
    "WorldAccessibility",
    "WritePolicy",
    "publish_approved",
]


def __getattr__(name: str):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module_name, __package__), name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
