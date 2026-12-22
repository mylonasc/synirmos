"""Bridge studio values to the neutral extraction contracts.

The studio fabricates a *local, review-only* graph scope so the library's
validation boundary stays exercised: proposals are PROPOSED visibility, pinned
to one observation instant, and nothing is published. This is intentionally a
demonstration scope, not an authorization or persistence adapter.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from synirmos.core.context import ExposureSet
from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.extraction import ExtractionLimits, ExtractionOperation
from synirmos.core.graph import (
    ApprovalStatus,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    Visibility,
)
from synirmos.core.temporal import ReadPoint
from synirmos.extraction.profiles import profile_for_schema
from synirmos.extraction.schema import ExtractionSchema
from synirmos.extraction.subjects import subject_for_span

from .documents import STUDIO_COLLECTION, STUDIO_SOURCE, StudioChunk, StudioDocument
from .models import ClassSpec, PredicateSpec

STUDIO_RELEASE_PREFIX = "kg-studio:review"


def build_schema(classes: list[ClassSpec], predicates: list[PredicateSpec]) -> ExtractionSchema:
    """Translate studio vocabulary into the library schema contract."""

    domains: dict[str, list[str]] = {}
    ranges: dict[str, list[str]] = {}
    for predicate in predicates:
        if predicate.subject_classes:
            domains[predicate.id] = list(predicate.subject_classes)
        if predicate.object_classes:
            ranges[predicate.id] = list(predicate.object_classes)
    return ExtractionSchema(
        allowed_classes=tuple(item.id for item in classes),
        allowed_predicates=tuple(item.id for item in predicates),
        domains=domains,
        ranges=ranges,
    )


def release_for(schema: ExtractionSchema) -> str:
    return f"{STUDIO_RELEASE_PREFIX}:{schema.fingerprint[:16]}"


def artifact(
    name: str, *, version: str = "1", config: dict[str, Any] | None = None
) -> ArtifactSpec:
    return ArtifactSpec(
        implementation=f"kg-studio:{name}",
        implementation_version=version,
        config_fingerprint=json_fingerprint(config or {}),
    )


def limits_for(*, max_entities: int = 256, max_relations: int = 512) -> ExtractionLimits:
    return ExtractionLimits(
        max_entities=max(1, max_entities),
        max_relations=max(1, max_relations),
        max_evidence_spans=max(64, max_entities * 4),
        # Model-backed strategies (GLiNER, Ollama) check this per operation and
        # abstain when it is zero; the lexical baseline never calls a model.
        # The library default of 4 covers one call per propose, including the
        # long-document windowing route.
        max_model_calls=4,
        max_input_tokens=16_000,
        max_output_tokens=4_000,
    )


def build_operation(
    document: StudioDocument,
    chunk: StudioChunk,
    schema: ExtractionSchema,
    *,
    task: ArtifactSpec,
    model: ArtifactSpec,
    prompt: ArtifactSpec,
    tools: ArtifactSpec,
    limits: ExtractionLimits | None = None,
) -> ExtractionOperation:
    """Bind one chunk to an exact review-only operation."""

    release = release_for(schema)
    observed = document.revision.timing.observed_at
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=UTC)
    point = ReadPoint(valid_time=observed, info_horizon=observed)
    pin = SnapshotPin(
        database_id="kg-studio:memory",
        snapshot_id=f"studio:{document.id}",
        provenance_fingerprint=json_fingerprint(document.revision.revision_id),
        graph_profile_fingerprint=json_fingerprint({"profile": "kg-studio/1"}),
        point=point,
        ontology_release=release,
    )
    scope = ScopeGrant(
        principal_id="kg-studio:local-user",
        authorization_fingerprint=json_fingerprint({"grant": "studio-review-only"}),
        snapshot=pin,
        collection_ids=(STUDIO_COLLECTION,),
        source_instances=(STUDIO_SOURCE,),
        approvals=(ApprovalStatus.PROPOSED,),
    ).restrict(ScopeRequest(point=point, approvals=(ApprovalStatus.PROPOSED,)))
    visibility = Visibility(
        source_instance=STUDIO_SOURCE,
        collection_ids=(STUDIO_COLLECTION,),
        approval=ApprovalStatus.PROPOSED,
        timing=document.revision.timing,
    )
    subject = subject_for_span(
        document.revision,
        chunk.span(document.revision),
        chunk.text,
        visibility,
        chunk_occurrence_id=chunk.id,
    )
    profile = profile_for_schema(
        schema,
        ontology_release=release,
        task=task,
        model=model,
        prompt=prompt,
        tools=tools,
        limits=limits,
    )
    return ExtractionOperation(
        subject=subject,
        profile=profile,
        exposure=ExposureSet(scope=scope, contexts=()),
        analysis_version="studio-1",
    )


def local_byte_span(operation: ExtractionOperation, start: int, end: int) -> tuple[int, int]:
    """Convert a subject character span to absolute revision bytes."""

    subject = operation.subject
    encoding = subject.revision.encoding
    prefix = len(subject.text[:start].encode(encoding))
    length = len(subject.text[start:end].encode(encoding))
    return subject.span.start + prefix, subject.span.start + prefix + length


def evidence_span(operation: ExtractionOperation, start: int, end: int) -> Any:
    from synirmos.core.documents import SourceSpan
    from synirmos.core.extraction import EvidenceSpan

    byte_start, byte_end = local_byte_span(operation, start, end)
    return EvidenceSpan(
        span=SourceSpan(
            revision_id=operation.subject.revision.revision_id,
            content=operation.subject.revision.content,
            start=byte_start,
            end=byte_end,
        ),
        quote=operation.subject.text[start:end],
    )


def now_utc() -> datetime:
    return datetime.now(UTC)
