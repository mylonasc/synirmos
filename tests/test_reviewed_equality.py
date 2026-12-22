"""Reviewed identity decisions on LMDB: persisted, pinned, reversible equality."""

from dataclasses import dataclass, replace
from datetime import timedelta

import pytest
from gestaltdb.ontology import TYPE_PREDICATE

from synirmos.core.context import ContextRequest, KnowledgeQuery
from synirmos.core.extraction import ClaimFrame, ClaimPolarity
from synirmos.core.graph import (
    ApprovalStatus,
    ApprovedVersionReview,
    GraphWriteBatch,
    ScopeGrant,
)
from synirmos.core.reasoning import (
    EqualityPolicy,
    HornRule,
    IdentityPolicy,
    ReasoningLimitExceeded,
    RuleAtom,
    RulePack,
    RuleVariable,
)
from synirmos.core.supports import (
    PublishedEqualityRef,
    ReviewedEqualityMerge,
    ReviewedEqualityUnmerge,
    ReviewedSameAs,
)
from synirmos.core.temporal import ReadPoint, ValidInterval
from synirmos.facade import KnowledgeStore, PublishedRelease, Session
from synirmos.runtime.publication import PublicationError
from synirmos.storage.backends.gestaltdb import GestaltGraphStore, GraphSettings
from synirmos.storage.backends.gestaltdb_writes import StoredWrite, native_version_id
from synirmos.storage.mappings.equality import EqualityMapper, read_decision
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.mappings.rule_pack import RulePackMapper
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy, WritePolicyError
from tests.test_point_reasoning import EMPLOYS, REVIEW, STORY
from tests.test_publication import (
    BADGE,
    BADGE_CLASS,
    NOW,
    REPRESENTS,
    WORKS,
    _scope,
    publish_corpus,
)

PERSON = "onto:person"
DECISION = REVIEW + timedelta(days=1)
UNMERGE = DECISION + timedelta(days=1)
SENIOR = "inferred:senior"
ALIAS = "entity:alias-person"
VALID = ValidInterval(start=STORY, end=STORY + timedelta(days=1))
MAPPER = EqualityMapper()
SIGNALS_MAPPER = ResolvedMapper(domain_predicates=(WORKS, EMPLOYS, REPRESENTS, BADGE))


@dataclass(frozen=True)
class World:
    store: GestaltGraphStore
    scope: ScopeGrant
    works: object
    alias: object
    captured: object
    mappers: tuple
    pack_id: str

    def pin(self, *, known=REVIEW, valid=STORY, through=None, event_end=None) -> ScopeGrant:
        return self.scope.model_copy(
            update={
                "snapshot": GestaltReadSessionFactory(self.store).pin(
                    graph_profile_fingerprint=self.scope.snapshot.graph_profile_fingerprint,
                    point=ReadPoint(valid_time=valid, info_horizon=known),
                    ontology_release=self.scope.snapshot.ontology_release,
                    rule_pack_id=self.pack_id,
                    through_commit=through,
                    event_end=event_end,
                )
            }
        )

    def sessions(self):
        return GestaltReadSessionFactory(self.store)


def _granted(scope: ScopeGrant) -> ScopeGrant:
    """Decision and rule artifacts must sit inside the read grant to be usable."""
    extra = (MAPPER, RulePackMapper())
    return scope.model_copy(
        update={
            "source_instances": (*scope.source_instances, *(m.source_instance for m in extra)),
            "collection_ids": (*scope.collection_ids, *(m.collection_id for m in extra)),
        }
    )


def _publish_alias(store, base, works, mapper=None):
    """One separately asserted person the same organization employs."""
    mapper = ResolvedMapper(domain_predicates=(WORKS, EMPLOYS)) if mapper is None else mapper
    writer = store.writer(
        profile=mapper.profile,
        policy=WritePolicy(
            principal_id="alias-host",
            authorization_fingerprint=base.authorization_fingerprint,
            source_instances=(mapper.source_instance,),
            collection_ids=(mapper.collection_id,),
            approvals=(ApprovalStatus.APPROVED,),
        ),
    )
    entity = mapper.entity(
        canonical_id=ALIAS,
        class_id=PERSON,
        name="Ada Lovelace",
        ontology_version="v1",
        operation_id="alias",
        visibility=works.visibility,
        assertion_id="alias-assertion",
        evidence_ids=works.evidence_ids,
    )
    writer.write(
        GraphWriteBatch(context=mapper.context(run_id="t", capture_id="alias"), entities=(entity,))
    )
    relation = mapper.domain_relationship(
        works.target_id,
        EMPLOYS,
        ALIAS,
        polarity=ClaimPolarity.POSITIVE,
        ontology_version="v1",
        operation_id="alias-employs",
        visibility=works.visibility,
        assertion_id="alias-employs",
        statement_id=ClaimFrame().statement_id(
            works.target_id, EMPLOYS, ALIAS, ClaimPolarity.POSITIVE
        ),
        evidence_ids=works.evidence_ids,
    )
    writer.write(
        GraphWriteBatch(
            context=mapper.context(run_id="t", capture_id="alias-employs"),
            relationships=(relation,),
        )
    )
    store.prepare_reads()
    return entity


