"""Stage 0 conformance gate: invariants the ontology refactor must preserve.

This suite is deliberately behaviour-level and backend-neutral where possible.
It maps one test group per acceptance invariant in ``EPIC_REFACTOR_ONTO.md``
(Stage 0 / S0-05). Existing slice tests cover the same code in depth; this file
is the compact gate that a simplified implementation must keep passing.
"""

from datetime import timedelta

import pytest

from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import (
    ApprovalStatus,
    GraphWriteBatch,
    ScopeGrant,
    ScopeRequest,
)
from synirmos.core.models import GraphSettings
from synirmos.processing.ontology.artifacts import (
    read_release_artifact,
    validate_release,
    write_release_artifact,
)
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyStatus
from synirmos.processing.ontology.native import NativeOntologyCompiler
from synirmos.processing.ontology.seed import seed_document_ontology
from synirmos.retrieval.retriever import retrieve
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.backends.gestaltdb_writes import WriteConflictError
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.ontology import (
    GraphOntologyContextProvider,
    OntologyMapper,
    load_active_release,
)
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy, WritePolicyError
from tests.test_context import NOW
from tests.test_ontology_compilation import inherited_registry
from tests.test_ontology_persistence import T1, T2, registry_v1, scope_at
from tests.test_ontology_releases import versions, write
from tests.test_retrieval_policy import BODY, curated_graph


@pytest.fixture
def store(tmp_path):
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        yield store


# 1. Exact round-trips -------------------------------------------------------


def test_release_roundtrips_exactly_through_artifacts_and_storage(store, tmp_path):
    release = registry_v1().release("v1", at=T1, created_by="conformance")
    for suffix in (".json", ".toml"):
        path = tmp_path / f"release{suffix}"
        write_release_artifact(release, path)
        assert read_release_artifact(path) == release
    write(store, release)
    assert load_active_release(store, scope_at(store, T1, T1)) == release


# 2. Hierarchy and constraint semantics -------------------------------------


def test_hierarchy_and_constraints_are_inherited_not_flattened():
    registry = inherited_registry()
    assert set(registry.subclasses_of("onto:person")) == {"onto:person", "onto:employee"}
    assert registry.validate_triple("onto:employee", "onto:works_for", "onto:organization")
    assert not registry.validate_triple("onto:organization", "onto:works_for", "onto:person")
    schema = compile_schema(registry.release("v1", at=NOW, created_by="test"))
    assert "onto:employee" in schema.domains.get("onto:works_for")
    assert schema.ranges.get("onto:works_for") == ("onto:organization",)


def test_multiple_allowed_classes_stay_alternatives_not_conjunctions():
    release = seed_document_ontology(at=NOW).release("v1", at=NOW, created_by="test")
    compiled = NativeOntologyCompiler().compile(release)
    assert "ranges:onto:mentions" in compiled.binding.extraction_only_constraints
    for cls in ("onto:person", "onto:organization", "onto:concept", "onto:topic"):
        compiled.schema.check_predicate("onto:mentions", "onto:chunk", cls)


# 3. Aliases, merges, deprecation and version identity ----------------------


def test_merge_keeps_aliases_and_old_releases_unchanged():
    registry = inherited_registry()
    original = registry.release("v1", at=NOW, created_by="one")
    merged, survivor = registry.merge_classes(("onto:person", "onto:organization"), "Actor", at=NOW)
    release = merged.release("v2", at=NOW, created_by="two", supersedes="v1")
    validate_release(release)
    assert survivor.class_id == "onto:actor"
    assert merged.lookup_class("onto:person").status is OntologyStatus.RETIRED
    assert {"Person", "onto:person"} <= set(survivor.aliases)
    assert release.supersedes == "v1"
    assert "onto:person" not in {c.class_id for c in release.classes}
    assert original == registry.release("v1", at=NOW, created_by="one")
    assert "onto:person" in {c.class_id for c in original.classes}


