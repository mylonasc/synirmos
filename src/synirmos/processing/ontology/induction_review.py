"""Explicit review of staged induction drafts, independent of graph publication."""

from __future__ import annotations

from datetime import datetime
from os import fsync
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import Field, StrictInt, field_validator

from ...core.contracts import SHA256, ArtifactSpec, ContractModel, NonBlank, json_fingerprint
from ...core.models import ensure_utc
from .artifacts import validate_release
from .compiler import compile_schema
from .induction import InducedTerm, InductionRun
from .models import OntologyClass, OntologyProperty, OntologyRelease, class_id_for, property_id_for
from .registry import OntologyRegistry


class TermDecision(ContractModel):
    proposal: StrictInt = Field(ge=0)
    outcome: Literal["approve", "reject"]
    rationale: NonBlank


class InductionReview(ContractModel):
    """Supplied by the trusted review host, never by the proposer."""

    stage_fingerprint: SHA256
    reviewer: NonBlank
    reviewed_at: datetime
    decisions: tuple[TermDecision, ...]

    @field_validator("reviewed_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)


class StagedInduction(ContractModel):
    run: InductionRun

    @property
    def fingerprint(self) -> str:
        return json_fingerprint(self.model_dump(mode="json"))


def _apply(
    base: OntologyRelease, terms: tuple[InducedTerm, ...], *, at: datetime, version: str
) -> OntologyRegistry:
    registry = OntologyRegistry(classes=base.classes, properties=base.properties, updated_at=at)
    proposed_classes = {}
    for term in terms:
        if term.kind == "class":
            if term.domains or term.ranges:
                raise ValueError("class proposal has property endpoints")
            class_id = class_id_for(term.name)
            registry, _ = registry.register_class(
                OntologyClass(
                    class_id=class_id,
                    name=term.name.strip(),
                    definition=term.definition,
                    introduced_in=version,
                ),
                at=at,
            )
            proposed_classes[term.name.strip().lower()] = class_id

    def endpoint(reference: str) -> str:
        return proposed_classes.get(reference.strip().lower(), reference)

    for term in terms:
        if term.kind == "property":
            registry, _ = registry.register_property(
                OntologyProperty(
                    property_id=property_id_for(term.name),
                    name=term.name.strip(),
                    definition=term.definition,
                    introduced_in=version,
                    domains=tuple(sorted({endpoint(ref) for ref in term.domains})),
                    ranges=tuple(sorted({endpoint(ref) for ref in term.ranges})),
                ),
                at=at,
            )
    return registry


def _require_base(run: InductionRun, release: OntologyRelease, activation_id: str) -> None:
    if (
        run.snapshot.ontology_release != activation_id
        or run.release_fingerprint != release.fingerprint
        or run.release_artifact_fingerprint != json_fingerprint(release.model_dump(mode="json"))
    ):
        raise ValueError("stale or mismatched base release")


def stage_induction(
    run: InductionRun, *, base: OntologyRelease, activation_id: str
) -> StagedInduction:
    """Check the entire change set against the full base, without applying it."""
    if run.abstention is not None or not run.proposals:
        raise ValueError("no successful proposals to stage")
    _require_base(run, base, activation_id)
    validate_release(base)
    registry = _apply(base, run.proposals, at=base.created_at, version=base.version)
    registry.release(base.version, at=base.created_at, created_by=base.created_by)
    return StagedInduction(run=run)


class ReviewedInductionRelease(ContractModel):
    """Keep this audit artifact beside the release, not in the active ontology."""

    stage: StagedInduction
    review: InductionReview
    release: OntologyRelease
    schema_fingerprint: SHA256

    @property
    def lineage(self) -> ArtifactSpec:
        """Exact audit identity for downstream extraction profiles."""
        return ArtifactSpec(
            implementation="synirmos:reviewed-ontology-induction",
            implementation_version="1",
            config_fingerprint=json_fingerprint(self.model_dump(mode="json")),
        )

    def bind_task(self, task: ArtifactSpec) -> ArtifactSpec:
        """Retain extractor task identity while qualifying it by this review."""
        return ArtifactSpec(
            implementation=task.implementation,
            implementation_version=task.implementation_version,
            config_fingerprint=json_fingerprint(
                {"task": task.fingerprint, "review": self.lineage.fingerprint}
            ),
        )


def prepare_induced_release(
    stage: StagedInduction,
    review: InductionReview,
    *,
    current: OntologyRelease,
    activation_id: str,
    version: str,
    at: datetime,
) -> ReviewedInductionRelease:
    """Prepare a new immutable release; the authorized writer owns activation.

    The host must read the current approved release and serialize this check
    with publication under its ontology writer policy.
    """
    _require_base(stage.run, current, activation_id)
    if review.stage_fingerprint != stage.fingerprint:
        raise ValueError("review does not refer to this staged run")
    decisions = {item.proposal: item for item in review.decisions}
    if len(decisions) != len(review.decisions) or set(decisions) != set(
        range(len(stage.run.proposals))
    ):
        raise ValueError("review must decide every proposal exactly once")
    terms = tuple(
        term
        for index, term in enumerate(stage.run.proposals)
        if decisions[index].outcome == "approve"
    )
    if not terms:
        raise ValueError("no approved proposals to release")
    if not version.strip() or version == current.version:
        raise ValueError("induction requires a new release version")
    at = ensure_utc(at)
    if at <= current.created_at or not current.created_at <= review.reviewed_at <= at:
        raise ValueError("release and review times must follow the base release")
    registry = _apply(current, terms, at=at, version=version)
    release = registry.release(
        version, at=at, created_by=review.reviewer, supersedes=current.version
    )
    return ReviewedInductionRelease(
        stage=stage,
        review=review,
        release=release,
        schema_fingerprint=compile_schema(release).fingerprint,
    )


def write_induction_artifact(
    artifact: StagedInduction | InductionReview | ReviewedInductionRelease, path: str | Path
) -> Path:
    """Persist an immutable stage or review in a caller-controlled private directory.

    Exact retry is safe. An existing path with different content is never replaced.
    Files contain source quotes; access and retention are the host's responsibility.
    """
    target = Path(path)
    payload = artifact.model_dump_json().encode("utf-8") + b"\n"
    with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            fsync(stream.fileno())
            target.hardlink_to(temporary)
        except FileExistsError:
            if target.read_bytes() != payload:
                raise ValueError(
                    "induction artifact path already holds different content"
                ) from None
        finally:
            temporary.unlink()
    return target
