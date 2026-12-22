"""Native modal evaluation over a finite projection of admitted event records."""

from dataclasses import dataclass

from gestaltdb.epistemic import Claim
from gestaltdb.modal import (
    ACCESSIBILITY_PREDICATES,
    AccessibilityKind,
    ModalEvaluationLimitError,
    evaluate_modal,
)
from gestaltdb.temporal import as_temporal_instant

from ..core.context import ContextRequest, ResultStatus
from ..core.extraction import ClaimFrame, ClaimPolarity
from ..core.limits import ReadUsage, UnsupportedReadError
from ..core.reasoning import (
    AccessibilitySupport,
    EpistemicQuery,
    EpistemicResult,
    ProofLeaf,
    ReasoningLimitExceeded,
    SignedSupport,
)
from ..processing.ontology.models import OntologyStatus
from .mappings.accessibility import read_accessibility
from .readers import GestaltScopedReader
from .reasoning_support import CitationVerifier, reasoning_gap


@dataclass(frozen=True)
class _ClaimVersion:
    claim: Claim
    version_id: str
    logical_id: str
    valid: object
    system_time: object


class _AdmittedModalSource:
    """Read-only claim source: no database handle or callable live lookup."""

    def __init__(self, snapshot, versions):
        self.valid_time = as_temporal_instant(snapshot.point.valid_time)
        self.commit_horizon = snapshot.commit_horizon
        self._versions = tuple(sorted(versions, key=lambda item: item.version_id))

    def iter_claims_as_of(self, **criteria):
        for version in self._versions:
            if all(
                value is None or getattr(version.claim, key) == value
                for key, value in criteria.items()
            ):
                yield version


def _project(reader, context, query, limit):
    fact = query.fact
    versions, facts, links = [], {}, {}
    missing_time = False
    for edge in context.relationships:
        if (edge.source_id, edge.predicate_id, edge.target_id) != (
            fact.subject,
            fact.predicate,
            fact.object,
        ):
            continue
        fields = edge.properties.to_dict()
        frame = ClaimFrame(
            epistemic_world=fields.get("epistemic_world", "world"),
            holder_agent_id=fields.get("holder_agent_id"),
        )
        if query.operator is None and frame.epistemic_world != query.world:
            continue
        holder = _holder_filter(query)
        if holder is not None and frame.holder_agent_id != holder:
            continue
        if "review_decision_id" in fields and edge.visibility.reviewed_at is None:
            missing_time = True
            continue
        polarity = ClaimPolarity(fields.get("polarity", "positive"))
        native = reader._reasoning_version(edge)
        claim = Claim(
            fact.subject,
            fact.predicate,
            fact.object,
            polarity.value,
            agent=_holder(frame.holder_agent_id)
            if frame.holder_agent_id
            else "source:" + edge.visibility.source_instance,
            source=edge.visibility.source_instance,
            world=frame.epistemic_world,
        )
        versions.append(
            _ClaimVersion(
                claim, edge.version_id, edge.relationship_id, native.valid, native.system_time
            )
        )
        facts[edge.version_id] = (edge, frame, polarity)
    if query.operator is not None:
        kind = {"BELIEVES": "belief", "KNOWS": "knowledge"}.get(query.operator, "modal")
        for record in context.entities:
            if record.labels != ("WorldAccessibility",):
                continue
            link = read_accessibility(record)
            if (link.from_world, link.kind, link.agent) != (query.world, kind, query.agent):
                continue
            native = reader._reasoning_version(record)
            claim = Claim(
                link.from_world,
                ACCESSIBILITY_PREDICATES[AccessibilityKind(link.kind)],
                link.to_world,
                "positive",
                agent=_holder(link.agent),
                source=record.visibility.source_instance,
                world=link.from_world,
            )
            versions.append(
                _ClaimVersion(
                    claim, record.version_id, record.entity_id, native.valid, native.system_time
                )
            )
            links[record.version_id] = AccessibilitySupport(
                link=link, record_id=record.entity_id, version_id=record.version_id
            )
    if len(versions) > limit:
        raise ReasoningLimitExceeded("epistemic evaluation exceeded max_input_facts")
    return versions, facts, links, missing_time


def _holder(value: str) -> str:
    return "holder:" + value


