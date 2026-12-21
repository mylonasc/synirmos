"""Exact immutable ontology membership, activation and pin integrity."""

import pytest

from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import (
    ApprovalStatus,
    EntityWrite,
    Properties,
    ScopeGrant,
    ScopeRequest,
    VersionIntent,
    WriteLimits,
)
from synirmos.core.limits import ReadLimitError, ReadLimits
from synirmos.core.models import GraphSettings
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.backends.gestaltdb_writes import WriteConflictError
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.ontology import OntologyMapper, load_active_release
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy
from tests.test_ontology_persistence import T1, T2, registry_v1, scope_at


@pytest.fixture
def store(tmp_path):
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        yield store


def write(store, release, mapper=None, items=None, max_records=100):
    mapper = mapper or OntologyMapper()
    writer = store.writer(
        profile=mapper.profile,
        policy=WritePolicy(
            principal_id="test",
            authorization_fingerprint=json_fingerprint("p"),
            source_instances=(mapper.source_instance,),
            collection_ids=(mapper.collection_id,),
            approvals=(mapper.approval,),
        ),
    )
    for batch in iter_write_batches(
        mapper.project(release) if items is None else items,
        context=mapper.context(run_id="t", capture_id=release.version),
        payload_size=writer.encoded_payload_bytes,
        limits=WriteLimits(max_records=max_records),
    ):
        writer.write(batch)
    store.prepare_reads()


def versions():
    registry = registry_v1()
    v1 = registry.release("v1", at=T1, created_by="reviewer:one")
    registry, _ = registry.deprecate_property("onto:works_for", at=T2)
    v2 = registry.release("v2", at=T2, created_by="reviewer:two", supersedes="v1")
    return v1, v2


def test_release_membership_is_exact_without_global_retirement(store):
    v1, v2 = versions()
    write(store, v1)
    old = scope_at(store, T2, T2)
    write(store, v2)
    assert load_active_release(store, scope_at(store, T2, T2)) == v2
    assert load_active_release(store, old) == v1
    assert load_active_release(store, scope_at(store, T1, T1)) == v1


def test_metadata_and_introduced_in_roundtrip_exactly(store):
    from synirmos.processing.ontology.registry import OntologyRegistry

    original = registry_v1()
    registry = OntologyRegistry(
        classes=tuple(c.model_copy(update={"introduced_in": "initial"}) for c in original.classes),
        properties=tuple(
            p.model_copy(update={"introduced_in": "next"}) for p in original.properties
        ),
        updated_at=T1,
    )
    release = registry.release("release:one", at=T1, created_by="reviewer:exact")
    write(store, release)
    assert load_active_release(store, scope_at(store, T1, T1)) == release


@pytest.mark.parametrize("bundle", [False, True])
def test_property_entailment_persists_without_changing_an_earlier_pin(store, bundle):
    from synirmos.processing.ontology.models import PropertyEntailment
    from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper

    mapper = OntologyBundleMapper() if bundle else OntologyMapper()
    registry = registry_v1()
    baseline = registry.release("baseline", at=T1, created_by="test")
    write(store, baseline, mapper)
    historical = scope_at(store, T2, T2)

    updated = registry.model_copy(
        update={
            "properties": tuple(
                prop.model_copy(update={"entailment": PropertyEntailment(transitive=True)})
                for prop in registry.properties
            )
        }
    )
    extended = updated.release("extended", at=T2, created_by="test", supersedes="baseline")
    write(store, extended, mapper)
    assert load_active_release(store, scope_at(store, T2, T2)) == extended
    assert load_active_release(store, historical) == baseline


def test_members_all_precede_hierarchy_and_activate_with_tiny_batches(store):
    from synirmos.processing.ontology.models import OntologyClass, OntologyProperty

    registry = registry_v1()
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:employee", name="Employee", parent_ids=("onto:person",)), at=T1
    )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id="onto:manages", name="manages", parent_ids=("onto:works_for",)
        ),
        at=T1,
    )
    release = registry.release("v1", at=T1, created_by="test")
    write(store, release, max_records=1)
    assert load_active_release(store, scope_at(store, T1, T1)) == release


def test_incomplete_publication_is_not_active_and_replays_idempotently(store):
    v1, v2 = versions()
    mapper = OntologyMapper()
    write(store, v1, mapper)
    items = list(mapper.project(v2))
    write(store, v2, mapper, items=items[:-1], max_records=1)
    partial = scope_at(store, T2, T2)
    assert load_active_release(store, partial) == v1
    write(store, v2, mapper, max_records=1)
    assert load_active_release(store, scope_at(store, T2, T2)) == v2
    assert load_active_release(store, partial) == v1
    before = len(tuple(store._db.temporal.iter_temporal_commits()))
    write(store, v2, mapper, max_records=1)
    assert len(tuple(store._db.temporal.iter_temporal_commits())) == before


