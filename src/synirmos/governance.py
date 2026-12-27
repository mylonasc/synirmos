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
    from .runtime.extraction_jobs import (
        EXTRACT,
        LINK,
        STAGE,
        PassageArtifact,
        PassageArtifacts,
        PassageJobHandlers,
        PreparedExtraction,
        PreparedLinking,
        extraction_input_ref,
        linking_input_ref,
    )
    from .runtime.job_worker import (
        JobDispatcher,
        RecoveryHandler,
        TaskContext,
        TaskHandler,
    )
    from .runtime.jobs import (
        Dependency,
        DependencyView,
        DispatcherBusy,
        InterruptedTask,
        JobControl,
        JobEvent,
        JobQueueError,
        JobSnapshot,
        JobSpec,
        RecoveryDecision,
        SqliteJobQueue,
        TaskClaim,
        TaskProgress,
        TaskResult,
        TaskSpec,
        TaskState,
        TaskStatus,
        TaskView,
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
    # Durable application job queue and managed worker pool
    "Dependency": ".runtime.jobs",
    "DependencyView": ".runtime.jobs",
    "DispatcherBusy": ".runtime.jobs",
    "InterruptedTask": ".runtime.jobs",
    "JobControl": ".runtime.jobs",
    "JobEvent": ".runtime.jobs",
    "JobQueueError": ".runtime.jobs",
    "JobSnapshot": ".runtime.jobs",
    "JobSpec": ".runtime.jobs",
    "RecoveryDecision": ".runtime.jobs",
    "SqliteJobQueue": ".runtime.jobs",
    "TaskClaim": ".runtime.jobs",
    "TaskProgress": ".runtime.jobs",
    "TaskResult": ".runtime.jobs",
    "TaskSpec": ".runtime.jobs",
    "TaskState": ".runtime.jobs",
    "TaskStatus": ".runtime.jobs",
    "TaskView": ".runtime.jobs",
    "JobDispatcher": ".runtime.job_worker",
    "RecoveryHandler": ".runtime.job_worker",
    "TaskContext": ".runtime.job_worker",
    "TaskHandler": ".runtime.job_worker",
    # Queued passage extraction, linking, and staging artifacts
    "EXTRACT": ".runtime.extraction_jobs",
    "LINK": ".runtime.extraction_jobs",
    "STAGE": ".runtime.extraction_jobs",
    "PassageArtifact": ".runtime.extraction_jobs",
    "PassageArtifacts": ".runtime.extraction_jobs",
    "PassageJobHandlers": ".runtime.extraction_jobs",
    "PreparedExtraction": ".runtime.extraction_jobs",
    "PreparedLinking": ".runtime.extraction_jobs",
    "extraction_input_ref": ".runtime.extraction_jobs",
    "linking_input_ref": ".runtime.extraction_jobs",
}

__all__ = [
    "Dependency",
    "DependencyView",
    "DispatcherBusy",
    "EXTRACT",
    "EqualityPolicy",
    "IngestedDocument",
    "InterruptedTask",
    "JobControl",
    "JobDispatcher",
    "JobEvent",
    "JobQueueError",
    "JobSnapshot",
    "JobSpec",
    "KnowledgePublisher",
    "KnowledgeStore",
    "LINK",
    "OntologyGateway",
    "PassageArtifact",
    "PassageArtifacts",
    "PassageJobHandlers",
    "PointReasoningLimits",
    "PreparedExtraction",
    "PreparedLinking",
    "PublicationError",
    "PublicationReceipt",
    "PublicationTrace",
    "PublishedRelease",
    "RecoveryDecision",
    "RecoveryHandler",
    "ReviewDecision",
    "ReviewedEqualityMerge",
    "ReviewedEqualityUnmerge",
    "ReviewedSupportChange",
    "RulePack",
    "STAGE",
    "Session",
    "SqliteJobQueue",
    "StagingError",
    "StagingStore",
    "Synirmos",
    "SynthesisDecision",
    "SynthesisRetraction",
    "TaskClaim",
    "TaskContext",
    "TaskHandler",
    "TaskProgress",
    "TaskResult",
    "TaskSpec",
    "TaskState",
    "TaskStatus",
    "TaskView",
    "TrustedAccess",
    "ValidatedProposal",
    "WorldAccessibility",
    "WritePolicy",
    "extraction_input_ref",
    "linking_input_ref",
    "publish_approved",
]


def __getattr__(name: str):
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module_name, __package__), name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
