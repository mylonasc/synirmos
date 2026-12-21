"""Read-only finite-range reasoning using native signed Datalog on scoped slices."""

from datetime import datetime

from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.equality import EqualityScope, SameAs, canonicalize
from gestaltdb.reasoning.model import ReasoningLimitError, Variable
from gestaltdb.reasoning.signed import Denied, SignedProgram, SignedRule, evaluate_signed
from gestaltdb.reasoning.terms import Literal
from gestaltdb.reasoning.typed import Comparison, TypedAtom, TypedFact
from gestaltdb.reasoning.validation import Denial
from gestaltdb.temporal import TemporalInstant, as_temporal_instant

from ..core.extraction import ClaimFrame, ClaimPolarity
from ..core.graph import Properties
from ..core.limits import ReadUsage, UnsupportedReadError
from ..core.reasoning import (
    EqualityClass,
    EqualityPolicy,
    EqualitySupport,
    RangeAdmissionLimits,
    RangeConclusion,
    RangeEqualityReport,
    RangeObservation,
    RangeProofLeaf,
    RangeProofStep,
    RangeReasoningResult,
    ReasoningLimitExceeded,
    RuleLiteral,
    RuleVariable,
    SegmentEquality,
    SignedGroundFact,
)
from ..core.temporal import ValidInterval
from ..processing.ontology.models import OntologyStatus
from .mappings.equality import REVIEWED_LABEL, read_decision
from .range_reads import range_segments
from .readers import GestaltScopedReader
from .reasoning_support import CitationVerifier, native_limits_for, reasoning_gap

_KINDS = {
    "string": "text",
    "integer": "integer",
    "float": "float",
    "boolean": "boolean",
    "datetime": "instant",
}
_DATATYPES = {value: key for key, value in _KINDS.items()}


def _literal(kind, value) -> Literal:
    if kind == "datetime":
        value = as_temporal_instant(datetime.fromisoformat(value)).epoch_microseconds
    return Literal(_KINDS[kind], value)


def _term(value):
    if isinstance(value, RuleVariable):
        return Variable(value.variable)
    if isinstance(value, RuleLiteral):
        return _literal(value.kind, value.value)
    return value


def _atom(atom):
    return TypedAtom(atom.predicate, (_term(atom.subject), _term(atom.object)))


def _premise(atom):
    return Denied(_atom(atom)) if atom.denied else _atom(atom)


def _program(native, pack):
    rules = [
        SignedRule(rule.rule_id, tuple(map(_atom, rule.body)), _atom(rule.head))
        for rule in native.rules
    ]
    if pack is not None:
        rules.extend(
            SignedRule(
                f"rule-pack:{rule.rule_id}",
                tuple(map(_premise, rule.body)),
                _atom(rule.head),
                tuple(
                    Comparison(item.operator, _term(item.left), _term(item.right))
                    for item in rule.where
                ),
            )
            for rule in pack.rules
        )
    return SignedProgram(tuple(rules))


class _SourceProjection:
    def __init__(self, compiled, release, frame, max_inputs):
        self.schema = compiled.schema
        self.classes = set(self.schema.allowed_classes)
        self.predicates = {
            p.property_id
            for p in release.properties
            if p.status == OntologyStatus.ACTIVE and p.datatype is None
        }
        self.attributes = {item.property_id: item.datatype for item in self.schema.attribute_rules}
        self.frame = frame
        self.max_inputs = max_inputs

    def attribute_facts(self, record, owner, record_id, *, relation):
        attrs = Properties(record.properties.to_dict().get("attributes", {}))
        self.schema.check_attributes(attrs, owner=owner, relation=relation)
        for key, value in sorted(attrs.to_dict().items()):
            yield TypedFact(key, (record_id, _literal(self.attributes[key].kind, value)))

    def observations(self, segment):
        rows, entities = {}, set()
        incomplete = False

        def add(fact, record_id, record):
            key = (fact, record_id, record.version_id)
            if key not in rows and len(rows) >= self.max_inputs:
                raise ReasoningLimitExceeded("range projection exceeded max_input_facts")
            rows[key] = record

        for node in segment.entities:
            fields = node.properties.to_dict()
            kind = fields.get("class_id")
            if "Entity" not in node.labels or not isinstance(kind, str) or kind not in self.classes:
                continue
            if "review_decision_id" in fields and node.visibility.reviewed_at is None:
                incomplete = True
                continue
            entities.add(node.entity_id)
            # Unqualified entity class and attribute facts are world-state data.
            if self.frame.epistemic_world == "world":
                add(TypedFact(TYPE_PREDICATE, (node.entity_id, kind)), node.entity_id, node)
                for attribute in self.attribute_facts(node, kind, node.entity_id, relation=False):
                    add(attribute, node.entity_id, node)
        for edge in segment.relationships:
            if (
                edge.predicate_id not in self.predicates
                or not {edge.source_id, edge.target_id} <= entities
            ):
                continue
            fields = edge.properties.to_dict()
            if fields.get("epistemic_world", "world") != self.frame.epistemic_world:
                continue
            edge_frame = ClaimFrame(
                epistemic_world=fields.get("epistemic_world", "world"),
                holder_agent_id=fields.get("holder_agent_id"),
            )
            if (
                self.frame.holder_agent_id is not None
                and edge_frame.holder_agent_id != self.frame.holder_agent_id
            ):
                continue
            if "review_decision_id" in fields and edge.visibility.reviewed_at is None:
                incomplete = True
                continue
            polarity = ClaimPolarity(fields.get("polarity", "positive"))
            fact_type = Denial if polarity == ClaimPolarity.NEGATIVE else TypedFact
            add(
                fact_type(edge.predicate_id, (edge.source_id, edge.target_id)),
                edge.relationship_id,
                edge,
            )
            if polarity == ClaimPolarity.POSITIVE:
                for attribute in self.attribute_facts(
                    edge, edge.predicate_id, edge.relationship_id, relation=True
                ):
                    add(attribute, edge.relationship_id, edge)
        return rows, entities, incomplete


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


