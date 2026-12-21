"""Synirmos's positive point-reasoning adapter; never accesses a live GraphDB."""

from collections.abc import Mapping

from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.engine import DatalogEngine
from gestaltdb.reasoning.equality import EqualityScope, SameAs, canonicalize
from gestaltdb.reasoning.model import (
    Atom,
    Fact,
    Program,
    ReasoningLimitError,
    ReasoningLimits,
    Rule,
    Variable,
)
from gestaltdb.reasoning.protocols import Evidence
from gestaltdb.reasoning.typed import TypedFact

from ..core.context import ContextRequest, EvidenceRecord, ResultStatus
from ..core.contracts import contract_id
from ..core.documents import ContentMismatchError
from ..core.extraction import ClaimPolarity
from ..core.graph import ApprovalStatus
from ..core.limits import ReadUsage
from ..core.models import CoverageGap, CoverageStatus
from ..core.ports.knowledge import KnowledgeReader
from ..core.reasoning import (
    EpistemicQuery,
    EpistemicResult,
    EqualityClass,
    EqualityPolicy,
    EqualityReport,
    EqualitySupport,
    GroundFact,
    IdentityPolicy,
    IdentityResolutionReport,
    InferredFact,
    PointReasoningLimits,
    PointReasoningResult,
    ProofLeaf,
    ProofStep,
    QuoteCitation,
    RangeAdmissionLimits,
    RangeReasoningResult,
    ReasoningLimitExceeded,
    RuleVariable,
)
from ..core.temporal import ValidInterval
from ..processing.ontology.context import OntologyContextProvider
from ..processing.ontology.models import OntologyStatus
from ..processing.ontology.native import NativeOntologyCompiler
from .mappings.equality import REVIEWED_LABEL, read_decision
from .mappings.rule_pack import load_pinned_rule_pack


def _gap(code: str, message: str) -> CoverageGap:
    return CoverageGap(
        code=code, source="reasoning:point", status=CoverageStatus.PARTIAL, message=message
    )


def _ground(fact: Fact) -> GroundFact:
    return GroundFact(subject=fact.subject, predicate=fact.predicate, object=fact.object)


def _native_program(ontology_program: Program, pack) -> Program:
    if pack is None:
        return ontology_program
    if any(rule.needs_typed_reasoning for rule in pack.rules):
        raise ValueError("signed or typed RulePacks require evaluate_range()")

    def term(value):
        return Variable(value.variable) if isinstance(value, RuleVariable) else value

    def atom(value):
        return Atom(term(value.subject), value.predicate, term(value.object))

    rules = tuple(
        Rule(f"rule-pack:{rule.rule_id}", tuple(map(atom, rule.body)), atom(rule.head))
        for rule in pack.rules
    )
    return Program((*ontology_program.rules, *rules))


def _native_limits(limits: PointReasoningLimits) -> ReasoningLimits:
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


def _project(context, release):
    classes = {c.class_id for c in release.classes if c.status == OntologyStatus.ACTIVE}
    predicates = {
        p.property_id
        for p in release.properties
        if p.status == OntologyStatus.ACTIVE and p.datatype is None
    }
    leaves, missing_time = {}, False
    entity_ids = set()
    for record in context.entities:
        fields = record.properties.to_dict()
        class_id = fields.get("class_id")
        if (
            "Entity" not in record.labels
            or not isinstance(class_id, str)
            or class_id not in classes
        ):
            continue
        if "review_decision_id" in fields and record.visibility.reviewed_at is None:
            missing_time = True
            continue
        entity_ids.add(record.entity_id)
        evidence = Evidence(
            Fact(record.entity_id, TYPE_PREDICATE, class_id),
            contract_id("proof-leaf", "node", record.entity_id, record.version_id),
        )
        leaves[evidence.reference_id] = (evidence, record, record.entity_id)
    for edge in context.relationships:
        if edge.predicate_id not in predicates:
            continue
        fields = edge.properties.to_dict()
        if (
            fields.get("polarity", ClaimPolarity.POSITIVE) != ClaimPolarity.POSITIVE
            or fields.get("epistemic_world", "world") != "world"
            or fields.get("holder_agent_id") is not None
        ):
            continue
        if "review_decision_id" in fields and edge.visibility.reviewed_at is None:
            missing_time = True
            continue
        if edge.source_id not in entity_ids or edge.target_id not in entity_ids:
            continue
        evidence = Evidence(
            Fact(edge.source_id, edge.predicate_id, edge.target_id),
            contract_id("proof-leaf", "edge", edge.relationship_id, edge.version_id),
        )
        leaves[evidence.reference_id] = (evidence, edge, edge.relationship_id)
    return leaves, missing_time


