"""Persist, pin, and replay a cited domain RulePack on disposable LMDB."""

import pytest

from synirmos.core.reasoning import HornRule, RuleAtom, RulePack, RuleVariable
from synirmos.core.temporal import ReadPoint
from synirmos.storage.composition import publish_items
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.rule_pack import RulePackMapper
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.readers import GestaltReadSessionFactory
from tests.test_point_reasoning import REVIEW, STORY, _pin
from tests.test_point_reasoning import world as world_fixture
from tests.test_publication import NOW, WORKS

world = world_fixture
RESULT = "inferred:colleague"


def _pack(activation, predicate=RESULT):
    x, y = RuleVariable(variable="x"), RuleVariable(variable="y")
    return RulePack(
        version="v1",
        ontology_activation=activation,
        created_at=REVIEW,
        rules=(
            HornRule(
                rule_id="colleague",
                head=RuleAtom(subject=x, predicate=predicate, object=y),
                body=(RuleAtom(subject=x, predicate=WORKS, object=y),),
            ),
        ),
    )


def test_persisted_rule_pack_is_exact_idempotent_and_replays_only_at_its_pin(world):
    store, _, captured, _ = world
    base = _pin(world)
    pack = _pack(base.snapshot.ontology_release)
    assert RulePack.model_validate_json(pack.model_dump_json()).fingerprint == pack.fingerprint
    mapper = RulePackMapper()

    def publish_pack(value):
        publish_items(
            store, (mapper.project(value),), mapper=mapper, run_id="t", capture_id=value.fingerprint
        )
        return mapper.identifier(value)

    key = publish_pack(pack)
    assert key == publish_pack(pack)
    factory = GestaltReadSessionFactory(store)

    def scope_for(identity, *, known=REVIEW, through=None):
        pin = factory.pin(
            point=ReadPoint(valid_time=STORY, info_horizon=known),
            graph_profile_fingerprint=base.snapshot.graph_profile_fingerprint,
            ontology_release=base.snapshot.ontology_release,
            rule_pack_id=identity,
            through_commit=through,
        )
        return base.model_copy(update={"snapshot": pin})

    def evaluate(scope):
        with factory.open(scope) as inner:
            return GestaltPointReasoningSession(
                inner.reader,
                GraphOntologyContextProvider(),
                frozen_reads={captured.revision.revision_id: captured.data},
            ).evaluate(predicate=RESULT)

    pinned = scope_for(key)
    first = evaluate(pinned)
    assert first.complete and not first.observed and first.rule_pack_fingerprint == pack.fingerprint
    (derived,) = first.inferred
    assert derived.steps[0].rule_id == "rule-pack:colleague" and derived.leaves[0].citations
    for unavailable in (
        scope_for(key, through=base.snapshot.commit_horizon),
        scope_for(key, known=NOW),
    ):
        with pytest.raises(ReadIntegrityError, match="not visible"):
            evaluate(unavailable)
    newer_key = publish_pack(_pack(base.snapshot.ontology_release, "inferred:else"))
    assert newer_key != key and evaluate(pinned) == first
    assert not evaluate(scope_for(newer_key)).inferred
    forged = pinned.model_copy(
        update={"snapshot": pinned.snapshot.model_copy(update={"rule_pack_id": newer_key})}
    )
    with pytest.raises(ValueError, match="snapshot pin does not match"):
        evaluate(forged)
    wrong_ontology = publish_pack(_pack("another-activation"))
    with pytest.raises(ReadIntegrityError, match="invalid pinned RulePack"):
        evaluate(scope_for(wrong_ontology))


def test_rule_pack_refuses_unsafe_variables_and_duplicate_ids():
    x, y = RuleVariable(variable="x"), RuleVariable(variable="y")
    with pytest.raises(ValueError, match="head variables"):
        HornRule(
            rule_id="unsafe",
            body=(RuleAtom(subject=x, predicate=WORKS, object="constant"),),
            head=RuleAtom(subject=x, predicate=WORKS, object=y),
        )
    pack = _pack("onto:activation")
    with pytest.raises(ValueError, match="duplicate RulePack"):
        RulePack.model_validate(pack.model_dump() | {"rules": pack.rules * 2})
