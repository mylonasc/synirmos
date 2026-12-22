"""Read-only finite-range reasoning using native signed Datalog on scoped slices."""

from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.equality import EqualityScope, SameAs, canonicalize
from gestaltdb.reasoning.model import ReasoningLimitError
from gestaltdb.reasoning.typed import TypedFact

from ..core.extraction import ClaimFrame
from ..core.limits import ReadUsage, UnsupportedReadError
from ..core.reasoning import (
    EqualityClass,
    EqualityPolicy,
    EqualitySupport,
    RangeAdmissionLimits,
    RangeEqualityReport,
    RangeReasoningResult,
    ReasoningLimitExceeded,
    SegmentEquality,
)
from ..core.temporal import ValidInterval
from .mappings.equality import REVIEWED_LABEL, read_decision
from .range_reads import range_segments
from .readers import GestaltScopedReader
from .reasoning_support import CitationVerifier, reasoning_gap
from .signed_reasoning import SignedProjection, derive_signed, representatives, signed_program


def _segment_equality(segment, rows, individuals, policy: EqualityPolicy, scope, limits):
    """Apply reviewed links admitted over this exact segment; facts stay separate."""
    supports, gaps = [], []
    for node in segment.entities:
        if node.labels != (REVIEWED_LABEL,):
            continue
        decision = read_decision(node)
        if not {decision.left_id, decision.right_id} <= individuals:
            gaps.append(
                reasoning_gap(
                    "equality-endpoints-unadmitted",
                    "An approved identity decision cites individuals outside the admitted scope.",
                )
            )
            continue
        supports.append(
            EqualitySupport(decision=decision, record_id=node.entity_id, version_id=node.version_id)
        )
    if len(supports) > policy.max_links:
        raise ReasoningLimitExceeded("range equality exceeded max_links")
    views = tuple(
        TypedFact(fact.predicate, (fact.values[0], fact.values[1]))
        for fact in {key[0] for key in rows}
        if fact.predicate != TYPE_PREDICATE and all(isinstance(term, str) for term in fact.values)
    )
    try:
        mapping = canonicalize(
            views,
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
        raise ReasoningLimitExceeded("range equality exceeded max_classes")
    return supports, classes, mapping, gaps


def _canonical_facts(rows, mapping):
    """Rewrite individual endpoints only; record-keyed and literal terms are untouched."""

    def term(value):
        return mapping.representative(value) if isinstance(value, str) else value

    rewritten = {}
    for (fact, record_id, _), record in rows.items():
        if fact.predicate == TYPE_PREDICATE:
            current = TypedFact(fact.predicate, (term(fact.values[0]), fact.values[1]))
        else:
            current = type(fact)(fact.predicate, tuple(map(term, fact.values)))
        rewritten.setdefault(current, (record_id, record))
    return rewritten


def _segment_results(
    segment, projection, program, predicate, quotes, limits, remaining, equality, scope
):
    rows, individuals, incomplete = projection.observations(segment)
    if incomplete:
        return (
            (),
            (),
            (
                reasoning_gap(
                    "review-clock-unavailable", "A legacy range input lacks its review clock."
                ),
            ),
            None,
        )
    justification = None
    equality_gaps = ()
    if equality is not None:
        supports, classes, mapping, equality_gaps = _segment_equality(
            segment, rows, individuals, equality, scope, limits
        )
        by_fact = _canonical_facts(rows, mapping)
        if supports or classes:
            justification = SegmentEquality(
                valid=segment.valid,
                digest=mapping.digest,
                supports=tuple(
                    sorted(supports, key=lambda item: (item.record_id, item.version_id))
                ),
                classes=classes,
            )
    else:
        # One deterministic version per leaf in a native witness, but retain
        # independent observed supports in the separate observation list.
        by_fact = representatives(rows)
    observed, inferred = derive_signed(
        rows, by_fact, program, predicate, quotes, limits, remaining, valid=segment.valid
    )
    return observed, inferred, equality_gaps, justification


def evaluate_range(
    *,
    reader,
    pinned_program,
    limits,
    frozen_reads,
    window,
    predicate,
    world,
    holder_agent_id,
    admission,
    equality=None,
):
    if not isinstance(reader, GestaltScopedReader):
        raise UnsupportedReadError("range evaluation requires audited version history")
    scope = reader.scope
    if equality is not None and (world != "world" or holder_agent_id is not None):
        raise ValueError("read-time identity equality applies only to the shared world frame")
    equality = (
        None
        if equality is None
        else EqualityPolicy.model_validate(equality.model_dump(mode="json"))
    )
    window = (
        scope.snapshot.event_window
        if window is None
        else ValidInterval.model_validate(window.model_dump(mode="json"))
    )
    if window is None:
        raise ValueError("range evaluation requires an event window in the snapshot pin")
    scope.require_event_window(window)
    if predicate is not None and (not isinstance(predicate, str) or not predicate.strip()):
        raise ValueError("predicate must be absent or a nonblank string")
    frame = ClaimFrame(epistemic_world=world, holder_agent_id=holder_agent_id)
    admission = (
        RangeAdmissionLimits()
        if admission is None
        else RangeAdmissionLimits.model_validate(admission.model_dump(mode="json"))
    )
    policy, compiled, pack, usage = pinned_program()
    program = signed_program(compiled.native.program, pack)
    projection = SignedProjection(compiled, policy.release, frame, limits.max_input_facts)
    observed, inferred, segments, gaps = [], [], [], []
    justifications, equality_gaps = [], []
    quotes = CitationVerifier((), frozen_reads, limits.max_source_bytes)
    for segment in range_segments(
        reader,
        window,
        max_versions=admission.max_versions,
        max_segments=admission.max_segments,
        max_membership_checks=admission.max_membership_checks,
        initial_usage=usage,
    ):
        segments.append(segment.valid)
        if segment.gaps:
            gaps.extend(segment.gaps)
            continue
        quotes.select_evidence(segment.evidence)
        assertions, conclusions, missing, justification = _segment_results(
            segment,
            projection,
            program,
            predicate,
            quotes,
            limits,
            limits.max_results - len(observed) - len(inferred),
            equality,
            scope,
        )
        observed.extend(assertions)
        inferred.extend(conclusions)
        gaps.extend(missing)
        if justification is not None:
            justifications.append(justification)
        for item in missing:
            if item not in equality_gaps:
                equality_gaps.append(item)
    report = (
        None
        if equality is None
        else RangeEqualityReport(
            snapshot=scope.snapshot,
            scope_fingerprint=scope.fingerprint,
            segments=tuple(justifications),
            gaps=tuple(equality_gaps),
        )
    )
    if report is not None:
        gaps.extend(gap for gap in report.gaps if gap not in gaps)
    outcome = RangeReasoningResult(
        snapshot=scope.snapshot,
        scope_fingerprint=scope.fingerprint,
        window=window,
        world=world,
        holder_agent_id=holder_agent_id,
        ontology_activation=policy.activation_id,
        rule_pack_fingerprint=None if pack is None else pack.fingerprint,
        program_digest=program.digest,
        segments=tuple(segments),
        observed=tuple(observed),
        inferred=tuple(inferred),
        gaps=tuple(gaps),
        equality=report,
    )
    ReadUsage(
        results=len(observed) + len(inferred),
        output_bytes=len(outcome.model_dump_json().encode("utf-8")),
    ).check(scope.limits)
    return outcome
