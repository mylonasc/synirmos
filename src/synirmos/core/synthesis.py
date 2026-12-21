"""Reviewed cross-chunk synthesis: one claim, several cited spans, per-span byte proof.

Chunk-level extraction stays single-subject (``ExtractionCandidates`` binds every
evidence span inside one contiguous ``ExtractionSubject``). A composite statement
about an already-published graph — several quotes from different chunks or
revisions supporting one claim — is a different object with different duties:
it is proposed *after* publication, it cites each span separately, and every
span must verify against the bytes of **its own** captured revision.

Nothing here grants write access or approves a claim: review, scope and horizon
enforcement stay external, and a synthesis record never rewrites the observed
mentions or assertions it interprets. Transitivity/rule closure is native
entailment, not synthesis; this contract only records a reviewed reading of
several cited spans.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Self

from pydantic import Field, field_validator, model_validator

from .contracts import ContractModel, NonBlank, contract_id, json_fingerprint
from .documents import ContentMismatchError, SourceSpan
from .extraction import ClaimFrame, ClaimPolarity
from .graph import ApprovedVersionReview
from .temporal import ValidInterval


class SynthesisSpan(ContractModel):
    """One quoted byte span inside one pinned chunk occurrence.

    ``evidence_id`` names the already-published evidence record carrying this
    span; ``chunk_occurrence_id`` names the chunk record it lies in. Neither ID
    is proof: the quote is re-verified against the revision bytes, and both
    records are re-read at the pin.
    """

    evidence_id: NonBlank
    chunk_occurrence_id: NonBlank
    span: SourceSpan
    quote: NonBlank
    encoding: NonBlank = "utf-8"

    @model_validator(mode="after")
    def nonempty_span(self) -> Self:
        if self.span.start == self.span.end:
            raise ValueError("a synthesis span cannot be empty")
        return self

    def verify(self, original: bytes) -> None:
        """Re-check the content digest, offsets and exact quote against original bytes."""
        if self.span.extract(original).decode(self.encoding) != self.quote:
            raise ContentMismatchError("synthesis quote differs from its own revision bytes")

    @property
    def fingerprint(self) -> str:
        return json_fingerprint(self.model_dump(mode="json"))


class SynthesisClaim(ContractModel):
    """A composite reading over published records, supported by spans from >=2 chunks.

    The cross-chunk requirement is the point of the contract: one span inside
    one chunk is an ordinary assertion, not a synthesis.
    """

    subject_id: NonBlank
    predicate_id: NonBlank
    object_id: NonBlank
    polarity: ClaimPolarity = ClaimPolarity.POSITIVE
    frame: ClaimFrame | None = None
    valid: ValidInterval
    rationale: NonBlank
    spans: tuple[SynthesisSpan, ...] = Field(min_length=2)

    @field_validator("spans")
    @classmethod
    def canonical_spans(cls, values: tuple[SynthesisSpan, ...]) -> tuple[SynthesisSpan, ...]:
        """Canonical order: the claim ID must not depend on argument order."""
        return tuple(sorted(values, key=lambda span: span.fingerprint))

    @model_validator(mode="after")
    def spans_span_chunks(self) -> Self:
        if self.subject_id == self.object_id:
            raise ValueError("a synthesis claim needs two distinct endpoints")
        anchors = {span.chunk_occurrence_id for span in self.spans}
        if len(anchors) < 2:
            raise ValueError("a synthesis claim needs spans from at least two chunk occurrences")
        if len({span.fingerprint for span in self.spans}) != len(self.spans):
            raise ValueError("a synthesis claim cannot repeat the same span")
        if len({span.evidence_id for span in self.spans}) != len(self.spans):
            raise ValueError("each synthesis span needs its own cited evidence record")
        return self

    @property
    def supports(self) -> tuple[str, ...]:
        return tuple(sorted({span.chunk_occurrence_id for span in self.spans}))

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        return tuple(sorted({span.evidence_id for span in self.spans}))

    @property
    def fingerprint(self) -> str:
        return json_fingerprint(self.model_dump(mode="json"))

    @property
    def claim_id(self) -> str:
        return contract_id("synthesis-claim", self.fingerprint)


class SynthesisDecision(ContractModel):
    """The reviewed reading of one claim; review is payload/audit, never authority."""

    claim: SynthesisClaim
    review: ApprovedVersionReview

    @property
    def claim_id(self) -> str:
        return self.claim.claim_id

    @property
    def fingerprint(self) -> str:
        return json_fingerprint(self.model_dump(mode="json"))


class PublishedSynthesisRef(ContractModel):
    """Exact audited synthesis record and the version it targets."""

    entity_id: NonBlank
    version_id: NonBlank


class SynthesisRetraction(ContractModel):
    """Retract one exact approved synthesis version; nothing observed is rewritten."""

    target: PublishedSynthesisRef
    review: ApprovedVersionReview
    valid: ValidInterval

    @property
    def version_key(self) -> str:
        return contract_id("reviewed-synthesis-retraction", self.review.decision_id)


def verify_synthesis_spans(claim: SynthesisClaim, revisions: Mapping[str, bytes]) -> None:
    """Verify every span against the bytes of its own revision, or fail naming the span.

    A missing revision, a digest mismatch, an out-of-range offset or a quote that
    differs from the original bytes all raise; partial verification is never
    reported as success, and no source acquisition happens here.
    """
    for span in claim.spans:
        key = span.span.revision_id
        if key not in revisions:
            raise ContentMismatchError(f"no frozen bytes for synthesis span revision {key!r}")
        try:
            span.verify(revisions[key])
        except ContentMismatchError as exc:
            raise ContentMismatchError(
                f"synthesis span for revision {key!r} failed: {exc}"
            ) from exc
