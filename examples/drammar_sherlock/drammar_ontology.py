"""Drammar narrative ontology and versioned RulePacks authored purely in Synirmos 0.6.1.

Zero direct ``gestaltdb`` imports: every ontology axiom (subclass, subproperty,
singleton domain/range, transitivity, symmetry, inverse, property chain, and
typed datatype attributes) is declared natively in ``OntologyRegistry`` /
``OntologyDocument``, compiled by ``NativeOntologyCompiler``, and persisted as
an immutable v4 bundle. Domain narrative and spatio-temporal alibi rules are
authored as versioned ``RulePack`` artifacts and evaluated through Synirmos's
scoped ``ReasoningSession``.
"""

from __future__ import annotations

from datetime import datetime

from synirmos.core.attributes import DatatypeProperty
from synirmos.core.reasoning import (
    HornRule,
    RuleAtom,
    RuleComparison,
    RulePack,
    RuleVariable,
)
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import (
    OntologyClass,
    OntologyProperty,
    OntologyRelease,
    PropertyChainDeclaration,
    PropertyEntailment,
)
from synirmos.processing.ontology.native import CompiledRelease, NativeOntologyCompiler
from synirmos.processing.ontology.registry import OntologyRegistry

DRAMMAR_VERSION = "drammar-sherlock-v2"
DRAMMAR_BASE_IRI = "urn:synirmos:drammar:"

# Core Drammar classes adapted to Synirmos's `onto:` identifier convention.
# References Lombardo, Damiano & Pizzo's Drammar ontology:
# DramaEntity -> {DramaEndurant, DramaPerdurant, MentalState, Plan}.
DRAMMAR_CLASSES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "onto:drama_entity",
        "DramaEntity",
        "Top-level narrative element in the Drammar ontology.",
        (),
    ),
    (
        "onto:drama_endurant",
        "DramaEndurant",
        "Persistent participant, object, or setting across narrative time.",
        ("onto:drama_entity",),
    ),
    (
        "onto:agent",
        "Agent",
        "Intentional character capable of holding mental states and executing plans.",
        ("onto:drama_endurant",),
    ),
    (
        "onto:investigator",
        "Investigator",
        "Detective or investigative ally seeking to reconstruct hidden plans and truth.",
        ("onto:agent",),
    ),
    (
        "onto:suspect",
        "Suspect",
        "Character suspected of pursuing a covert or harmful dramatic plan.",
        ("onto:agent",),
    ),
    (
        "onto:victim",
        "Victim",
        "Character targeted by another agent's hostile plan or action.",
        ("onto:agent",),
    ),
    (
        "onto:conflicted_ally",
        "ConflictedAlly",
        "Agent torn between loyalty or coercion and an endangered moral value.",
        ("onto:agent",),
    ),
    (
        "onto:drama_object",
        "DramaObject",
        "Non-intentional physical or institutional entity participating in a drama.",
        ("onto:drama_endurant",),
    ),
    (
        "onto:physical_clue",
        "PhysicalClue",
        "Tangible artifact, trace, or instrument serving as narrative evidence or means.",
        ("onto:drama_object",),
    ),
    (
        "onto:estate_asset",
        "EstateAsset",
        "Inheritable property or title motivating succession plans.",
        ("onto:drama_object",),
    ),
    (
        "onto:location",
        "Location",
        "Spatial setting where units unfold or agents are physically present.",
        ("onto:drama_endurant",),
    ),
    (
        "onto:drama_perdurant",
        "DramaPerdurant",
        "Temporally extended narrative occurrence, action, unit, or world state.",
        ("onto:drama_entity",),
    ),
    (
        "onto:timeline",
        "Timeline",
        "Ordered sequence of narrative units constituting the story progression.",
        ("onto:drama_perdurant",),
    ),
    (
        "onto:unit",
        "Unit",
        "Actionally bounded dramatic segment (scene or beat) on a timeline.",
        ("onto:drama_perdurant",),
    ),
    (
        "onto:action",
        "Action",
        "Deliberate incident executed by an agent as part of a plan inside a unit.",
        ("onto:drama_perdurant",),
    ),
    (
        "onto:state_of_affairs",
        "StateOfAffairs",
        "Condition of the story world acting as a precondition, effect, or truth state.",
        ("onto:drama_perdurant",),
    ),
    (
        "onto:mental_state",
        "MentalState",
        "Propositional or affective attitude held by a dramatic agent.",
        ("onto:drama_entity",),
    ),
    (
        "onto:goal",
        "Goal",
        "Desired state of affairs motivating an agent's plans and actions.",
        ("onto:mental_state",),
    ),
    (
        "onto:belief",
        "Belief",
        "Proposition assumed true by an agent at a given point in the story.",
        ("onto:mental_state",),
    ),
    (
        "onto:value",
        "Value",
        "Moral, social, or personal principle put at stake (ValueEngaged).",
        ("onto:mental_state",),
    ),
    (
        "onto:plan",
        "Plan",
        "Structured intentional course of actions devised to achieve a goal.",
        ("onto:drama_entity",),
    ),
    (
        "onto:executable_plan",
        "DirectlyExecutablePlan",
        "Concrete plan directly composed of executable actions on the timeline.",
        ("onto:plan",),
    ),
)