def test_deprecation_is_version_scoped_and_history_stays_resolvable():
    registry, retired = inherited_registry().deprecate_class("onto:employee", at=T2)
    release = registry.release("v2", at=T2, created_by="test", supersedes="v1")
    assert retired.status is OntologyStatus.DEPRECATED
    assert "onto:employee" not in compile_schema(release).allowed_classes
    assert registry.lookup_class("onto:employee").status is OntologyStatus.DEPRECATED


# 4. Repeated and conflicting publication -----------------------------------


def test_repeated_publication_is_idempotent_and_divergence_fails(store):
    release, _ = versions()
    write(store, release)
    before = len(tuple(store._db.temporal.iter_temporal_commits()))
    write(store, release)
    assert len(tuple(store._db.temporal.iter_temporal_commits())) == before
    with pytest.raises(WriteConflictError):
        write(store, release.model_copy(update={"created_by": "different"}))
    assert load_active_release(store, scope_at(store, T1, T1)) == release


# 5. Interrupted publication ------------------------------------------------


def test_interrupted_publication_is_inactive_until_a_complete_retry(store):
    v1, v2 = versions()
    mapper = OntologyMapper()
    write(store, v1, mapper)
    items = list(mapper.project(v2))
    write(store, v2, mapper, items=items[:-1], max_records=1)
    assert load_active_release(store, scope_at(store, T2, T2)) == v1
    write(store, v2, mapper, max_records=1)
    assert load_active_release(store, scope_at(store, T2, T2)) == v2


# 6. Missing, mutated and tampered artifacts --------------------------------


def test_missing_required_member_never_loads_as_a_release(store):
    release, _ = versions()
    mapper = OntologyMapper()
    items = [
        item
        for item in mapper.project(release)
        if not (hasattr(item, "labels") and getattr(item, "labels", ()) == ("OntologyProperty",))
    ]
    write(store, release, mapper, items=items)
    with pytest.raises(ReadIntegrityError, match="exact ontology release"):
        load_active_release(store, scope_at(store, T1, T1))


def test_mutated_member_never_loads_as_the_same_release(store):
    release, _ = versions()
    mapper = OntologyMapper()
    write(store, release, mapper)
    member = next(
        item
        for item in mapper.project(release)
        if hasattr(item, "labels") and getattr(item, "labels", ()) == ("OntologyClass",)
    )
    from synirmos.core.graph import Properties, VersionIntent

    changed = member.model_copy(
        update={
            "properties": Properties(member.properties.to_dict() | {"name": "tampered"}),
            "intent": VersionIntent(version_key="tampered:member"),
        }
    )
    write(store, release, mapper, items=[changed])
    with pytest.raises(ReadIntegrityError, match="member/manifest"):
        load_active_release(store, scope_at(store, T1, T1))


def test_tampered_artifact_file_and_fingerprint_are_rejected(tmp_path):
    release = registry_v1().release("v1", at=T1, created_by="test")
    path = tmp_path / "release.json"
    write_release_artifact(release, path)
    path.write_text(path.read_text(encoding="utf-8").replace('"Person"', '"Human"'))
    with pytest.raises(ValueError):
        read_release_artifact(path)
    with pytest.raises(ValueError, match="fingerprint"):
        validate_release(release.model_copy(update={"fingerprint": "0" * 64}))


# 7. Historical selection and horizons --------------------------------------


def test_historical_selection_and_horizons_never_mix_releases(store):
    v1, v2 = versions()
    mapper = OntologyMapper()
    write(store, v1, mapper)
    write(store, v2, mapper)
    assert load_active_release(store, scope_at(store, T1, T1)) == v1
    assert load_active_release(store, scope_at(store, T2, T2)) == v2
    pin = GestaltReadSessionFactory(store).pin(
        point=scope_at(store, T2, T2).snapshot.point,
        graph_profile_fingerprint=mapper.profile.fingerprint,
        ontology_release=mapper.release_id("v1"),
    )
    pinned = scope_at(store, T2, T2).model_copy(update={"snapshot": pin})
    assert load_active_release(store, pinned) == v1


