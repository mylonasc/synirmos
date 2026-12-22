"""Typed, explicitly signed projection and cited evaluation for points and slices."""

from datetime import datetime

from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.model import ReasoningLimitError, Variable
from gestaltdb.reasoning.signed import Denied, SignedProgram, SignedRule, evaluate_signed
from gestaltdb.reasoning.terms import Literal
from gestaltdb.reasoning.typed import Comparison, TypedAtom, TypedFact
from gestaltdb.reasoning.validation import Denial
from gestaltdb.temporal import TemporalInstant, as_temporal_instant

from ..core.context import ContextRequest, ResultStatus
from ..core.extraction import ClaimFrame, ClaimPolarity
from ..core.graph import Properties
from ..core.limits import ReadUsage
from ..core.reasoning import (
    RangeConclusion,
    RangeObservation,
    RangeProofLeaf,
    RangeProofStep,
    ReasoningLimitExceeded,
    RuleLiteral,
    RuleVariable,
    SignedConclusion,
    SignedGroundFact,
    SignedObservation,
    SignedPointResult,
)
from ..processing.ontology.models import OntologyStatus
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


def signed_program(native, pack):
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


class SignedProjection:
    def __init__(self, compiled, release, frame, max_inputs):
        self.schema = compiled.schema
        self.compiled = compiled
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
                raise ReasoningLimitExceeded("signed projection exceeded max_input_facts")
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
        self.compiled.require_individuals(entities)
        return rows, entities, incomplete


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
    fields = dict(fact=_ground(fact), steps=tuple(steps), leaves=tuple(leaves), gaps=tuple(gaps))
    return SignedConclusion(**fields) if valid is None else RangeConclusion(valid=valid, **fields)


def derive_signed(rows, by_fact, program, predicate, quotes, limits, remaining, *, valid=None):
    observed = []
    # Observed assertions always show the as-asserted endpoints and their exact records.
    for (fact, record_id, _), record in rows.items():
        if predicate is None or fact.predicate == predicate:
            if len(observed) >= remaining:
                raise ReasoningLimitExceeded("signed evaluation exceeded max_results")
            support, gaps = _leaf(fact, record_id, record, quotes)
            observed.append(
                SignedObservation(support=support, gaps=gaps)
                if valid is None
                else RangeObservation(valid=valid, support=support, gaps=gaps)
            )
    try:
        result = evaluate_signed(program, by_fact, limits=native_limits_for(limits))
    except ReasoningLimitError as exc:
        raise ReasoningLimitExceeded(str(exc)) from exc
    inferred = []
    for fact in result.facts:
        if fact in by_fact or (predicate is not None and fact.predicate != predicate):
            continue
        if len(observed) + len(inferred) >= remaining:
            raise ReasoningLimitExceeded("signed evaluation exceeded max_results")
        inferred.append(_explain(fact, result, valid, by_fact, quotes, limits.max_witness_nodes))
    return observed, inferred


def evaluate_signed_point(
    *, reader, pinned_program, limits, frozen_reads, predicate, world, holder_agent_id
):
    """Evaluate one approved read without inventing an interval around the pin."""
    if predicate is not None and (not isinstance(predicate, str) or not predicate.strip()):
        raise ValueError("predicate must be absent or a nonblank string")
    frame = ClaimFrame(epistemic_world=world, holder_agent_id=holder_agent_id)
    scope = reader.scope
    policy, compiled, pack, usage = pinned_program()
    program = signed_program(compiled.native.program, pack)
    request = ContextRequest(subject_id="reasoning:signed-point", scope=scope)
    context = reader.read(request)
    if context.request != request:
        raise ValueError("reasoning reader returned a different scope or selection")
    usage.add(context.usage).check(scope.limits)
    observed, inferred, gaps = (), (), context.gaps
    if context.status != ResultStatus.COMPLETE or gaps:
        gaps = gaps or (
            reasoning_gap(
                "reasoning-input-incomplete", "No closure evaluated over an incomplete context."
            ),
        )
    else:
        projection = SignedProjection(compiled, policy.release, frame, limits.max_input_facts)
        rows, _, incomplete = projection.observations(context)
        if incomplete:
            gaps = (
                reasoning_gap("review-clock-unavailable", "A legacy input lacks its review clock."),
            )
        else:
            quotes = CitationVerifier(context.evidence, frozen_reads, limits.max_source_bytes)
            observed, inferred = derive_signed(
                rows, representatives(rows), program, predicate, quotes, limits, limits.max_results
            )
    outcome = SignedPointResult(
        snapshot=scope.snapshot,
        scope_fingerprint=scope.fingerprint,
        world=world,
        holder_agent_id=holder_agent_id,
        ontology_activation=policy.activation_id,
        rule_pack_fingerprint=None if pack is None else pack.fingerprint,
        program_digest=program.digest,
        observed=tuple(observed),
        inferred=tuple(inferred),
        gaps=gaps,
    )
    ReadUsage(
        results=len(observed) + len(inferred),
        output_bytes=len(outcome.model_dump_json().encode("utf-8")),
    ).check(scope.limits)
    return outcome


def representatives(rows):
    """Choose one witness per fact while retaining all observed supports in rows."""
    by_fact = {}
    for (fact, record_id, _), record in rows.items():
        by_fact.setdefault(fact, (record_id, record))
    return by_fact
