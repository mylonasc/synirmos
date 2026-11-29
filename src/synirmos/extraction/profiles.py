"""Neutral extraction seam: compiled schema to proposer profile and generic runs.

A compiled ontology release becomes an :class:`ExtractionSchema` via
``processing.ontology.compiler.compile_schema``. This module is the rest of
the seam on the neutral side, without importing agents, models, storage, or
ontology state:

- :func:`allowlist_for_schema` derives the exact flat proposer allow-list
  (classes and predicates, verbatim). Domain/range alternatives stay
  downstream in :func:`validate_proposal`; the proposer treats both lists as
  sets and must never fold predicates or invent identifiers.
- :func:`profile_for_schema` binds that schema fingerprint plus the ontology
  release into an :class:`ExtractionProfile`, so every operation carries its
  ontology version and cache identity changes with the vocabulary.
- :func:`propose_and_validate` runs any :class:`Extractor` port implementer
  (deterministic fake today, JERE provider tomorrow) through the same trust
  boundary: operation/run lineage checks, schema admissibility with explicit
  gaps, and byte verification that fails closed. Nothing is published here.
"""

from __future__ import annotations

from ..core.contracts import ArtifactSpec
from ..core.extraction import (
    ExtractionCandidates,
    ExtractionLimits,
    ExtractionOperation,
    ExtractionProfile,
)
from ..core.models import CoverageGap
from ..core.ports.extraction import Extractor
from .schema import ExtractionSchema
from .validation import validate_proposal


def allowlist_for_schema(schema: ExtractionSchema) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the exact ``(classes, predicates)`` allow-list for a proposer.

    Verbatim copies of the schema lists; domain/range maps are deliberately
    excluded. Multiple allowed domain/range classes are alternatives, not
    conjunctive axioms, so admissibility stays downstream in validation.
    """

    return (tuple(schema.allowed_classes), tuple(schema.allowed_predicates))


def profile_for_schema(
    schema: ExtractionSchema,
    *,
    ontology_release: str,
    task: ArtifactSpec,
    model: ArtifactSpec,
    prompt: ArtifactSpec,
    tools: ArtifactSpec,
    limits: ExtractionLimits | None = None,
) -> ExtractionProfile:
    """Bind a compiled schema fingerprint and ontology release into a profile."""

    if not isinstance(ontology_release, str) or not ontology_release.strip():
        raise ValueError("profile_for_schema requires a nonblank ontology_release")
    return ExtractionProfile(
        task=task,
        model=model,
        prompt=prompt,
        tools=tools,
        schema_fingerprint=schema.fingerprint,
        ontology_release=ontology_release,
        limits=limits if limits is not None else ExtractionLimits(),
    )


def propose_and_validate(
    operation: ExtractionOperation,
    extractor: Extractor,
    schema: ExtractionSchema,
    original: bytes,
    *,
    run_id: str,
    source: str = "extraction",
) -> tuple[ExtractionCandidates, tuple[CoverageGap, ...]]:
    """Run any port implementer through the neutral validation boundary."""

    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("propose_and_validate requires a nonblank run_id")
    if not isinstance(extractor, Extractor):
        raise TypeError("extractor must implement the neutral Extractor port")
    candidates = extractor.propose(operation, run_id=run_id)
    if not isinstance(candidates, ExtractionCandidates):
        raise TypeError("extractor must return ExtractionCandidates")
    if candidates.operation.operation_id != operation.operation_id:
        raise ValueError("extractor returned candidates for a different operation")
    if candidates.run_id != run_id:
        raise ValueError("extractor returned candidates for a different run_id")
    return validate_proposal(candidates, schema, original, source=source)