def test_releases_beyond_the_read_horizon_are_not_visible(store):
    v1, v2 = versions()
    mapper = OntologyMapper()
    write(store, v1, mapper)
    write(store, v2, mapper)
    assert load_active_release(store, scope_at(store, T2, T1)) == v1
    before = T1 - timedelta(days=1)
    with pytest.raises(ValueError, match="no approved"):
        load_active_release(store, scope_at(store, before, before))


def test_same_version_across_sources_needs_an_explicit_release_pin(store):
    release, _ = versions()
    one, two = OntologyMapper(), OntologyMapper(source_instance="ontology:second")
    write(store, release, one)
    write(store, release, two)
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
    pinned = factory.pin(
        point=point,
        graph_profile_fingerprint=one.profile.fingerprint,
        ontology_release=two.release_id("v1"),
    )
    assert load_active_release(store, scope.model_copy(update={"snapshot": pinned})) == release


# 8. Approval and authorization ---------------------------------------------


def test_authorization_denies_publication_and_selection(store):
    release, _ = versions()
    mapper = OntologyMapper()
    denying = WritePolicy(
        principal_id="test",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(mapper.source_instance,),
        collection_ids=("other:collection",),
        approvals=(ApprovalStatus.APPROVED,),
    )
    writer = store.writer(profile=mapper.profile, policy=denying)
    first = next(iter(mapper.project(release)))
    with pytest.raises(WritePolicyError):
        writer.write(
            GraphWriteBatch(
                context=mapper.context(run_id="t", capture_id=release.version),
                entities=(first,),
            )
        )
    write(store, release)
    denied = scope_at(store, T1, T1).model_copy(update={"source_instances": ("other:source",)})
    with pytest.raises(ValueError, match="no approved"):
        load_active_release(store, denied)


def test_unapproved_release_is_never_selected_as_policy(store):
    release, _ = versions()
    mapper = OntologyMapper(approval=ApprovalStatus.PROPOSED)
    write(store, release, mapper)
    scope = scope_at(store, T1, T1).model_copy(update={"approvals": (ApprovalStatus.PROPOSED,)})
    with pytest.raises(ValueError, match="no approved"):
        load_active_release(store, scope)


# 9. Evidence and citation fidelity -----------------------------------------


def test_citations_resolve_to_the_exact_source_bytes(store):
    from synirmos.core.documents import ContentReference, SourceSpan

    release, mapper, scope = curated_graph(store)
    with GestaltReadSessionFactory(store).open(scope) as session:
        result = retrieve(
            "Ada",
            scope,
            reader=session.reader,
            ontology=GraphOntologyContextProvider(),
            expected_release_id=mapper.release_id(release.version),
            max_hops=5,
        )
    assert result["status"] == "complete" and not result["uncited_record_ids"]
    citation = result["citations"][0]
    span = SourceSpan.model_validate(citation["span"])
    assert span.extract(BODY) == citation["quote"].encode()
    assert span.content.digest == ContentReference.from_bytes(BODY).digest


# 10. Inferred versus observed ----------------------------------------------


def test_native_inference_is_not_extraction_approval():
    from gestaltdb.ontology import TYPE_PREDICATE
    from gestaltdb.reasoning.engine import DatalogEngine
    from gestaltdb.reasoning.model import Fact, ReasoningLimits

    release = inherited_registry().release("v1", at=NOW, created_by="test")
    compiled = NativeOntologyCompiler().compile(release)
    result = DatalogEngine().evaluate(
        compiled.native.program,
        [Fact("ada", TYPE_PREDICATE, "onto:employee")],
        limits=ReasoningLimits(),
    )
    assert Fact("ada", TYPE_PREDICATE, "onto:person") in result
    with pytest.raises(ValueError, match="not in extraction schema"):
        compiled.schema.check_class("onto:undeclared")
    with pytest.raises(ValueError, match="range excludes"):
        compiled.schema.check_predicate("onto:works_for", "onto:person", "onto:employee")