def _holder_filter(query: EpistemicQuery) -> str | None:
    if query.operator in ("BELIEVES", "KNOWS"):
        return query.agent
    return query.holder_agent_id


def _expression(query):
    atom = query.fact.model_dump(exclude={"schema_version"})
    holder = _holder_filter(query)
    if holder is not None:
        atom["agent"] = _holder(holder)
    return (
        atom
        if query.operator is None
        else {
            "operator": query.operator,
            "agent": _holder(query.agent),
            "formula": atom,
        }
    )


def _used_versions(explanation):
    stack = [explanation["evaluation"]]
    observed, accessibility = set(), set()
    while stack:
        node = stack.pop()
        observed.update(item["versionId"] for item in node.get("evidence", ()))
        accessibility.update(item["versionId"] for item in node.get("accessibility", ()))
        stack.extend(node.get("children", ()))
    return observed, accessibility


def evaluate_epistemic(reader, ontology, scope, frozen_reads, limits, query: EpistemicQuery):
    if not isinstance(reader, GestaltScopedReader):
        raise UnsupportedReadError(
            "epistemic evaluation requires a reader with audited version times"
        )
    query = EpistemicQuery.model_validate(query.model_dump(mode="json"))
    policy = ontology.select_pinned(reader=reader)
    if (
        policy.context.request.scope != scope
        or policy.activation_id != scope.snapshot.ontology_release
    ):
        raise ValueError("reasoning ontology differs from the pinned scope or activation")
    properties = {
        p.property_id
        for p in policy.release.properties
        if p.status == OntologyStatus.ACTIVE and p.datatype is None
    }
    if query.fact.predicate not in properties:
        raise ValueError("epistemic query requires a declared object predicate")
    request = ContextRequest(subject_id="reasoning:epistemic", scope=scope)
    context = reader.read(request)
    if context.request != request:
        raise ValueError("reasoning reader returned a different scope or selection")
    policy.context.usage.add(context.usage).check(scope.limits)
    fields = dict(snapshot=scope.snapshot, scope_fingerprint=scope.fingerprint, query=query)
    if context.status != ResultStatus.COMPLETE or context.gaps:
        gaps = context.gaps or (
            reasoning_gap(
                "reasoning-input-incomplete", "No modal evaluation over an incomplete context."
            ),
        )
        return EpistemicResult(**fields, gaps=gaps)
    versions, facts, links, missing_time = _project(reader, context, query, limits.max_input_facts)
    if missing_time:
        return EpistemicResult(
            **fields,
            gaps=(
                reasoning_gap("review-clock-unavailable", "A legacy claim lacks its review clock."),
            ),
        )
    try:
        result = evaluate_modal(
            _AdmittedModalSource(scope.snapshot, versions),
            _expression(query),
            world=query.world,
            max_depth=1,
            max_states=limits.max_modal_states,
        )
    except ModalEvaluationLimitError as exc:
        raise ReasoningLimitExceeded(str(exc)) from exc
    observed, traversed = _used_versions(result.explanation)
    if len(observed) + len(traversed) > limits.max_results:
        raise ReasoningLimitExceeded("epistemic evaluation exceeded max_results")
    quotes = CitationVerifier(context.evidence, frozen_reads, limits.max_source_bytes)
    supports, gaps = [], []
    for vid in sorted(observed):
        edge, frame, polarity = facts[vid]
        citations = tuple(
            quote for key in edge.evidence_ids if (quote := quotes.quote(key)) is not None
        )
        if not citations or len(citations) != len(edge.evidence_ids):
            gaps.append(
                reasoning_gap(
                    "proof-quote-unverified", "A claim lacks complete byte-verified citations."
                )
            )
        supports.append(
            SignedSupport(
                world=frame.epistemic_world,
                holder_agent_id=frame.holder_agent_id,
                polarity=polarity,
                leaf=ProofLeaf(
                    fact=query.fact,
                    record_id=edge.relationship_id,
                    version_id=vid,
                    citations=citations,
                ),
            )
        )
    outcome = EpistemicResult(
        **fields,
        status=result.status.value,
        supports=tuple(supports),
        accessibility=tuple(links[vid] for vid in sorted(traversed)),
        gaps=tuple(gaps),
    )
    ReadUsage(
        results=len(observed) + len(traversed),
        output_bytes=len(outcome.model_dump_json().encode("utf-8")),
    ).check(scope.limits)
    return outcome
