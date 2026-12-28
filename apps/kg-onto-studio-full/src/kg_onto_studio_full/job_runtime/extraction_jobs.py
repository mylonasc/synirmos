"""Queued extraction, linking and staging over existing neutral contracts.

Hosts reopen exact authorized inputs through narrow callbacks. Preparation
must release any graph write lock before returning an extractor or linker;
only ``open_staging`` may use the host's guarded writer. No handler approves
proposals or publishes graph facts.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from synirmos.core.context import EvidenceRecord
from synirmos.core.contracts import (
    SHA256,
    ContractModel,
    canonical_json,
    content_digest,
    contract_id,
)
from synirmos.core.extraction import ExtractionCandidates, ExtractionOperation
from synirmos.core.graph import ApprovalStatus, GraphScope
from synirmos.core.linking import LinkingContext, LinkingReport
from synirmos.core.models import CoverageGap
from synirmos.core.ports.extraction import ExtractionActivity, Extractor, observe_extraction
from synirmos.core.ports.linking import EntityLinker
from synirmos.extraction.profiles import profile_for_extractor, propose_and_validate
from synirmos.extraction.schema import ExtractionSchema
from synirmos.resolution.linking import apply_link_proposals
from synirmos.staging.store import StagingStore

from .job_worker import RecoveryHandler, TaskContext, TaskHandler
from .jobs import InterruptedTask, RecoveryDecision, TaskClaim, TaskProgress, TaskResult

EXTRACT = "passage-extraction"
LINK = "candidate-linking"
STAGE = "proposal-staging"
_ARTIFACT_DB_ID = 0x53595041  # SYPA
_ARTIFACT_LIMIT = 4 * 1024 * 1024


class PassageArtifact(ContractModel):
    """The validated handoff, not a staging record or graph fact."""

    phase: Literal["extracted", "linked"]
    candidates: ExtractionCandidates
    gaps: tuple[CoverageGap, ...] = ()
    linking: LinkingReport | None = None


class PassageArtifacts:
    """Bounded per-row, write-once artifacts in a dedicated trusted local file."""

    def __init__(self, path: Path) -> None:
        self._path = path
        with self._session(write=True) as db:
            identity = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if (identity, version) == (_ARTIFACT_DB_ID, 1):
                return
            if identity or version or db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                raise ValueError("not a supported passage artifact database")
            db.execute("CREATE TABLE artifacts (ref TEXT PRIMARY KEY, payload BLOB, digest TEXT)")
            db.execute(f"PRAGMA application_id = {_ARTIFACT_DB_ID}")
            db.execute("PRAGMA user_version = 1")

    @contextmanager
    def _session(self, *, write: bool) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                yield db

    def put(self, ref: str, artifact: PassageArtifact) -> None:
        payload = canonical_json(artifact.model_dump(mode="json")).encode()
        if len(payload) > _ARTIFACT_LIMIT:
            raise ValueError("passage artifact exceeds byte limit")
        digest = content_digest(payload)
        with self._session(write=True) as db:
            db.execute("INSERT OR IGNORE INTO artifacts VALUES (?, ?, ?)", (ref, payload, digest))
            row = db.execute(
                "SELECT digest FROM artifacts WHERE ref = ? AND payload = ?", (ref, payload)
            ).fetchone()
            if row is None or row[0] != digest:
                raise ValueError("passage artifact identity reused with different data")

    def find(self, ref: str) -> PassageArtifact | None:
        with self._session(write=False) as db:
            row = db.execute(
                """SELECT digest, CASE WHEN length(payload) <= ? THEN payload END
                FROM artifacts WHERE ref = ?""",
                (_ARTIFACT_LIMIT, ref),
            ).fetchone()
        if row is None:
            return None
        digest, payload = row
        if payload is None or content_digest(payload) != digest:
            raise ValueError("invalid passage artifact integrity or size")
        return PassageArtifact.model_validate_json(payload)


def extraction_input_ref(operation: ExtractionOperation, execution_fingerprint: SHA256) -> str:
    """Host fingerprint must bind its exact provider/model settings and consent."""
    return contract_id("queued-extraction", operation.operation_id, execution_fingerprint)


def linking_input_ref(scope: GraphScope, execution_fingerprint: SHA256) -> str:
    """Host fingerprint must bind its linker settings, policy and consent if needed."""
    return contract_id("queued-linking", scope.fingerprint, execution_fingerprint)


@dataclass(frozen=True)
class PreparedExtraction:
    operation: ExtractionOperation
    schema: ExtractionSchema
    original: bytes
    extractor: Extractor
    execution_fingerprint: SHA256


@dataclass(frozen=True)
class PreparedLinking:
    scope: GraphScope
    context: LinkingContext
    linker: EntityLinker
    execution_fingerprint: SHA256
    known_evidence: tuple[EvidenceRecord, ...] = ()


class PassageJobHandlers:
    """Compose runtime handlers; use the same artifact and staging files on restart."""

    def __init__(
        self,
        artifacts: PassageArtifacts,
        *,
        prepare_extraction: Callable[[str], AbstractContextManager[PreparedExtraction]],
        prepare_linking: Callable[
            [str, ExtractionCandidates], AbstractContextManager[PreparedLinking]
        ],
        open_staging: Callable[[], AbstractContextManager[StagingStore]],
    ) -> None:
        self._artifacts = artifacts
        self._prepare_extraction = prepare_extraction
        self._prepare_linking = prepare_linking
        self._open_staging = open_staging

    def handlers(self) -> dict[str, TaskHandler]:
        return {EXTRACT: self.extract, LINK: self.link, STAGE: self.stage}

    def recovery(self) -> dict[str, RecoveryHandler]:
        return {
            EXTRACT: self.recover_artifact,
            LINK: self.recover_artifact,
            STAGE: self.recover_stage,
        }

    @staticmethod
    def _artifact_ref(task: TaskClaim | InterruptedTask) -> str:
        return contract_id(
            "passage-artifact",
            task.job_id,
            task.spec.task_id,
            task.spec.kind,
            task.spec.input_ref or "unbound",
        )

    def _save(self, ctx: TaskContext, artifact: PassageArtifact) -> TaskResult:
        ctx.report(TaskProgress(stage="checkpointing-candidates"))
        if not ctx.authorize_commit():
            return TaskResult()
        ref = self._artifact_ref(ctx.claim)
        self._artifacts.put(ref, artifact)
        return TaskResult(output_ref=ref)

    def extract(self, ctx: TaskContext) -> TaskResult:
        ref = ctx.claim.spec.input_ref
        if ref is None:
            return TaskResult(error_code="missing-extraction-binding")
        ctx.report(TaskProgress(stage="preparing-extraction"))
        with self._prepare_extraction(ref) as prepared:
            operation = prepared.operation
            release = operation.profile.ontology_release
            if (
                release is None
                or extraction_input_ref(operation, prepared.execution_fingerprint) != ref
            ):
                return TaskResult(error_code="extraction-binding-changed")
            expected = profile_for_extractor(
                prepared.extractor,
                prepared.schema,
                ontology_release=release,
                limits=operation.profile.limits,
            )
            if expected != operation.profile:
                return TaskResult(error_code="extraction-profile-changed")
            operation.subject.verify(prepared.original)
            if ctx.should_abort():
                return TaskResult()
            ctx.report(TaskProgress(stage="extracting"))
            failure: str | None = None

            def fail(code: str) -> None:
                nonlocal failure
                failure = code

            def report(stage: str, index: int, limit: int) -> None:
                ctx.report(TaskProgress(stage=stage, attempt_index=index, attempt_limit=limit))

            with observe_extraction(ExtractionActivity(report, ctx.should_abort, fail)):
                candidates, gaps = propose_and_validate(
                    operation,
                    prepared.extractor,
                    prepared.schema,
                    prepared.original,
                    run_id=contract_id(
                        "queued-extraction-run",
                        self._artifact_ref(ctx.claim),
                        str(ctx.claim.attempt),
                    ),
                )
            if failure is not None:
                return TaskResult(error_code=failure)
        return self._save(ctx, PassageArtifact(phase="extracted", candidates=candidates, gaps=gaps))

    def _load_upstream(
        self, task: TaskClaim | InterruptedTask, kind: Literal["extracted", "linked"]
    ) -> PassageArtifact:
        outputs = [
            dep.output_ref for dep in task.dependencies if dep.requires_output and dep.satisfied
        ]
        if len(outputs) != 1 or outputs[0] is None:
            raise ValueError("exactly one passage artifact prerequisite is required")
        artifact = self._artifacts.find(outputs[0])
        if artifact is None or artifact.phase != kind:
            raise ValueError("missing prerequisite or unexpected passage artifact phase")
        return artifact

    def link(self, ctx: TaskContext) -> TaskResult:
        ref = ctx.claim.spec.input_ref
        if ref is None:
            return TaskResult(error_code="missing-linking-binding")
        artifact = self._load_upstream(ctx.claim, "extracted")
        ctx.report(TaskProgress(stage="preparing-linking"))
        with self._prepare_linking(ref, artifact.candidates) as prepared:
            self._verify_linking(ref, prepared, artifact.candidates)
            if ctx.should_abort():
                return TaskResult()
            ctx.report(TaskProgress(stage="linking"))
            run_id = contract_id(
                "queued-linking-run", self._artifact_ref(ctx.claim), str(ctx.claim.attempt)
            )
            report = prepared.linker.link(prepared.context, run_id=run_id)
            if report.run_id != run_id:
                raise ValueError("linking report has a different run lineage")
            linked = apply_link_proposals(
                artifact.candidates,
                report,
                known_entities=prepared.context.known_entities,
                known_evidence=prepared.known_evidence,
            )
        return self._save(
            ctx,
            PassageArtifact(phase="linked", candidates=linked, gaps=artifact.gaps, linking=report),
        )

    @staticmethod
    def _verify_linking(
        ref: str, prepared: PreparedLinking, candidates: ExtractionCandidates
    ) -> None:
        scope, context = prepared.scope, prepared.context
        if (
            context.candidates != candidates
            or scope != candidates.operation.exposure.scope
            or linking_input_ref(scope, prepared.execution_fingerprint) != ref
        ):
            raise ValueError("pinned linking input changed")
        for record in (
            *context.known_entities,
            *context.known_relationships,
            *context.identity_decisions,
        ):
            if record.visibility.approval != ApprovalStatus.APPROVED or not scope.includes(
                record.visibility
            ):
                raise ValueError("linking context contains an unapproved or out-of-scope record")
        for record in prepared.known_evidence:
            if record.visibility.approval != ApprovalStatus.APPROVED or not scope.includes_evidence(
                record.visibility
            ):
                raise ValueError("linking evidence is unapproved or out of scope")
        visible_entities = {record.entity_id for record in context.known_entities}
        if any(
            edge.source_id not in visible_entities or edge.target_id not in visible_entities
            for edge in context.known_relationships
        ):
            raise ValueError("linking relationships require both visible endpoints")

    def _staging_input(
        self, task: TaskClaim | InterruptedTask
    ) -> tuple[ExtractionCandidates, tuple[CoverageGap, ...]]:
        artifact = self._load_upstream(task, "linked")
        stage_run_id = contract_id("queued-staging-run", task.job_id, task.spec.task_id)
        return artifact.candidates.model_copy(update={"run_id": stage_run_id}), artifact.gaps

    def stage(self, ctx: TaskContext) -> TaskResult:
        candidates, gaps = self._staging_input(ctx.claim)
        if not (candidates.entities or candidates.relations or gaps):
            return TaskResult()  # A valid empty result is not a staged proposal.
        with self._open_staging() as staging:
            ctx.report(TaskProgress(stage="staging"))
            if not ctx.authorize_commit():
                return TaskResult()
            return TaskResult(output_ref=staging.stage(candidates, gaps))

    def recover_artifact(self, task: InterruptedTask) -> RecoveryDecision | None:
        ref = self._artifact_ref(task)
        artifact = self._artifacts.find(ref)
        phase = "extracted" if task.spec.kind == EXTRACT else "linked"
        if artifact is None or artifact.phase != phase:
            return None  # An upstream model call may be uncertain; do not silently replay.
        return RecoveryDecision(outcome="committed", output_ref=ref)

    def recover_stage(self, task: InterruptedTask) -> RecoveryDecision:
        candidates, gaps = self._staging_input(task)
        with self._open_staging() as staging:
            ref = staging.proposal_id(candidates, gaps)
            row = staging.find(ref)
            if row is not None and candidates.run_id in row["run_ids"]:
                return RecoveryDecision(outcome="committed", output_ref=ref)
        # This task has no model call and staging by identity is idempotent.
        return RecoveryDecision(outcome="retry-safe")
