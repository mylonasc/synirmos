"""Report-only identity candidates from ontology declarations over one pinned scope.

Declared functional/inverse-functional properties and class key groups are
review *signals*: native ``resolve`` runs with ``infer=False`` and this module
reports cited candidates only. Nothing here rewrites stored records; joining
entities still requires a reviewed ``ReviewedEqualityMerge`` decision.
"""

from collections.abc import Mapping

from gestaltdb.ontology import TYPE_PREDICATE
from gestaltdb.reasoning.equality import EqualityScope
from gestaltdb.reasoning.identity import (
    FunctionalProperty,
    HasKey,
    InverseFunctionalProperty,
    resolve,
)
from gestaltdb.reasoning.model import ReasoningLimitError
from gestaltdb.reasoning.typed import TypedFact

from ..core.context import ContextRequest, ResultStatus
from ..core.limits import ReadUsage
from ..core.models import CoverageGap, CoverageStatus
from ..core.reasoning import (
    IdentityCandidate,
    IdentityDeclarationKind,
    IdentityDeclarationSignal,
    IdentityPolicy,
    IdentityPremise,
    IdentityResolutionReport,
    ReasoningLimitExceeded,
)
from ..processing.ontology.models import OntologyStatus
from .point_reasoning import _project

_SOURCE = "identity:resolve"


def _gap(code: str, message: str) -> CoverageGap:
    return CoverageGap(code=code, source=_SOURCE, status=CoverageStatus.PARTIAL, message=message)


def _declarations(release) -> tuple[list[IdentityDeclarationSignal], list[object]]:
    signals, native = [], []
    for prop in release.properties:
        if prop.status != OntologyStatus.ACTIVE or prop.datatype is not None:
            continue
        if prop.identity is None:
            continue
        if prop.identity.functional:
            signals.append(
                IdentityDeclarationSignal(
                    kind=IdentityDeclarationKind.FUNCTIONAL, source_id=prop.property_id
                )
            )
            native.append(FunctionalProperty(prop.property_id))
        if prop.identity.inverse_functional:
            signals.append(
                IdentityDeclarationSignal(
                    kind=IdentityDeclarationKind.INVERSE_FUNCTIONAL, source_id=prop.property_id
                )
            )
            native.append(InverseFunctionalProperty(prop.property_id))
    for cls in release.classes:
        if cls.status != OntologyStatus.ACTIVE:
            continue
        for key in cls.keys:
            signals.append(
                IdentityDeclarationSignal(
                    kind=IdentityDeclarationKind.HAS_KEY,
                    source_id=cls.class_id,
                    properties=tuple(sorted(key.properties)),
                )
            )
            native.append(HasKey(cls.class_id, key.properties, membership=TYPE_PREDICATE))
    return signals, native


def _signal_key(declaration) -> tuple[IdentityDeclarationKind, str, tuple[str, ...]]:
    if isinstance(declaration, HasKey):
        return IdentityDeclarationKind.HAS_KEY, declaration.class_name, declaration.properties
    kind = (
        IdentityDeclarationKind.INVERSE_FUNCTIONAL
        if isinstance(declaration, InverseFunctionalProperty)
        else IdentityDeclarationKind.FUNCTIONAL
    )
    return kind, declaration.property, ()


def resolve_identity(session, *, policy: IdentityPolicy) -> IdentityResolutionReport:
    """Scan declared identity signals at the session's exact pin; report only."""

    reader, scope, limits = session._reader, session._scope, session._limits
    ontology, _, _, usage = session._pinned_program_context()
    fields = dict(
        snapshot=scope.snapshot,
        scope_fingerprint=scope.fingerprint,
        ontology_activation=ontology.activation_id,
    )
    request = ContextRequest(subject_id=_SOURCE, scope=scope)
    context = reader.read(request)
    if context.request != request:
        raise ValueError("identity reader returned a different scope or selection")
    usage.add(context.usage).check(scope.limits)
    if context.status != ResultStatus.COMPLETE or context.gaps:
        gaps = context.gaps or (
            _gap("identity-input-incomplete", "The scoped context is incomplete."),
        )
        return IdentityResolutionReport(**fields, gaps=gaps)

    signals, native = _declarations(ontology.release)
    inputs, missing_time = _project(context, ontology.release)
    gaps = (
        [_gap("review-clock-unavailable", "A projected input lacks its review clock.")]
        if missing_time
        else []
    )
    cites: dict[TypedFact, tuple[str, str]] = {}
    for _, (evidence, record, record_id) in sorted(
        inputs.items(), key=lambda item: (item[1][2], item[1][1].version_id)
    ):
        fact = TypedFact(evidence.fact.predicate, (evidence.fact.subject, evidence.fact.object))
        cites.setdefault(fact, (record_id, record.version_id))
    if not native:
        return IdentityResolutionReport(
            **fields,
            declarations=tuple(signals),
            candidates=(),
            gaps=tuple(gaps),
        )
    try:
        resolution = resolve(
            tuple(cites),
            native,
            scope=EqualityScope(scope_id=scope.fingerprint),
            infer=False,
            max_work=policy.max_work,
            max_entities=limits.max_input_facts,
        )
    except ReasoningLimitError as exc:
        raise ReasoningLimitExceeded(str(exc)) from exc
    by_declaration: Mapping[tuple, IdentityDeclarationSignal] = {
        _signal_key(declaration): signal
        for declaration, signal in zip(native, signals, strict=True)
    }
    candidates = []
    for match in resolution.matches:
        if len(candidates) >= policy.max_matches:
            raise ReasoningLimitExceeded("identity resolution exceeded max_matches")
        premises = []
        for fact in match.premises:
            cite = cites.get(fact)
            if cite is None:
                gaps.append(
                    _gap(
                        "identity-premise-unresolved",
                        "A candidate premise has no scoped record citation.",
                    )
                )
                continue
            premises.append(
                IdentityPremise(
                    subject=fact.values[0],
                    predicate=fact.predicate,
                    object=fact.values[1],
                    record_id=cite[0],
                    version_id=cite[1],
                )
            )
        candidates.append(
            IdentityCandidate(
                left_id=match.link.left,
                right_id=match.link.right,
                declaration=by_declaration[_signal_key(match.declaration)],
                premises=tuple(premises),
            )
        )
    outcome = IdentityResolutionReport(
        **fields,
        declarations=tuple(signals),
        candidates=tuple(
            sorted(
                candidates,
                key=lambda item: (item.left_id, item.right_id, item.declaration.source_id),
            )
        ),
        gaps=tuple(gaps),
    )
    ReadUsage(
        results=len(outcome.candidates),
        output_bytes=len(outcome.model_dump_json().encode("utf-8")),
    ).check(scope.limits)
    return outcome
