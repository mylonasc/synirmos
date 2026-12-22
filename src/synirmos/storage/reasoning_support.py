"""Query-local citation verification, coverage gaps and native limit translation."""

from gestaltdb.reasoning.equality import EqualityScope, SameAs, canonicalize
from gestaltdb.reasoning.model import ReasoningLimitError, ReasoningLimits

from ..core.context import EvidenceRecord
from ..core.documents import ContentMismatchError
from ..core.models import CoverageGap, CoverageStatus
from ..core.reasoning import (
    EqualityClass,
    EqualityPolicy,
    EqualitySupport,
    PointReasoningLimits,
    QuoteCitation,
    ReasoningLimitExceeded,
)
from .mappings.equality import REVIEWED_LABEL, read_decision


def reasoning_gap(code: str, message: str) -> CoverageGap:
    return CoverageGap(
        code=code, source="reasoning:point", status=CoverageStatus.PARTIAL, message=message
    )


def native_limits_for(limits: PointReasoningLimits) -> ReasoningLimits:
    return ReasoningLimits(
        **limits.model_dump(
            exclude={
                "schema_version",
                "max_results",
                "max_witness_nodes",
                "max_source_bytes",
                "max_modal_states",
            }
        )
    )


class CitationVerifier:
    def __init__(self, evidence, frozen_reads, max_source_bytes):
        self.frozen_reads = frozen_reads
        self.remaining = max_source_bytes
        self.verified = {}
        self.select_evidence(evidence)

    def select_evidence(self, evidence) -> None:
        """Replace segment-local visibility; retain only revision checks and byte budget."""
        self.evidence = {item.evidence_id: item for item in evidence}
        self.cache = {}

    def quote(self, evidence_id: str) -> QuoteCitation | None:
        if evidence_id not in self.cache:
            item = self.evidence.get(evidence_id)
            self.cache[evidence_id] = None if item is None else self._quote(item)
        return self.cache[evidence_id]

    def _quote(self, item: EvidenceRecord) -> QuoteCitation | None:
        span = item.span
        fields = item.properties.to_dict()
        quote, encoding = fields.get("quote"), fields.get("encoding", "utf-8")
        if (
            span is None
            or not isinstance(quote, str)
            or not quote
            or not isinstance(encoding, str)
            or encoding not in {"utf-8", "utf-8-sig", "latin-1", "ascii"}
        ):
            return None
        data = self.frozen_reads.get(span.revision_id)
        if not isinstance(data, bytes):
            return None
        key = (span.revision_id, span.content)
        if key not in self.verified:
            self.verified[key] = False
            if len(data) <= self.remaining:
                self.remaining -= len(data)
                try:
                    span.content.verify(data)
                except ContentMismatchError:
                    return None
                self.verified[key] = True
        if not self.verified[key]:
            return None
        try:
            matched = data[span.start : span.end].decode(encoding) == quote
        except UnicodeDecodeError:
            return None
        if not matched:
            return None
        return QuoteCitation(
            evidence_id=item.evidence_id,
            version_id=item.version_id,
            source_instance=item.visibility.source_instance,
            span=span,
            quote=quote,
        )


def verified_citations(
    evidence_ids: tuple[str, ...],
    quotes: CitationVerifier,
    *,
    missing_message: str,
) -> tuple[tuple[QuoteCitation, ...], tuple[CoverageGap, ...]]:
    """Verify every cited evidence ID against frozen source bytes, reporting a gap if incomplete."""

    citations = tuple(quote for key in evidence_ids if (quote := quotes.quote(key)) is not None)
    if not citations or len(citations) != len(evidence_ids):
        return citations, (reasoning_gap("proof-quote-unverified", missing_message),)
    return citations, ()


def canonicalize_equality_links(
    entities,
    individuals: set[str],
    fact_views: tuple,
    policy: EqualityPolicy,
    scope,
    limits: PointReasoningLimits,
    *,
    label: str,
):
    """Apply admitted reviewed equality links and compute bounded canonical equivalence classes."""

    supports, gaps = [], []
    for record in entities:
        if record.labels != (REVIEWED_LABEL,):
            continue
        decision = read_decision(record)
        if (
            not {decision.left_id, decision.right_id} <= individuals
            or decision.left_id == decision.right_id
        ):
            gaps.append(
                reasoning_gap(
                    "equality-endpoints-unadmitted",
                    "An approved identity decision cites individuals outside the admitted scope.",
                )
            )
            continue
        supports.append(
            EqualitySupport(
                decision=decision, record_id=record.entity_id, version_id=record.version_id
            )
        )
    if len(supports) > policy.max_links:
        raise ReasoningLimitExceeded(f"{label} exceeded max_links")
    try:
        mapping = canonicalize(
            fact_views,
            tuple(SameAs(item.decision.left_id, item.decision.right_id) for item in supports),
            scope=EqualityScope(scope_id=scope.fingerprint),
            max_entities=limits.max_input_facts,
        )
    except ReasoningLimitError as exc:
        raise ReasoningLimitExceeded(str(exc)) from exc
    classes = tuple(
        EqualityClass(representative=representative, members=members)
        for representative, members in mapping.classes
        if len(members) > 1
    )
    if len(classes) > policy.max_classes:
        raise ReasoningLimitExceeded(f"{label} exceeded max_classes")
    return supports, classes, mapping, gaps