def test_activation_without_required_member_fails_integrity(store):
    v1, _ = versions()
    mapper = OntologyMapper()
    items = [
        v
        for v in mapper.project(v1)
        if not isinstance(v, EntityWrite) or v.labels != ("OntologyProperty",)
    ]
    write(store, v1, mapper, items=items)
    with pytest.raises(ReadIntegrityError, match="exact ontology release"):
        load_active_release(store, scope_at(store, T1, T1))


def test_required_member_mutation_is_not_accepted_as_same_release(store):
    v1, _ = versions()
    mapper = OntologyMapper()
    write(store, v1, mapper)
    member = next(
        v
        for v in mapper.project(v1)
        if isinstance(v, EntityWrite) and v.labels == ("OntologyClass",)
    )
    changed = member.model_copy(
        update={
            "properties": Properties(member.properties.to_dict() | {"name": "tampered"}),
            "intent": VersionIntent(version_key="tampered:member"),
        }
    )
    write(store, v1, mapper, items=[changed])
    with pytest.raises(ReadIntegrityError, match="member/manifest"):
        load_active_release(store, scope_at(store, T1, T1))


def test_divergent_source_version_is_rejected_before_members_are_written(store):
    v1, _ = versions()
    write(store, v1)
    before = len(tuple(store._db.temporal.iter_temporal_commits()))
    changed = v1.model_copy(update={"created_by": "different-reviewer"})
    with pytest.raises(WriteConflictError):
        write(store, changed, max_records=1)
    assert len(tuple(store._db.temporal.iter_temporal_commits())) == before
    assert load_active_release(store, scope_at(store, T1, T1)) == v1


def test_truncated_scope_never_falls_back_to_older_or_mixed_release(store):
    v1, v2 = versions()
    write(store, v1)
    write(store, v2)
    scope = scope_at(store, T2, T2).model_copy(update={"limits": ReadLimits(max_results=5)})
    with pytest.raises(ReadLimitError, match="complete scoped selection"):
        load_active_release(store, scope)


def test_explicit_release_pin_selects_old_release_under_new_database_prefix(store):
    v1, v2 = versions()
    mapper = OntologyMapper()
    write(store, v1, mapper)
    write(store, v2, mapper)
    scope = scope_at(store, T2, T2)
    factory = GestaltReadSessionFactory(store)
    pin = factory.pin(
        point=scope.snapshot.point,
        graph_profile_fingerprint=mapper.profile.fingerprint,
        ontology_release=mapper.release_id("v1"),
    )
    scope = scope.model_copy(update={"snapshot": pin})
    assert load_active_release(store, scope) == v1
    wrong = factory.pin(
        point=scope.snapshot.point,
        graph_profile_fingerprint=mapper.profile.fingerprint,
        ontology_release="not:published",
    )
    with pytest.raises(ValueError, match="no approved"):
        load_active_release(store, scope.model_copy(update={"snapshot": wrong}))


def test_invalid_fingerprint_fails_before_publication(store):
    v1, _ = versions()
    with pytest.raises(ValueError, match="fingerprint"):
        write(store, v1.model_copy(update={"fingerprint": "tampered"}))
    assert tuple(store._db.temporal.iter_temporal_commits()) == ()


def test_unapproved_release_is_not_policy_even_when_scope_allows_proposals(store):
    v1, _ = versions()
    mapper = OntologyMapper(approval=ApprovalStatus.PROPOSED)
    write(store, v1, mapper)
    scope = scope_at(store, T1, T1).model_copy(update={"approvals": (ApprovalStatus.PROPOSED,)})
    with pytest.raises(ValueError, match="no approved"):
        load_active_release(store, scope)


def test_same_version_across_sources_requires_explicit_release_selection(store):
    v1, _ = versions()
    one, two = OntologyMapper(), OntologyMapper(source_instance="ontology:second")
    write(store, v1, one)
    write(store, v1, two)
    point = scope_at(store, T1, T1).snapshot.point
    factory = GestaltReadSessionFactory(store)
    pin = factory.pin(point=point, graph_profile_fingerprint=one.profile.fingerprint)
    scope = ScopeGrant(
        principal_id="test",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        source_instances=(one.source_instance, two.source_instance),
        collection_ids=(one.collection_id, two.collection_id),
    ).restrict(ScopeRequest(point=point))
    with pytest.raises(ValueError, match="ambiguous active"):
        load_active_release(store, scope)
    pin = factory.pin(
        point=point,
        graph_profile_fingerprint=one.profile.fingerprint,
        ontology_release=two.release_id("v1"),
    )
    assert load_active_release(store, scope.model_copy(update={"snapshot": pin})) == v1