# Tuple fields:
# (property_id, name, definition, domains, ranges, parent_ids, contextualizing, entailment, chains)
# Singleton domain/range pairs, transitivity, symmetry, inverses, and ordered
# property chains compile natively via NativeOntologyCompiler. Multi-class
# alternatives stay explicitly in extraction_only_constraints.
DRAMMAR_OBJECT_PROPERTIES: tuple[
    tuple[
        str,
        str,
        str,
        tuple[str, ...],
        tuple[str, ...],
        tuple[str, ...],
        bool,
        PropertyEntailment | None,
        tuple[PropertyChainDeclaration, ...],
    ],
    ...,
] = (
    (
        "onto:has_goal",
        "hasGoal",
        "Links an agent to a desired goal driving their dramatic behavior.",
        ("onto:agent",),
        ("onto:goal",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:motivates_plan",
        "motivatesPlan",
        "Links a goal to a plan structured to achieve that goal.",
        ("onto:goal",),
        ("onto:plan",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:intends_plan",
        "intendsPlan",
        "Links an agent to a plan they are committed to executing.",
        ("onto:agent",),
        ("onto:plan",),
        (),
        True,
        None,
        (PropertyChainDeclaration(steps=("onto:has_goal", "onto:motivates_plan")),),
    ),
    (
        "onto:is_intended_by",
        "isIntendedBy",
        "Inverse of intendsPlan: links a plan to its intending agent.",
        ("onto:plan",),
        ("onto:agent",),
        (),
        False,
        PropertyEntailment(inverse_of="onto:intends_plan"),
        (),
    ),
    (
        "onto:has_plan_step",
        "hasPlanStep",
        "Links a plan to a constituent executable action.",
        ("onto:plan",),
        ("onto:action",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:executes_action",
        "executesAction",
        "Links an agent to an action they perform in the story.",
        ("onto:agent",),
        ("onto:action",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:orchestrates",
        "orchestrates",
        "Covertly directs or engineers an action (subproperty of executesAction).",
        ("onto:agent",),
        ("onto:action",),
        ("onto:executes_action",),
        True,
        None,
        (),
    ),
    (
        "onto:occurs_in_unit",
        "occursInUnit",
        "Places an action or world state inside a dramatic unit.",
        ("onto:action", "onto:state_of_affairs"),
        ("onto:unit",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:in_timeline",
        "inTimeline",
        "Assigns a dramatic unit to a narrative timeline.",
        ("onto:unit",),
        ("onto:timeline",),
        (),
        False,
        None,
        (),
    ),
    (
        "onto:precedes",
        "precedes",
        "Chronological/causal precedence between dramatic units on a timeline.",
        ("onto:unit",),
        ("onto:unit",),
        (),
        True,
        PropertyEntailment(transitive=True),
        (),
    ),
    (
        "onto:has_precondition",
        "hasPrecondition",
        "World or mental state required before a plan or action can succeed.",
        ("onto:plan", "onto:action"),
        ("onto:state_of_affairs",),
        (),
        False,
        None,
        (),
    ),
    (
        "onto:has_effect",
        "hasEffect",
        "World state produced by executing an action.",
        ("onto:action",),
        ("onto:state_of_affairs",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:achieves_goal",
        "achievesGoal",
        "State of affairs that satisfies an agent's goal.",
        ("onto:state_of_affairs",),
        ("onto:goal",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:frustrates_goal",
        "frustratesGoal",
        "State of affairs that blocks or defeats an agent's goal.",
        ("onto:state_of_affairs",),
        ("onto:goal",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:in_conflict_with",
        "inConflictWith",
        "Dramatic opposition between two competing plans or goals.",
        ("onto:plan", "onto:goal"),
        ("onto:plan", "onto:goal"),
        (),
        True,
        PropertyEntailment(symmetric=True),
        (),
    ),
    (
        "onto:opposes_agent",
        "opposesAgent",
        "Adversarial stance of one agent against another.",
        ("onto:agent",),
        ("onto:agent",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:deceives",
        "deceives",
        "Deliberately misleads another agent (subproperty of opposesAgent).",
        ("onto:agent",),
        ("onto:agent",),
        ("onto:opposes_agent",),
        True,
        None,
        (),
    ),
    (
        "onto:protects",
        "protects",
        "Acts to defend another agent from harm.",
        ("onto:agent",),
        ("onto:agent",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:holds_belief",
        "holdsBelief",
        "Links an agent to a propositional belief they hold.",
        ("onto:agent",),
        ("onto:belief",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:contradicts_state",
        "contradictsState",
        "Links a belief to an established state of affairs that refutes it.",
        ("onto:belief",),
        ("onto:state_of_affairs",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:engages_value",
        "engagesValue",
        "Links an agent to a moral or personal value they uphold.",
        ("onto:agent",),
        ("onto:value",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:threatens_value",
        "threatensValue",
        "Links a plan to a value that its execution would violate.",
        ("onto:plan",),
        ("onto:value",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:bound_to",
        "boundTo",
        "Domestic, familial, or coercive bond tying one agent to another.",
        ("onto:agent",),
        ("onto:agent",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:sibling_of",
        "siblingOf",
        "Claimed or established sibling kinship between two agents (used for epistemic beliefs).",
        ("onto:agent",),
        ("onto:agent",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:holds_asset",
        "holdsAsset",
        "Links an agent to an estate or asset they currently possess.",
        ("onto:agent",),
        ("onto:estate_asset",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:next_heir_of",
        "nextHeirOf",
        "Links an agent in the line of succession to an inheritable estate.",
        ("onto:agent",),
        ("onto:estate_asset",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:targets_asset",
        "targetsAsset",
        "Links an acquisition goal to the targeted estate asset.",
        ("onto:goal",),
        ("onto:estate_asset",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:controls_instrument",
        "controlsInstrument",
        "Links an agent to a physical clue or instrument under their control.",
        ("onto:agent",),
        ("onto:physical_clue",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:takes_place_at",
        "takesPlaceAt",
        "Locates an action or unit in a physical setting.",
        ("onto:action", "onto:unit"),
        ("onto:location",),
        (),
        True,
        None,
        (),
    ),
    (
        "onto:located_at",
        "locatedAt",
        "Records an agent's observed presence at a location.",
        ("onto:agent",),
        ("onto:location",),
        (),
        True,
        None,
        (),
    ),
)

# Typed datatype attributes validated end-to-end by ExtractionSchema & ResolvedMapper.
DRAMMAR_DATATYPE_PROPERTIES: tuple[tuple[str, str, str, tuple[str, ...], DatatypeProperty], ...] = (
    (
        "onto:chapter_number",
        "chapterNumber",
        "Discourse chapter index where a dramatic unit unfolds.",
        ("onto:unit",),
        DatatypeProperty(kind="integer"),
    ),
    (
        "onto:is_covert",
        "isCovert",
        "Whether a dramatic plan or action is pursued secretly.",
        ("onto:plan", "onto:action"),
        DatatypeProperty(kind="boolean"),
    ),
    (
        "onto:region",
        "region",
        "Geographic region of a physical location (enables cross-region alibi reasoning).",
        ("onto:location",),
        DatatypeProperty(kind="string"),
    ),
)

DRAMMAR_PREDICATE_IDS: tuple[str, ...] = tuple(item[0] for item in DRAMMAR_OBJECT_PROPERTIES)


def build_drammar_registry(*, at: datetime) -> OntologyRegistry:
    """Register the Drammar narrative classes, object properties, and datatype attributes."""

    registry = OntologyRegistry(updated_at=at)
    for class_id, name, definition, parent_ids in DRAMMAR_CLASSES:
        registry, _ = registry.register_class(
            OntologyClass(
                class_id=class_id,
                name=name,
                definition=definition,
                parent_ids=parent_ids,
                introduced_in=DRAMMAR_VERSION,
            ),
            at=at,
        )
    for (
        prop_id,
        name,
        definition,
        domains,
        ranges,
        parent_ids,
        ctx,
        entailment,
        chains,
    ) in DRAMMAR_OBJECT_PROPERTIES:
        registry, _ = registry.register_property(
            OntologyProperty(
                property_id=prop_id,
                name=name,
                definition=definition,
                domains=domains,
                ranges=ranges,
                parent_ids=parent_ids,
                contextualizing=ctx,
                entailment=entailment,
                chains=chains,
                introduced_in=DRAMMAR_VERSION,
            ),
            at=at,
        )
    for prop_id, name, definition, domains, datatype in DRAMMAR_DATATYPE_PROPERTIES:
        registry, _ = registry.register_property(
            OntologyProperty(
                property_id=prop_id,
                name=name,
                definition=definition,
                domains=domains,
                datatype=datatype,
                introduced_in=DRAMMAR_VERSION,
            ),
            at=at,
        )
    return registry


def build_drammar_document(
    *, at: datetime, version: str = DRAMMAR_VERSION
) -> tuple[OntologyRegistry, OntologyDocument]:
    """Build the verified Turtle + policy-manifest interchange pair."""

    registry = build_drammar_registry(at=at)
    document = OntologyDocument.from_registry(
        registry,
        version=version,
        base_iri=DRAMMAR_BASE_IRI,
    )
    return registry, document


def compile_drammar_native(release: OntologyRelease) -> CompiledRelease:
    """Compile all native axioms (hierarchy, transitivity, symmetry, inverse, chains)."""

    return NativeOntologyCompiler(cache_size=16).compile(release)


def _var(name: str) -> RuleVariable:
    return RuleVariable(variable=name)


def build_narrative_rule_pack(*, ontology_activation: str, created_at: datetime) -> RulePack:
    """Versioned positive Horn RulePack for Drammar BDI, OCC, and detective reasoning.

    Evaluated alongside the native ontology axioms via ``kb.reasoning(session).evaluate(...)``,
    with optional read-time ``EqualityPolicy`` for reviewed identity merges.
    """

    a, b, g, p1, p2, act, state, asset, val, inst, belief = (
        _var("a"),
        _var("b"),
        _var("g"),
        _var("p1"),
        _var("p2"),
        _var("act"),
        _var("state"),
        _var("asset"),
        _var("val"),
        _var("inst"),
        _var("belief"),
    )
    return RulePack(
        version="drammar-narrative-rules-v1",
        ontology_activation=ontology_activation,
        created_at=created_at,
        rules=(
            # 1. Hidden dramatic antagonism inferred from conflicting plans.
            HornRule(
                rule_id="drammar:agent_conflict_from_plans",
                body=(
                    RuleAtom(subject=a, predicate="onto:intends_plan", object=p1),
                    RuleAtom(subject=b, predicate="onto:intends_plan", object=p2),
                    RuleAtom(subject=p1, predicate="onto:in_conflict_with", object=p2),
                ),
                head=RuleAtom(subject=a, predicate="inferred:agent_in_conflict", object=b),
            ),
            # 2. Plan frustration: an action's effect defeats a goal motivating another plan.
            HornRule(
                rule_id="drammar:plan_frustrated",
                body=(
                    RuleAtom(subject=p1, predicate="onto:has_plan_step", object=act),
                    RuleAtom(subject=act, predicate="onto:has_effect", object=state),
                    RuleAtom(subject=state, predicate="onto:frustrates_goal", object=g),
                    RuleAtom(subject=g, predicate="onto:motivates_plan", object=p2),
                ),
                head=RuleAtom(subject=p1, predicate="inferred:frustrates_plan", object=p2),
            ),
            # 3. Inheritance motive: unlocked once Ch. 13 reviewed SameAs links Stapleton to Rodger.
            HornRule(
                rule_id="drammar:inheritance_motive",
                body=(
                    RuleAtom(subject=a, predicate="onto:next_heir_of", object=asset),
                    RuleAtom(subject=b, predicate="onto:holds_asset", object=asset),
                    RuleAtom(subject=a, predicate="onto:has_goal", object=g),
                    RuleAtom(subject=g, predicate="onto:targets_asset", object=asset),
                ),
                head=RuleAtom(subject=a, predicate="inferred:has_inheritance_motive", object=b),
            ),
            # 4. Prime suspect synthesis: combines inferred motive + physical instrument.
            HornRule(
                rule_id="drammar:prime_suspect_motive_and_means",
                body=(
                    RuleAtom(subject=a, predicate="inferred:has_inheritance_motive", object=b),
                    RuleAtom(subject=a, predicate="onto:controls_instrument", object=inst),
                ),
                head=RuleAtom(subject=a, predicate="inferred:prime_suspect_against", object=b),
            ),
            # 5. OCC moral dilemma & distress appraisal (explaining Beryl Stapleton's warning).
            HornRule(
                rule_id="drammar:occ_moral_dilemma",
                body=(
                    RuleAtom(subject=a, predicate="onto:engages_value", object=val),
                    RuleAtom(subject=a, predicate="onto:bound_to", object=b),
                    RuleAtom(subject=b, predicate="onto:intends_plan", object=p1),
                    RuleAtom(subject=p1, predicate="onto:threatens_value", object=val),
                ),
                head=RuleAtom(subject=a, predicate="inferred:moral_dilemma_over", object=p1),
            ),
            HornRule(
                rule_id="drammar:occ_appraised_distress",
                body=(
                    RuleAtom(subject=a, predicate="inferred:moral_dilemma_over", object=p1),
                    RuleAtom(subject=p1, predicate="onto:threatens_value", object=val),
                ),
                head=RuleAtom(subject=a, predicate="inferred:appraised_distress_for", object=val),
            ),
            # 6. Belief contradiction rule complementing native epistemic modal evaluation.
            HornRule(
                rule_id="drammar:dramatic_irony",
                body=(
                    RuleAtom(subject=a, predicate="onto:holds_belief", object=belief),
                    RuleAtom(subject=belief, predicate="onto:contradicts_state", object=state),
                ),
                head=RuleAtom(subject=a, predicate="inferred:holds_false_belief", object=belief),
            ),
        ),
    )


def build_alibi_rule_pack(*, ontology_activation: str, created_at: datetime) -> RulePack:
    """Versioned typed RulePack for graph-backed spatio-temporal alibi evaluation.

    Evaluated directly over story-world ``ValidInterval`` edges and typed
    ``onto:region`` attributes inside the LMDB graph via
    ``kb.reasoning(session).evaluate_range(window=...)`` — comparing typed region
    literals with ``RuleComparison(operator="!=")``.
    """

    agent, event, loc1, loc2, reg1, reg2 = (
        _var("agent"),
        _var("event"),
        _var("loc1"),
        _var("loc2"),
        _var("reg1"),
        _var("reg2"),
    )
    return RulePack(
        version="drammar-alibi-rules-v1",
        ontology_activation=ontology_activation,
        created_at=created_at,
        rules=(
            HornRule(
                rule_id="drammar:alibi_clears_agent",
                body=(
                    RuleAtom(subject=agent, predicate="onto:located_at", object=loc1),
                    RuleAtom(subject=loc1, predicate="onto:region", object=reg1),
                    RuleAtom(subject=event, predicate="onto:takes_place_at", object=loc2),
                    RuleAtom(subject=loc2, predicate="onto:region", object=reg2),
                ),
                where=(RuleComparison(operator="!=", left=reg1, right=reg2),),
                head=RuleAtom(subject=agent, predicate="inferred:alibi_clears", object=event),
            ),
            HornRule(
                rule_id="drammar:present_for_event",
                body=(
                    RuleAtom(subject=agent, predicate="onto:located_at", object=loc1),
                    RuleAtom(subject=event, predicate="onto:takes_place_at", object=loc1),
                ),
                head=RuleAtom(subject=agent, predicate="inferred:present_for_event", object=event),
            ),
        ),
    )
