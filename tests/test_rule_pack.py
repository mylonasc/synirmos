"""Persist, pin, and replay a cited domain RulePack on disposable LMDB."""

import pytest

from synirmos.core.graph import ApprovalStatus
from synirmos.core.reasoning import HornRule, RuleAtom, RulePack, RuleVariable
from synirmos.core.temporal import ReadPoint
from synirmos.facade import KnowledgeStore
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.rule_pack import RulePackMapper
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy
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
    policy = WritePolicy(
        principal_id="host",
        authorization_fingerprint=base.authorization_fingerprint,
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    owner = KnowledgeStore(store, run_id="t")
    key = owner.publish_rule_pack(pack, policy=policy)
    assert key == owner.publish_rule_pack(pack, policy=policy)
    factory = GestaltReadSessionFactory(store)

    def scope_for(identity, *, known=REVIEW, through=None, grant=True):
        pin = factory.pin(
            point=ReadPoint(valid_time=STORY, info_horizon=known),
            graph_profile_fingerprint=base.snapshot.graph_profile_fingerprint,
            ontology_release=base.snapshot.ontology_release,
            rule_pack_id=identity,
            through_commit=through,
        )
        changes = {"snapshot": pin}
        if grant:
            changes.update(
                source_instances=(*base.source_instances, mapper.source_instance),
                collection_ids=(*base.collection_ids, mapper.collection_id),
            )
        return base.model_copy(update=changes)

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
        scope_for(key, grant=False),
    ):
        with pytest.raises(ReadIntegrityError, match="not visible"):
            evaluate(unavailable)
    newer_key = owner.publish_rule_pack(
        _pack(base.snapshot.ontology_release, "inferred:else"), policy=policy
    )
    assert newer_key != key and evaluate(pinned) == first
    assert not evaluate(scope_for(newer_key)).inferred
    forged = pinned.model_copy(
        update={"snapshot": pinned.snapshot.model_copy(update={"rule_pack_id": newer_key})}
    )
    with pytest.raises(ValueError, match="snapshot pin does not match"):
        evaluate(forged)
    wrong_ontology = owner.publish_rule_pack(_pack("another-activation"), policy=policy)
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