def _ground(fact) -> SignedGroundFact:
    def term(value):
        if not isinstance(value, Literal):
            return value
        scalar = (
            TemporalInstant(value.value).to_datetime().isoformat()
            if value.kind == "instant"
            else value.value
        )
        return RuleLiteral(kind=_DATATYPES[value.kind], value=scalar)

    subject, object_id = fact.values
    return SignedGroundFact(
        subject=term(subject),
        predicate=fact.predicate,
        object=term(object_id),
        polarity=ClaimPolarity.NEGATIVE if isinstance(fact, Denial) else ClaimPolarity.POSITIVE,
    )


def _leaf(fact, record_id, record, quotes):
    citations = tuple(
        quote for key in record.evidence_ids if (quote := quotes.quote(key)) is not None
    )
    gaps = (
        ()
        if citations and len(citations) == len(record.evidence_ids)
        else (
            reasoning_gap(
                "proof-quote-unverified", "A signed premise lacks complete byte-verified citations."
            ),
        )
    )
    return RangeProofLeaf(
        fact=_ground(fact), record_id=record_id, version_id=record.version_id, citations=citations
    ), gaps


def _explain(fact, result, valid, inputs, quotes, max_nodes):
    trace = result.explain(fact, max_nodes=max_nodes)
    gaps = (
        [reasoning_gap("proof-truncated", "The bounded native signed witness is incomplete.")]
        if trace.truncated
        else []
    )
    steps, leaves = [], []
    for witness in trace.nodes:
        if witness.rule_id is not None:
            steps.append(
                RangeProofStep(
                    conclusion=_ground(witness.fact),
                    rule_id=witness.rule_id,
                    premises=tuple(map(_ground, witness.premises)),
                )
            )
        elif witness.fact in inputs:
            record_id, record = inputs[witness.fact]
            leaf, missing = _leaf(witness.fact, record_id, record, quotes)
            leaves.append(leaf)
            gaps.extend(missing)
        else:
            gaps.append(
                reasoning_gap(
                    "proof-leaf-unavailable", "A native signed premise has no scoped record."
                )
            )
    return RangeConclusion(
        fact=_ground(fact), valid=valid, steps=tuple(steps), leaves=tuple(leaves), gaps=tuple(gaps)
    )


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
    observed = []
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
        by_fact = {}
        for (fact, record_id, _), record in rows.items():
            by_fact.setdefault(fact, (record_id, record))
    # Observed assertions always show the as-asserted endpoints and their exact records.
    for (fact, record_id, _), record in rows.items():
        if predicate is None or fact.predicate == predicate:
            if len(observed) >= remaining:
                raise ReasoningLimitExceeded("range evaluation exceeded max_results")
            support, gaps = _leaf(fact, record_id, record, quotes)
            observed.append(RangeObservation(valid=segment.valid, support=support, gaps=gaps))
    try:
        result = evaluate_signed(program, by_fact, limits=native_limits_for(limits))
    except ReasoningLimitError as exc:
        raise ReasoningLimitExceeded(str(exc)) from exc
    inferred = []
    for fact in result.facts:
        if fact in by_fact or (predicate is not None and fact.predicate != predicate):
            continue
        if len(observed) + len(inferred) >= remaining:
            raise ReasoningLimitExceeded("range evaluation exceeded max_results")
        inferred.append(
            _explain(fact, result, segment.valid, by_fact, quotes, limits.max_witness_nodes)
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
    program = _program(compiled.native.program, pack)
    projection = _SourceProjection(compiled, policy.release, frame, limits.max_input_facts)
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