def _bare_entity(world, canonical_id, class_id=PERSON, mapper=None):
    """Another published individual, asserted without any domain relationship."""
    mapper = ResolvedMapper(domain_predicates=(WORKS, EMPLOYS)) if mapper is None else mapper
    writer = world.store.writer(
        profile=mapper.profile,
        policy=WritePolicy(
            principal_id="alias-host",
            authorization_fingerprint=world.scope.authorization_fingerprint,
            source_instances=(mapper.source_instance,),
            collection_ids=(mapper.collection_id,),
            approvals=(ApprovalStatus.APPROVED,),
        ),
    )
    entity = mapper.entity(
        canonical_id=canonical_id,
        class_id=class_id,
        name="Another colleague",
        ontology_version="v1",
        operation_id=canonical_id,
        visibility=world.works.visibility,
        assertion_id=canonical_id,
        evidence_ids=world.works.evidence_ids,
    )
    writer.write(
        GraphWriteBatch(
            context=mapper.context(run_id="t", capture_id=canonical_id), entities=(entity,)
        )
    )
    world.store.prepare_reads()
    return entity


def _assertion(world, source_id, predicate, target_id, operation_id):
    """One published object-property edge, used only as an identity signal."""
    mapper = SIGNALS_MAPPER
    writer = world.store.writer(
        profile=mapper.profile,
        policy=WritePolicy(
            principal_id="signals-host",
            authorization_fingerprint=world.scope.authorization_fingerprint,
            source_instances=(mapper.source_instance,),
            collection_ids=(mapper.collection_id,),
            approvals=(ApprovalStatus.APPROVED,),
        ),
    )
    relation = mapper.domain_relationship(
        source_id,
        predicate,
        target_id,
        polarity=ClaimPolarity.POSITIVE,
        ontology_version="v1",
        operation_id=operation_id,
        visibility=world.works.visibility,
        assertion_id=operation_id,
        statement_id=ClaimFrame().statement_id(
            source_id, predicate, target_id, ClaimPolarity.POSITIVE
        ),
        evidence_ids=world.works.evidence_ids,
    )
    writer.write(
        GraphWriteBatch(
            context=mapper.context(run_id="t", capture_id=operation_id), relationships=(relation,)
        )
    )
    world.store.prepare_reads()
    return relation


def _publish_pack(store, base):
    x, y, z = (RuleVariable(variable=name) for name in ("x", "y", "z"))
    pack = RulePack(
        version="v1",
        ontology_activation=base.snapshot.ontology_release,
        created_at=NOW,
        rules=(
            HornRule(
                rule_id="senior-colleague",
                body=(
                    RuleAtom(subject=y, predicate=EMPLOYS, object=x),
                    RuleAtom(subject=y, predicate=EMPLOYS, object=z),
                ),
                head=RuleAtom(subject=x, predicate=SENIOR, object=z),
            ),
        ),
    )
    mapper = RulePackMapper()
    record_id = KnowledgeStore(store, run_id="t").publish_rule_pack(
        pack,
        policy=WritePolicy(
            principal_id="rule-host",
            authorization_fingerprint=base.authorization_fingerprint,
            source_instances=(mapper.source_instance,),
            collection_ids=(mapper.collection_id,),
            approvals=(ApprovalStatus.APPROVED,),
        ),
    )
    store.prepare_reads()
    return record_id