def _canonical(mapping, fact: Fact) -> Fact:
    """Apply the reviewed representative; ontology class names are never individuals."""
    if fact.predicate == TYPE_PREDICATE:
        return Fact(mapping.representative(fact.subject), fact.predicate, fact.object)
    return Fact(
        mapping.representative(fact.subject),
        fact.predicate,
        mapping.representative(fact.object),
    )


def _individuals(inputs) -> set[str]:
    return {
        evidence.fact.subject
        for evidence, _, _ in inputs.values()
        if evidence.fact.predicate == TYPE_PREDICATE
    }


def _equality(context, inputs, policy: EqualityPolicy, scope, limits):
    """Apply approved reviewed links over admitted individuals at this exact pin."""
    admitted, supports, gaps = _individuals(inputs), [], []
    for record in context.entities:
        if record.labels != (REVIEWED_LABEL,):
            continue
        decision = read_decision(record)
        if (
            not {decision.left_id, decision.right_id} <= admitted
            or decision.left_id == decision.right_id
        ):
            gaps.append(
                _gap(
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
        raise ReasoningLimitExceeded("equality evaluation exceeded max_links")
    views = tuple(
        TypedFact(evidence.fact.predicate, (evidence.fact.subject, evidence.fact.object))
        for evidence, _, _ in inputs.values()
        if evidence.fact.predicate != TYPE_PREDICATE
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
        raise ReasoningLimitExceeded("equality evaluation exceeded max_classes")
    rewritten = {
        reference: (
            Evidence(_canonical(mapping, evidence.fact), evidence.reference_id),
            record,
            record_id,
        )
        for reference, (evidence, record, record_id) in inputs.items()
    }
    report = EqualityReport(
        snapshot=scope.snapshot,
        scope_fingerprint=scope.fingerprint,
        digest=mapping.digest,
        supports=tuple(sorted(supports, key=lambda item: (item.record_id, item.version_id))),
        classes=classes,
        gaps=tuple(gaps),
    )
    return rewritten, report


class _Quotes:
    def __init__(self, evidence, frozen_reads, max_source_bytes):
        self.evidence = {item.evidence_id: item for item in evidence}
        self.frozen_reads = frozen_reads
        self.remaining = max_source_bytes
        self.verified = {}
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


def _explain(fact, witness, inputs, quotes):
    steps, leaves, gaps = [], [], []
    if witness.truncated:
        gaps.append(_gap("proof-truncated", "The bounded native witness trace is incomplete."))
    for node in witness.nodes:
        if node.rule is not None:
            steps.append(
                ProofStep(
                    conclusion=_ground(node.fact),
                    rule_id=node.rule.rule_id,
                    premises=tuple(_ground(premise) for premise in node.premises),
                )
            )
            continue
        if len(node.evidence) != 1 or node.evidence[0] not in inputs:
            gaps.append(
                _gap("proof-leaf-unavailable", "A native leaf has no scoped record reference.")
            )
            continue
        _, record, record_id = inputs[node.evidence[0]]
        citations = tuple(
            quote for key in record.evidence_ids if (quote := quotes.quote(key)) is not None
        )
        if not citations or len(citations) != len(record.evidence_ids):
            gaps.append(
                _gap(
                    "proof-quote-unverified", "A proof leaf lacks complete byte-verified citations."
                )
            )
        leaves.append(
            ProofLeaf(
                fact=_ground(node.fact),
                record_id=record_id,
                version_id=record.version_id,
                citations=citations,
            )
        )
    return InferredFact(
        fact=_ground(fact), steps=tuple(steps), leaves=tuple(leaves), gaps=tuple(gaps)
    )


class GestaltPointReasoningSession:
    """Borrow a scoped reader; the caller owns the read session and frozen bytes."""

    def __init__(
        self,
        reader: KnowledgeReader,
        ontology: OntologyContextProvider,
        *,
        frozen_reads: Mapping[str, bytes],
        limits: PointReasoningLimits | None = None,
    ):
        self._reader, self._ontology = reader, ontology
        self._frozen_reads, self._limits = dict(frozen_reads), limits or PointReasoningLimits()
        self._compiler = NativeOntologyCompiler()
        self._program_context = None
        self._scope = reader.scope
        if (
            self._scope.approvals != (ApprovalStatus.APPROVED,)
            or self._scope.snapshot.ontology_release is None
        ):
            raise ValueError(
                "point reasoning requires approved-only scope with an exact ontology pin"
            )

    def _pinned_program_context(self):
        # One immutable pin per session: after the first authenticated load the
        # policy, fresh recompilation and rule pack are stable for this reader.
        if self._program_context is not None:
            return self._program_context
        scope = self._scope
        policy = self._ontology.select_pinned(reader=self._reader)
        if (
            policy.context.request.scope != scope
            or policy.activation_id != scope.snapshot.ontology_release
        ):
            raise ValueError("reasoning ontology differs from the pinned scope or activation")
        compiled = self._compiler.compile(policy.release)
        if compiled.binding != policy.compilation:
            raise ValueError("reasoning compiler does not match the authenticated policy")
        pack, pack_usage = load_pinned_rule_pack(self._reader)
        usage = policy.context.usage
        self._program_context = (
            policy,
            compiled,
            pack,
            usage if pack_usage is None else usage.add(pack_usage),
        )
        return self._program_context

    def evaluate(
        self, *, predicate: str | None = None, equality: EqualityPolicy | None = None
    ) -> PointReasoningResult:
        if predicate is not None and (not isinstance(predicate, str) or not predicate.strip()):
            raise ValueError("predicate must be absent or a nonblank string")
        scope = self._scope
        policy, compiled, pack, usage = self._pinned_program_context()
        program = _native_program(compiled.native.program, pack)
        result_fields = dict(
            snapshot=scope.snapshot,
            scope_fingerprint=scope.fingerprint,
            ontology_activation=policy.activation_id,
            native_revision=compiled.binding.native_revision,
            rule_pack_fingerprint=None if pack is None else pack.fingerprint,
            program_digest=program.digest,
            equality=None,
        )
        request = ContextRequest(subject_id="reasoning:point", scope=scope)
        context = self._reader.read(request)
        if context.request != request:
            raise ValueError("reasoning reader returned a different scope or selection")
        usage.add(context.usage).check(scope.limits)
        if context.status != ResultStatus.COMPLETE or context.gaps:
            gaps = context.gaps or (
                _gap(
                    "reasoning-input-incomplete", "No closure evaluated over an incomplete context."
                ),
            )
            outcome = PointReasoningResult(**result_fields, gaps=gaps)
        else:
            inputs, missing_time = _project(context, policy.release)
            if equality is not None:
                inputs, result_fields["equality"] = _equality(
                    context, inputs, equality, scope, self._limits
                )
            outcome = self._evaluate_inputs(
                predicate, result_fields, context, program, inputs, missing_time
            )
        ReadUsage(
            results=len(outcome.observed) + len(outcome.inferred),
            output_bytes=len(outcome.model_dump_json().encode("utf-8")),
        ).check(scope.limits)
        return outcome

    def evaluate_epistemic(self, query: EpistemicQuery) -> EpistemicResult:
        from .epistemic_reasoning import evaluate_epistemic

        return evaluate_epistemic(
            self._reader, self._ontology, self._scope, self._frozen_reads, self._limits, query
        )

    def evaluate_range(
        self,
        *,
        window: ValidInterval | None = None,
        predicate: str | None = None,
        world: str = "world",
        holder_agent_id: str | None = None,
        admission: RangeAdmissionLimits | None = None,
        equality: EqualityPolicy | None = None,
    ) -> RangeReasoningResult:
        from .range_reasoning import evaluate_range

        return evaluate_range(
            self,
            window=window,
            predicate=predicate,
            world=world,
            holder_agent_id=holder_agent_id,
            admission=admission,
            equality=equality,
        )

    def resolve_identity(self, policy: IdentityPolicy | None = None) -> IdentityResolutionReport:
        from .identity_resolution import resolve_identity

        return resolve_identity(self, policy=policy or IdentityPolicy())

    def _evaluate_inputs(self, predicate, result_fields, context, program, inputs, missing_time):
        limits = self._limits
        native_limits = _native_limits(limits)
        facts = tuple(value[0] for value in inputs.values())
        try:
            result = DatalogEngine().evaluate(
                program, facts, limits=native_limits, collect_proofs=True
            )
        except ReasoningLimitError as exc:
            raise ReasoningLimitExceeded(str(exc)) from exc
        selected = tuple(
            fact for fact in result.facts if predicate is None or fact.predicate == predicate
        )
        if len(selected) > limits.max_results:
            raise ReasoningLimitExceeded(
                "point reasoning exceeded max_results; use a predicate or a narrower scope"
            )
        observed = {item.fact for item in facts}
        quotes = _Quotes(context.evidence, self._frozen_reads, limits.max_source_bytes)
        gaps = (
            (
                _gap(
                    "review-clock-unavailable",
                    "Legacy reviewed inputs without a recorded decision time were not used.",
                ),
            )
            if missing_time
            else ()
        ) + (result_fields["equality"].gaps if result_fields["equality"] else ())
        return PointReasoningResult(
            **result_fields,
            gaps=gaps,
            observed=tuple(_ground(fact) for fact in selected if fact in observed),
            inferred=tuple(
                _explain(
                    fact, result.explain(fact, max_nodes=limits.max_witness_nodes), inputs, quotes
                )
                for fact in selected
                if fact not in observed
            ),
        )
