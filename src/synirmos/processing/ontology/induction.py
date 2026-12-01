"""Bounded corpus induction. This runner proposes changes; it cannot apply them."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, StrictInt

from ...core.contracts import (
    SHA256,
    ArtifactSpec,
    ContractModel,
    NonBlank,
    canonical_json,
    content_digest,
    json_fingerprint,
)
from ...core.documents import SourceSpan
from ...core.extraction import EvidenceSpan, ExtractionSubject
from ...core.graph import ApprovalStatus, GraphScope, SnapshotPin
from .artifacts import validate_release
from .models import OntologyRelease


class InductionLimits(ContractModel):
    max_passages: StrictInt = Field(default=24, ge=0)
    max_source_bytes: StrictInt = Field(default=1_000_000, ge=0)
    max_terms: StrictInt = Field(default=256, ge=0)
    max_request_bytes: StrictInt = Field(default=64_000, ge=0)
    max_reply_bytes: StrictInt = Field(default=16_000, ge=0)
    max_proposals: StrictInt = Field(default=16, ge=0)


@dataclass(frozen=True, slots=True)
class CorpusPassage:
    subject: ExtractionSubject
    original: bytes


class _Citation(ContractModel):
    passage: StrictInt = Field(ge=0, description="Zero-based passage handle")
    quote: NonBlank = Field(description="Exact verbatim text, unique within the passage")


class _Draft(ContractModel):
    kind: Literal["class", "property"]
    name: NonBlank
    definition: NonBlank
    domains: tuple[NonBlank, ...] = ()
    ranges: tuple[NonBlank, ...] = ()
    citations: tuple[_Citation, ...] = Field(min_length=1)


class _Reply(ContractModel):
    proposals: tuple[_Draft, ...]


class InducedTerm(ContractModel):
    kind: Literal["class", "property"]
    name: NonBlank
    definition: NonBlank
    domains: tuple[NonBlank, ...] = ()
    ranges: tuple[NonBlank, ...] = ()
    evidence: tuple[EvidenceSpan, ...] = Field(min_length=1)


class InductionRun(ContractModel):
    snapshot: SnapshotPin
    scope_fingerprint: SHA256
    release_fingerprint: NonBlank
    subjects: tuple[NonBlank, ...]
    model: ArtifactSpec
    prompt: ArtifactSpec
    limits: InductionLimits
    request_digest: SHA256 | None = None
    release_artifact_fingerprint: SHA256 | None = None
    request_bytes: int = 0
    reply_bytes: int = 0
    model_calls: int = 0
    abstention: str | None = None
    proposals: tuple[InducedTerm, ...] = ()


def _ground(draft: _Draft, sample: Sequence[CorpusPassage]) -> InducedTerm:
    evidence = []
    for citation in draft.citations:
        if citation.passage >= len(sample):
            raise ValueError("unknown passage handle")
        subject = sample[citation.passage].subject
        original = sample[citation.passage].original
        excerpt = original[subject.span.start : subject.span.end]
        quote = citation.quote.encode(subject.revision.encoding)
        start = excerpt.find(quote)
        if start < 0 or excerpt.find(quote, start + 1) >= 0:
            raise ValueError("missing or ambiguous quote")
        if excerpt[start : start + len(quote)].decode(subject.revision.encoding) != citation.quote:
            raise ValueError("quote does not round-trip in the source encoding")
        span = SourceSpan(
            revision_id=subject.span.revision_id,
            content=subject.span.content,
            start=subject.span.start + start,
            end=subject.span.start + start + len(quote),
        )
        evidence.append(
            EvidenceSpan(span=span, quote=citation.quote, encoding=subject.revision.encoding)
        )
    if draft.kind == "class" and (draft.domains or draft.ranges):
        raise ValueError("class proposals cannot declare domains or ranges")
    return InducedTerm(
        kind=draft.kind,
        name=draft.name,
        definition=draft.definition,
        domains=draft.domains,
        ranges=draft.ranges,
        evidence=tuple(evidence),
    )


def run_induction(
    sample: Sequence[CorpusPassage],
    *,
    scope: GraphScope,
    release: OntologyRelease,
    release_id: str,
    model: ArtifactSpec,
    prompt: ArtifactSpec,
    propose: Callable[[str, int], bytes],
    limits: InductionLimits | None = None,
    brief: str = "",
) -> InductionRun:
    """Call an injected structured backend once, only after scope and byte checks.

    The trusted caller selects the release from the authenticated pin and binds
    the callable to the recorded model/prompt. The callable receives canonical
    JSON and a reply byte cap; transport token/time limits belong to the adapter.
    This reference runner admits only small releases and does not read the KG.
    """
    limits = limits if limits is not None else InductionLimits()
    if not release_id.strip() or scope.snapshot.ontology_release != release_id:
        raise ValueError("base release must match the pinned release ID")
    if any(approval != ApprovalStatus.APPROVED for approval in scope.approvals):
        raise ValueError("induction scope must be approved-only")

    def record(**kwargs) -> InductionRun:
        return InductionRun(
            snapshot=scope.snapshot,
            scope_fingerprint=scope.fingerprint,
            release_fingerprint=release.fingerprint,
            subjects=kwargs.pop("subjects", ()),
            model=model,
            prompt=prompt,
            limits=limits,
            **kwargs,
        )

    if not sample:
        return record(abstention="empty_sample")
    if (
        len(sample) > limits.max_passages
        or sum(len(p.original) for p in sample) > limits.max_source_bytes
    ):
        return record(abstention="sample_budget")
    if len(release.classes) + len(release.properties) > limits.max_terms:
        return record(abstention="term_budget")
    validate_release(release)
    release_artifact = release.model_dump(mode="json")
    point = scope.snapshot.point
    if release.created_at > min(point.valid_time, point.info_horizon):
        raise ValueError("base release is beyond the scope horizon")
    for passage in sample:
        if not scope.includes(passage.subject.visibility):
            raise ValueError("induction passage is outside the effective scope")
        passage.subject.verify(passage.original)
    if not any(p.subject.text.strip() for p in sample):
        return record(abstention="empty_sample")
    subjects = tuple(p.subject.subject_id for p in sample)
    request = canonical_json(
        {
            "task": "Propose vocabulary additions grounded in the sample, not changes to apply. "
            "Use no proposals when the existing vocabulary suffices.",
            "brief": brief,
            "classes": release_artifact["classes"],
            "properties": release_artifact["properties"],
            "passages": [{"handle": i, "text": p.subject.text} for i, p in enumerate(sample)],
            "reply_schema": _Reply.model_json_schema(),
            "max_proposals": limits.max_proposals,
        }
    )
    encoded = request.encode("utf-8")
    if len(encoded) > limits.max_request_bytes:
        return record(subjects=subjects, request_bytes=len(encoded), abstention="request_budget")
    raw = propose(request, limits.max_reply_bytes)
    usage = dict(
        subjects=subjects,
        release_artifact_fingerprint=json_fingerprint(release_artifact),
        request_digest=content_digest(encoded),
        request_bytes=len(encoded),
        model_calls=1,
        reply_bytes=len(raw),
    )
    if len(raw) > limits.max_reply_bytes:
        return record(**usage, abstention="reply_budget")
    try:
        reply = _Reply.model_validate_json(raw)
        if len(reply.proposals) > limits.max_proposals:
            return record(**usage, abstention="proposal_budget")
        proposals = tuple(_ground(item, sample) for item in reply.proposals)
    except ValueError:
        return record(**usage, abstention="invalid_reply")
    return record(**usage, proposals=proposals)