@pytest.fixture
def world(tmp_path):
    for store, *_rest, captured, _writers, mappers in publish_corpus(
        tmp_path, valid_interval=VALID, review_at=REVIEW, with_inverse=True
    ):
        base = _granted(
            _scope(
                store,
                mappers,
                point=ReadPoint(valid_time=STORY, info_horizon=REVIEW),
                ontology_release=mappers[1].release_id("v1"),
            )
        )
        with GestaltReadSessionFactory(store).open(base) as session:
            graph = session.reader.read(ContextRequest(subject_id="equality-fixture", scope=base))
        (works,) = tuple(edge for edge in graph.relationships if edge.predicate_id == WORKS)
        alias = _publish_alias(store, base, works)
        pack_id = _publish_pack(store, base)
        # Re-pin after the extra publications: the world's default pin must
        # include the alias assertions and the rule artifact.
        base = _granted(
            _scope(
                store,
                mappers,
                point=ReadPoint(valid_time=STORY, info_horizon=REVIEW),
                ontology_release=mappers[1].release_id("v1"),
            )
        )
        yield World(store, base, works, alias, captured, mappers, pack_id)


@pytest.fixture
def signals_world(tmp_path):
    """The corpus plus declared IFP/key signals over two colleague individuals."""
    for store, *_rest, captured, _writers, mappers in publish_corpus(
        tmp_path, valid_interval=VALID, review_at=REVIEW, with_inverse=True, with_identity=True
    ):
        base = _granted(
            _scope(
                store,
                mappers,
                point=ReadPoint(valid_time=STORY, info_horizon=REVIEW),
                ontology_release=mappers[1].release_id("v1"),
            )
        )
        with GestaltReadSessionFactory(store).open(base) as session:
            graph = session.reader.read(ContextRequest(subject_id="signals-fixture", scope=base))
        (works,) = tuple(edge for edge in graph.relationships if edge.predicate_id == WORKS)
        provisional = World(store, base, works, None, captured, mappers, "")
        alias = _publish_alias(store, base, works, mapper=SIGNALS_MAPPER)
        _bare_entity(provisional, "entity:badge-one", class_id=BADGE_CLASS, mapper=SIGNALS_MAPPER)
        # The two persons represent the same organization and carry the same badge.
        _assertion(provisional, works.source_id, REPRESENTS, works.target_id, "represents-ada")
        _assertion(provisional, ALIAS, REPRESENTS, works.target_id, "represents-lovelace")
        _assertion(provisional, works.source_id, BADGE, "entity:badge-one", "badge-ada")
        _assertion(provisional, ALIAS, BADGE, "entity:badge-one", "badge-lovelace")
        pack_id = _publish_pack(store, base)
        base = _granted(
            _scope(
                store,
                mappers,
                point=ReadPoint(valid_time=STORY, info_horizon=REVIEW),
                ontology_release=mappers[1].release_id("v1"),
            )
        )
        yield World(store, base, works, alias, captured, mappers, pack_id)


def _review_at(key, at, *, rationale="same person", actor="editor"):
    return ApprovedVersionReview(
        decision_id=key, actor_id=actor, rationale=rationale, decided_at=at
    )


def _policy(world, scope):
    return WritePolicy(
        principal_id="identity-host",
        authorization_fingerprint=scope.authorization_fingerprint,
        source_instances=(MAPPER.source_instance,),
        collection_ids=(MAPPER.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
        ontology_release=scope.snapshot.ontology_release,
    )


def _review(world, scope, decision, *, unmerge=False, policy=None):
    """Run one host-approved decision over a session pinned to the review scope."""
    with world.sessions().open(scope) as session:
        ontology = GraphOntologyContextProvider().select_pinned(reader=session.reader)
        facade = KnowledgeStore(world.store, run_id="t")
        session_view = Session(
            session, ontology=PublishedRelease(ontology.release, ontology.activation_id)
        )
        granted = _policy(world, scope) if policy is None else policy
        if unmerge:
            return facade.unmerge_entities(session_view, decision, policy=granted)
        return facade.merge_entities(session_view, decision, policy=granted)


def _merge(world, scope=None, *, key="identity:1", known=DECISION, **changes):
    """Review at the current head unless the test deliberately supplies another pin."""
    fields = {
        "left_id": world.works.source_id,
        "right_id": world.alias.entity_id,
        "valid": VALID,
        "review": ApprovedVersionReview(
            decision_id=key, actor_id="editor", rationale="same person", decided_at=DECISION
        ),
    }
    fields.update(changes)
    scope = world.pin(known=known) if scope is None else scope
    return _review(world, scope, ReviewedEqualityMerge(**fields))


def _unmerge(world, scope=None, *, target, key="identity:2", known=DECISION, **changes):
    fields = {
        "target": target,
        "valid": VALID,
        "review": ApprovedVersionReview(
            decision_id=key, actor_id="editor", rationale="distinct people", decided_at=UNMERGE
        ),
    }
    fields.update(changes)
    scope = world.pin(known=known) if scope is None else scope
    return _review(world, scope, ReviewedEqualityUnmerge(**fields), unmerge=True)


def _context(world, scope, **query):
    with world.sessions().open(scope) as session:
        result = session.reader.read(
            ContextRequest(
                subject_id="equality-read",
                scope=scope,
                query=KnowledgeQuery(**query),
            )
        )
    assert not result.gaps and result.status.value == "complete"
    return result


def _decisions(world, scope):
    return {
        record.entity_id: record
        for record in _context(world, scope).entities
        if record.labels == ("ReviewedSameAs",)
    }


def _observed(world, scope):
    return {
        edge.relationship_id: edge
        for edge in _context(world, scope, predicate_ids=(WORKS, EMPLOYS)).relationships
    }


def _conclusions(world, scope, *, equality=True, policy=None):
    chosen = None
    if equality:
        chosen = EqualityPolicy() if policy is None else policy
    with world.sessions().open(scope) as session:
        return GestaltPointReasoningSession(
            session.reader,
            GraphOntologyContextProvider(),
            frozen_reads={world.captured.revision.revision_id: world.captured.data},
        ).evaluate(predicate=SENIOR, equality=chosen)


def _pairs(result):
    return {(item.fact.subject, item.fact.object) for item in result.inferred}


def _range(w, scope, **query):
    with w.sessions().open(scope) as session:
        return GestaltPointReasoningSession(
            session.reader,
            GraphOntologyContextProvider(),
            frozen_reads={w.captured.revision.revision_id: w.captured.data},
        ).evaluate_range(predicate=SENIOR, **query)


def _target(record):
    return PublishedEqualityRef(entity_id=record.entity_id, version_id=record.version_id)


def test_opt_in_equality_merges_at_the_decision_clock_and_stays_reversible(world):
    apart = _conclusions(world, world.pin())
    assert apart.equality.supports == () and apart.equality.classes == ()
    assert len(_pairs(apart)) == 4

    _merge(world)
    assert _merge(world) == _merge(world)
    commits = len(tuple(world.store._db.temporal.iter_temporal_commits()))

    # The record exists in the same commit prefix, but its decision clock keeps
    # it out of an earlier information horizon.
    hidden = _conclusions(world, world.pin())
    assert hidden.equality.supports == () and hidden.equality.classes == ()
    assert _pairs(hidden) == _pairs(apart)

    merged = _conclusions(world, world.pin(known=DECISION))
    (person,) = merged.equality.classes
    first, second = sorted((world.works.source_id, world.alias.entity_id))
    assert (person.representative, set(person.members)) == (first, {first, second})
    (support,) = merged.equality.supports
    assert support.decision.rationale == "same person"
    assert merged.equality.digest.startswith("sha256:") and merged.complete
    # Canonicalized supports deduplicate: the two employments become one fact.
    assert _pairs(merged) == {(first, first)}
    assert len(tuple(world.store._db.temporal.iter_temporal_commits())) == commits

    _unmerge(
        world,
        world.pin(known=DECISION),
        target=_target(next(iter(_decisions(world, world.pin(known=DECISION)).values()))),
    )
    assert not _decisions(world, world.pin(known=UNMERGE))
    apart_again = _conclusions(world, world.pin(known=UNMERGE))
    assert apart_again.equality.supports == () and apart_again.complete
    assert _pairs(apart_again) == _pairs(apart)


def test_decisions_persist_across_reopen_without_touching_observed_supports(tmp_path, world):
    _merge(world)
    (record,) = _decisions(world, world.pin(known=DECISION)).values()
    decision = read_decision(record)
    assert decision.decision_id == "identity:1"
    before = {
        key: edge.model_dump(mode="json") for key, edge in _observed(world, world.pin()).items()
    }

    world.store.close()
    with GestaltGraphStore.open(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        again = replace(
            world,
            store=store,
            scope=_granted(
                _scope(
                    store,
                    world.mappers,
                    point=ReadPoint(valid_time=STORY, info_horizon=UNMERGE),
                    ontology_release=world.mappers[1].release_id("v1"),
                )
            ),
        )
        (persisted,) = _decisions(again, again.pin(known=UNMERGE)).values()
        assert persisted.properties == record.properties and read_decision(persisted) == decision
        _unmerge(again, again.pin(known=UNMERGE), target=_target(persisted))
        assert not _decisions(again, again.pin(known=UNMERGE))
        after = {
            key: edge.model_dump(mode="json") for key, edge in _observed(again, again.pin()).items()
        }
        assert after == before


def test_retraction_is_audited_replayable_and_followed_by_a_fresh_decision(world):
    _merge(world, key="identity:1")
    (record,) = _decisions(world, world.pin(known=DECISION)).values()
    target = _target(record)
    receipt = _unmerge(world, target=target)
    assert receipt == _unmerge(world, target=target)

    key = ReviewedEqualityUnmerge(
        target=target,
        review=ApprovedVersionReview(
            decision_id="identity:2",
            actor_id="editor",
            rationale="distinct people",
            decided_at=UNMERGE,
        ),
        valid=VALID,
    ).version_key
    version = world.store._db.temporal.get_node_version(native_version_id(key))
    commit = world.store._db.temporal.get_temporal_commit(version.commit_id)
    audit = StoredWrite.model_validate_json(
        commit.metadata["synirmos_graph"]["intents"][version.version_id]
    )
    assert version.node is None and version.supersedes_version_id == target.version_id
    assert audit.write.intent.operation.value == "retract"
    assert audit.write.intent.review.decision_id == "identity:2"
    # The retraction retains the merged decision's payload as audit, not as an assertion.
    assert audit.write.properties.to_dict()["decision"]["decision_id"] == "identity:1"

    # At the unmerge clock the earlier decision is history: a new decision is a
    # fresh version, and the retraction stays auditable in between.
    later = UNMERGE + timedelta(days=1)
    _merge(world, key="identity:3", known=later, review=_review_at("identity:3", later))
    (fresh,) = _decisions(world, world.pin(known=later)).values()
    assert fresh.entity_id == target.entity_id and fresh.version_id != target.version_id
    assert read_decision(fresh).decision_id == "identity:3"
    assert len(_conclusions(world, world.pin(known=later)).equality.classes) == 1
    assert len(_conclusions(world, world.pin(known=DECISION)).equality.classes) == 1
    assert world.store.label_counts(("ReviewedSameAs",)) == {"ReviewedSameAs": 1}
    assert world.store.label_counts(("ReviewedSameAs",)) == {"ReviewedSameAs": 1}


def test_equality_reports_stay_apart_from_facts_and_bound_work(world):
    _merge(world)
    scope = world.pin(known=DECISION)
    merged = _conclusions(world, scope)
    plain = _conclusions(world, scope, equality=False)
    assert plain.equality is None
    assert {item.fact for item in plain.observed} == {item.fact for item in merged.observed}
    assert {item.fact for item in plain.inferred} != {item.fact for item in merged.inferred}
    assert merged.equality.scope_fingerprint == merged.scope_fingerprint
    assert merged.equality.snapshot == merged.snapshot
    assert all(leaf.version_id for item in merged.inferred for leaf in item.leaves)

    # A second, disjoint decision exercises both work caps without changing facts.
    second, third = (
        _bare_entity(world, "entity:alias-two"),
        _bare_entity(world, "entity:alias-three"),
    )
    _merge(world, key="identity:b", left_id=second.entity_id, right_id=third.entity_id)
    joined = world.pin(known=DECISION)
    report = _conclusions(world, joined).equality
    assert len(report.supports) == 2 and len(report.classes) == 2
    with pytest.raises(ReasoningLimitExceeded, match="max_links"):
        _conclusions(world, joined, policy=EqualityPolicy(max_links=1))
    with pytest.raises(ReasoningLimitExceeded, match="max_classes"):
        _conclusions(world, joined, policy=EqualityPolicy(max_classes=1))


def test_unadmitted_endpoints_report_a_gap_instead_of_merging(world):
    wide = ValidInterval(start=STORY, end=STORY + timedelta(days=30))
    _merge(world, valid=wide)
    later = world.pin(known=DECISION, valid=STORY + timedelta(days=2))
    merged = _conclusions(world, later)
    assert merged.equality.supports == () and len(merged.equality.gaps) == 1
    assert merged.equality.gaps[0].code == "equality-endpoints-unadmitted"
    assert not merged.complete and not merged.inferred


def test_revision_supersedes_the_decision_and_becomes_eligible_at_its_own_clock(world):
    _merge(world, key="identity:1")
    (record,) = _decisions(world, world.pin(known=DECISION)).values()
    target = _target(record)

    narrow = ValidInterval(start=STORY, end=STORY + timedelta(hours=12))
    revised_at = DECISION + timedelta(days=1)
    receipt = _merge(
        world,
        key="identity:1b",
        revision=target,
        review=_review_at("identity:1b", revised_at, rationale="reconfirmed"),
        valid=narrow,
    )
    # The revision is only reviewable from its own decision clock onward; the
    # original decision stays authoritative at earlier pins.
    (original,) = _decisions(world, world.pin(known=DECISION)).values()
    assert original.version_id == target.version_id
    (revised,) = _decisions(world, world.pin(known=revised_at)).values()
    assert revised.entity_id == target.entity_id and revised.version_id != target.version_id
    assert read_decision(revised) == ReviewedSameAs(
        left_id=world.works.source_id,
        right_id=world.alias.entity_id,
        decision_id="identity:1b",
        actor_id="editor",
        rationale="reconfirmed",
        decided_at=revised_at,
    )
    assert (
        _conclusions(world, world.pin(known=revised_at)).equality.supports[0].version_id
        == revised.version_id
    )

    # Identical resubmission replays through the retry key, adding no version.
    assert receipt == _merge(
        world,
        key="identity:1b",
        revision=target,
        review=_review_at("identity:1b", revised_at, rationale="reconfirmed"),
        valid=narrow,
    )
    assert len(_decisions(world, world.pin(known=revised_at))) == 1

    with pytest.raises(PublicationError, match="revision cannot widen"):
        _merge(
            world,
            key="identity:1d",
            revision=target,
            review=_review_at("identity:1d", revised_at, rationale="wider"),
            valid=ValidInterval(start=STORY - timedelta(days=1), end=VALID.end),
        )


def test_range_equality_binds_each_decision_to_the_segments_it_covers(world):
    morning = ValidInterval(start=STORY, end=STORY + timedelta(hours=12))
    later = ValidInterval(start=STORY + timedelta(hours=12), end=STORY + timedelta(days=1))
    _merge(world, valid=morning)
    scope = world.pin(known=DECISION, event_end=STORY + timedelta(days=1))

    apart = _range(world, scope)
    assert apart.equality is None
    assert set(apart.segments) == {morning, later}

    joined = _range(world, scope, equality=EqualityPolicy())
    (justification,) = joined.equality.segments
    assert justification.valid == morning
    (support,) = justification.supports
    assert (support.decision.decision_id, support.decision.rationale) == (
        "identity:1",
        "same person",
    )
    assert justification.digest.startswith("sha256:")
    first, second = sorted((world.works.source_id, world.alias.entity_id))

    def by_segment(result):
        pairs = {}
        for item in result.inferred:
            pairs.setdefault(item.valid, set()).add((item.fact.subject, item.fact.object))
        return pairs

    assert len(by_segment(apart)[morning]) == 4 and len(by_segment(apart)[later]) == 4
    assert by_segment(joined)[morning] == {(first, first)}
    assert len(by_segment(joined)[later]) == 4  # the decision does not cover this segment
    leaf_ids = {leaf.record_id for item in joined.inferred for leaf in item.leaves}
    asserted = _observed(world, scope)
    assert leaf_ids <= set(asserted)
    assert all(
        leaf.version_id == asserted[leaf.record_id].version_id
        for item in joined.inferred
        for leaf in item.leaves
    )

    (record,) = _decisions(world, world.pin(known=DECISION)).values()
    _unmerge(world, target=_target(record), valid=morning)

    reopened = world.pin(known=UNMERGE, event_end=STORY + timedelta(days=1))
    apart_again = _range(world, reopened, equality=EqualityPolicy())
    assert apart_again.equality.segments == () and apart_again.equality.gaps == ()
    assert all(len(pairs) == 4 for pairs in by_segment(apart_again).values())
    # The historical pin still reports the decision over the segment it covered.
    assert len(_range(world, scope, equality=EqualityPolicy()).equality.segments) == 1


def test_range_equality_reports_unadmitted_endpoints_per_segment(world):
    wide = ValidInterval(start=STORY, end=STORY + timedelta(days=2))
    _merge(world, valid=wide)
    scope = world.pin(known=DECISION, event_end=STORY + timedelta(days=2))
    result = _range(world, scope, equality=EqualityPolicy())
    assert len(result.equality.segments) == 1  # only while the endpoints are admitted
    codes = [gap.code for gap in result.gaps]
    assert codes.count("equality-endpoints-unadmitted") == 1
    assert not result.complete

    with pytest.raises(ValueError, match="shared world frame"):
        _range(world, scope, equality=EqualityPolicy(), world="dream")


def test_range_equality_bounds_are_per_segment(world):
    second, third = (
        _bare_entity(world, "entity:alias-two"),
        _bare_entity(world, "entity:alias-three"),
    )
    _merge(world, key="identity:a", left_id=second.entity_id, right_id=third.entity_id)
    _merge(world, key="identity:b")
    scope = world.pin(known=DECISION, event_end=STORY + timedelta(days=1))
    joined = _range(world, scope, equality=EqualityPolicy())
    assert len(joined.equality.segments) == 1 and len(joined.equality.segments[0].classes) == 2

    with pytest.raises(ReasoningLimitExceeded, match="range equality exceeded max_links"):
        _range(world, scope, equality=EqualityPolicy(max_links=1))
    with pytest.raises(ReasoningLimitExceeded, match="range equality exceeded max_classes"):
        _range(world, scope, equality=EqualityPolicy(max_classes=1))


def test_identity_decisions_fail_closed_on_endpoints_timing_and_authority(world):
    with pytest.raises(ValueError, match="two distinct"):
        _merge(world, left_id=world.works.source_id, right_id=world.works.source_id)
    with pytest.raises(PublicationError, match="not a visible published individual"):
        _merge(world, right_id="entity:missing")
    alien = _bare_entity(world, "entity:unknown-class", class_id="onto:alien")
    with pytest.raises(PublicationError, match="domain individual"):
        _merge(world, world.pin(), right_id=alien.entity_id)
    with pytest.raises(PublicationError, match="backdated"):
        _merge(
            world,
            review=ApprovedVersionReview(
                decision_id="identity:early",
                actor_id="editor",
                rationale="too early",
                decided_at=REVIEW - timedelta(seconds=1),
            ),
        )
    # Identity review compares against the current head: a pin that predates the
    # newest commit cannot hide a decision someone else already recorded.
    with pytest.raises(PublicationError, match="current commit prefix"):
        _merge(world, world.scope)

    link = MAPPER.link_id(world.works.source_id, world.alias.entity_id)
    stale = PublishedEqualityRef(entity_id=link, version_id="version:stale")
    with pytest.raises(PublicationError, match="no current decision"):
        _merge(world, key="identity:0", revision=stale)

    _merge(world)
    with pytest.raises(PublicationError, match="current approved decision version"):
        _merge(world, key="identity:2")
    with pytest.raises(PublicationError, match="current approved decision version"):
        _merge(world, key="identity:2", revision=stale)

    with pytest.raises(PublicationError, match="not the current approved identity decision"):
        _unmerge(world, world.pin(known=DECISION), target=stale)
    (record,) = _decisions(world, world.pin(known=DECISION)).values()
    with pytest.raises(PublicationError, match="widen"):
        _unmerge(
            world,
            world.pin(known=DECISION),
            target=_target(record),
            valid=ValidInterval(start=STORY - timedelta(days=1), end=VALID.end),
        )
    with pytest.raises(PublicationError, match="cannot predate"):
        _unmerge(
            world,
            world.pin(known=DECISION),
            target=_target(record),
            review=ApprovedVersionReview(
                decision_id="identity:early-unmerge",
                actor_id="editor",
                rationale="too early",
                decided_at=REVIEW - timedelta(days=1),
            ),
        )

    denied = _policy(world, world.scope).model_copy(update={"source_instances": ()})
    fourth, fifth = (
        _bare_entity(world, "entity:alias-four"),
        _bare_entity(world, "entity:alias-five"),
    )
    with pytest.raises(WritePolicyError, match="denies"):
        _review(
            world,
            world.pin(known=DECISION),
            ReviewedEqualityMerge(
                left_id=fourth.entity_id,
                right_id=fifth.entity_id,
                valid=VALID,
                review=ApprovedVersionReview(
                    decision_id="identity:denied",
                    actor_id="editor",
                    rationale="no authority",
                    decided_at=DECISION,
                ),
            ),
            policy=denied,
        )
    # A grant that cannot see the decision collection cannot retract it either.
    pinned = world.pin(known=DECISION)
    ungranted = pinned.model_copy(
        update={
            "collection_ids": tuple(c for c in pinned.collection_ids if c != MAPPER.collection_id)
        }
    )
    with pytest.raises(PublicationError, match="not the current approved identity decision"):
        _unmerge(world, ungranted, target=_target(record))


def _resolve(world, scope, policy=None):
    with world.sessions().open(scope) as session:
        return GestaltPointReasoningSession(
            session.reader,
            GraphOntologyContextProvider(),
            frozen_reads={world.captured.revision.revision_id: world.captured.data},
        ).resolve_identity(policy)


def test_declared_identity_signals_yield_cited_candidates_that_apply_nothing(signals_world):
    scope = signals_world.pin()
    report = _resolve(signals_world, scope)
    assert report.complete
    assert (report.snapshot, report.scope_fingerprint) == (scope.snapshot, scope.fingerprint)
    assert report.ontology_activation == scope.snapshot.ontology_release

    first, second = sorted((signals_world.works.source_id, signals_world.alias.entity_id))
    assert {(c.left_id, c.right_id) for c in report.candidates} == {(first, second)}
    assert {(c.declaration.kind.value, c.declaration.source_id) for c in report.candidates} == {
        ("inverse_functional", REPRESENTS),
        ("has_key", PERSON),
    }
    (key_signal,) = tuple(d for d in report.declarations if d.kind.value == "has_key")
    assert (key_signal.source_id, key_signal.properties) == (PERSON, (BADGE,))

    edges = {
        (edge.source_id, edge.predicate_id, edge.target_id): edge
        for edge in _context(signals_world, scope, predicate_ids=(REPRESENTS, BADGE)).relationships
    }
    entities = {record.entity_id: record for record in _context(signals_world, scope).entities}
    for candidate in report.candidates:
        for premise in candidate.premises:
            if premise.predicate == TYPE_PREDICATE:
                assert entities[premise.record_id].version_id == premise.version_id
            else:
                edge = edges[(premise.subject, premise.predicate, premise.object)]
                assert (premise.record_id, premise.version_id) == (
                    edge.relationship_id,
                    edge.version_id,
                )
    (represents,) = tuple(
        c for c in report.candidates if c.declaration.kind.value == "inverse_functional"
    )
    assert {(p.subject, p.predicate) for p in represents.premises} == {
        (first, REPRESENTS),
        (second, REPRESENTS),
    }
    (keyed,) = tuple(c for c in report.candidates if c.declaration.kind.value == "has_key")
    assert len(keyed.premises) == 4  # two class memberships plus two badge assertions

    # Reporting is not a decision: no equality record exists and reasoning is unchanged.
    assert not _decisions(signals_world, scope)
    apart = _conclusions(signals_world, scope)
    assert apart.equality.classes == () and apart.equality.supports == ()
    assert len(_pairs(apart)) == 4


def test_candidates_join_nothing_until_the_pair_is_reviewed(signals_world):
    report = _resolve(signals_world, signals_world.pin())
    assert len(report.candidates) == 2

    _merge(signals_world)
    first, second = sorted((signals_world.works.source_id, signals_world.alias.entity_id))
    merged = _conclusions(signals_world, signals_world.pin(known=DECISION))
    (person,) = merged.equality.classes
    assert set(person.members) == {first, second}
    assert _pairs(merged) == {(first, first)}

    # The pinned scan is stable across the decision: the candidate is the same,
    # and joining still comes only from the reviewed merge.
    after = _resolve(signals_world, signals_world.pin(known=DECISION))
    assert after.ontology_activation == report.ontology_activation
    assert {(c.left_id, c.right_id) for c in after.candidates} == {(first, second)}


def test_identity_resolution_enforces_report_and_work_limits(signals_world):
    with pytest.raises(ReasoningLimitExceeded, match="max_matches"):
        _resolve(signals_world, signals_world.pin(), IdentityPolicy(max_matches=1))
    with pytest.raises(ReasoningLimitExceeded):
        _resolve(signals_world, signals_world.pin(), IdentityPolicy(max_work=1))


def test_undeclared_releases_report_no_identity_signals(world):
    report = _resolve(world, world.pin())
    assert report.complete
    assert report.declarations == () and report.candidates == ()
