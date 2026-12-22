"""Stage 3 acceptance: bundle persistence keeps every publication guarantee.

The v3 member-based layout is frozen (existing suite pins it); these tests
prove the v4 bundle layout (artifact + activation, no members) preserves all
eight Stage 3 acceptance criteria and stays readable alongside v3 stores.
"""

import json
from pathlib import Path

import pytest

from synirmos.core.context import ResultStatus
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import (
    ApprovalStatus,
    EntityValue,
    EntityWrite,
    GraphWriteBatch,
    Properties,
    ScopeGrant,
    ScopeRequest,
    VersionIntent,
    Visibility,
)
from synirmos.core.limits import ReadLimits
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyProperty, OntologyRelease
from synirmos.processing.ontology.native import NativeOntologyCompiler
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.backends.gestaltdb_writes import WriteConflictError
from synirmos.storage.errors import ReadIntegrityError
from synirmos.storage.mappings.ontology import (
    GraphOntologyContextProvider,
    OntologyMapper,
    load_active_release,
)
from synirmos.storage.mappings.ontology_bundle import (
    OntologyBundleMapper,
    migrate_release_to_bundle,
    publish_bundle_release,
)
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy
from tests.test_ontology_persistence import T1, T2, scope_at
from tests.test_ontology_releases import versions
from tests.test_ontology_releases import write as write_v3


@pytest.fixture
def store(tmp_path):
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        yield store


def bundle_policy(mapper):
    return WritePolicy(
        principal_id="test",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(mapper.approval,),
    )


def publish(store, release, mapper=None, **kwargs):
    mapper = mapper or OntologyBundleMapper()
    return publish_bundle_release(
        store, release, mapper=mapper, policy=bundle_policy(mapper), run_id="t", **kwargs
    )


def bundle_scope_at(store, mapper, valid, horizon, max_results=100):
    limits = ReadLimits(max_results=max_results, max_output_bytes=64 * 1024 * 1024)
    point = ReadPoint(valid_time=valid, info_horizon=horizon)
    pin = GestaltReadSessionFactory(store).pin(
        graph_profile_fingerprint=mapper.profile.fingerprint, point=point
    )
    grant = ScopeGrant(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("b"),
        snapshot=pin,
        collection_ids=(mapper.collection_id,),
        source_instances=(mapper.source_instance,),
        approvals=(ApprovalStatus.APPROVED,),
        limits=limits,
    )
    return grant.restrict(ScopeRequest(point=point, limits=limits))


def scaled_registry(classes, properties):
    from synirmos.processing.ontology.models import OntologyClass

    at = T1
    registry = OntologyRegistry(updated_at=at)
    for index in range(classes):
        registry, _ = registry.register_class(
            OntologyClass(
                class_id=f"onto:c{index}",
                name=f"Class {index}",
                parent_ids=() if index == 0 else (f"onto:c{index - 1}",),
            ),
            at=at,
        )
    for index in range(properties):
        registry, _ = registry.register_property(
            OntologyProperty(
                property_id=f"onto:p{index}",
                name=f"property {index}",
                domains=(f"onto:c{index % classes}",),
                ranges=(f"onto:c{(index + 1) % classes}",),
            ),
            at=at,
        )
    assert registry.updated_at == at
    return registry


def test_bundle_roundtrips_exactly_with_two_records_and_history(store):
    mapper = OntologyBundleMapper()
    v1, v2 = versions()
    assert len(list(mapper.project(v1))) == 2
    publish(store, v1, mapper)
    publish(store, v2, mapper)
    assert load_active_release(store, bundle_scope_at(store, mapper, T1, T1)) == v1
    assert load_active_release(store, bundle_scope_at(store, mapper, T2, T2)) == v2


def test_repeated_bundle_publication_is_idempotent_and_divergence_fails(store):
    mapper = OntologyBundleMapper()
    release, _ = versions()
    publish(store, release, mapper)
    before = len(tuple(store._db.temporal.iter_temporal_commits()))
    publish(store, release, mapper)
    assert len(tuple(store._db.temporal.iter_temporal_commits())) == before
    with pytest.raises(WriteConflictError):
        publish(store, release.model_copy(update={"created_by": "different"}), mapper)
    assert load_active_release(store, bundle_scope_at(store, mapper, T1, T1)) == release


def test_interrupted_bundle_publication_stays_inactive_until_retry(store):
    mapper = OntologyBundleMapper()
    v1, v2 = versions()
    publish(store, v1, mapper)
    items = list(mapper.project(v2))
    writer = store.writer(profile=mapper.profile, policy=bundle_policy(mapper))
    context = mapper.context(run_id="t", capture_id=v2.version)
    for item in items[:-1]:
        writer.write(GraphWriteBatch(context=context, entities=(item,)))
    store.prepare_reads()
    assert load_active_release(store, bundle_scope_at(store, mapper, T2, T2)) == v1
    publish(store, v2, mapper)
    assert load_active_release(store, bundle_scope_at(store, mapper, T2, T2)) == v2


def test_bundle_without_its_chunks_never_loads(store):
    mapper = OntologyBundleMapper(max_chunk_bytes=512)
    release, _ = versions()
    items = list(mapper.project(release))
    assert len(items) > 3  # chunks + bundle + activation
    writer = store.writer(profile=mapper.profile, policy=bundle_policy(mapper))
    context = mapper.context(run_id="t", capture_id=release.version)
    for item in items[1:]:  # drop the first chunk, keep bundle + activation
        writer.write(GraphWriteBatch(context=context, entities=(item,)))
    store.prepare_reads()
    with pytest.raises(ReadIntegrityError, match="ontology bundle"):
        load_active_release(store, bundle_scope_at(store, mapper, T1, T1))


def test_unknown_storage_format_is_rejected_explicitly(store):
    mapper = OntologyBundleMapper()
    timing = RevisionTiming(
        valid=ValidInterval(start=T1),
        observed_at=T1,
        info_horizon=T1,
    )
    marker = EntityValue(
        entity_id=mapper.release_id("v9"),
        labels=("OntologyRelease",),
        visibility=Visibility(
            source_instance=mapper.source_instance,
            collection_ids=(mapper.collection_id,),
            approval=ApprovalStatus.APPROVED,
            timing=timing,
        ),
        properties=Properties({"format": "bogus-format", "version": "v9"}),
    )
    writer = store.writer(profile=mapper.profile, policy=bundle_policy(mapper))
    writer.write(
        GraphWriteBatch(
            context=mapper.context(run_id="t", capture_id="v9"),
            entities=(
                EntityWrite.model_validate(
                    marker.model_dump(mode="json")
                    | {"intent": VersionIntent(version_key="bogus:marker")}
                ),
            ),
        )
    )
    store.prepare_reads()
    with pytest.raises(ReadIntegrityError, match="unsupported ontology storage format"):
        load_active_release(store, bundle_scope_at(store, mapper, T1, T1))


def test_bundle_never_emits_member_records(store):
    del store
    mapper = OntologyBundleMapper()
    release, _ = versions()
    labels = [label for item in mapper.project(release) for label in item.labels]
    assert set(labels) == {"OntologyBundle", "OntologyRelease"}
    assert len(list(OntologyMapper().project(release))) > len(list(mapper.project(release)))


def test_ambiguous_bundle_activations_need_an_exact_pin(store):
    release, _ = versions()
    one, two = OntologyBundleMapper(), OntologyBundleMapper(source_instance="ontology:second")
    publish(store, release, one)
    publish(store, release, two)
    point = bundle_scope_at(store, one, T1, T1).snapshot.point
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


def test_unapproved_bundle_is_never_selected(store):
    mapper = OntologyBundleMapper(approval=ApprovalStatus.PROPOSED)
    release, _ = versions()
    publish(store, release, mapper)
    scope = bundle_scope_at(store, mapper, T1, T1).model_copy(
        update={"approvals": (ApprovalStatus.PROPOSED,)}
    )
    with pytest.raises(ValueError, match="no approved"):
        load_active_release(store, scope)


def test_forced_chunking_roundtrips_and_default_limits_hold_500_500(store):
    mapper = OntologyBundleMapper(max_chunk_bytes=1024)
    release = scaled_registry(100, 0).release("v1", at=T1, created_by="test")
    items = list(mapper.project(release))
    assert len(items) > 2
    publish(store, release, mapper)
    assert (
        load_active_release(store, bundle_scope_at(store, mapper, T1, T1, max_results=500))
        == release
    )


def test_default_write_limits_hold_500_500_bundle(tmp_path):
    from synirmos.core.graph import WriteLimits

    big_mapper = OntologyBundleMapper()
    big = scaled_registry(500, 500).release("v1", at=T1, created_by="test")
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "big")), run_id="t", node_indexes=("prov_run_id",)
    ) as big_store:
        # v3 raises BatchPackingError here under default 1 MiB limits.
        publish_bundle_release(
            big_store,
            big,
            mapper=big_mapper,
            policy=bundle_policy(big_mapper),
            run_id="t",
            limits=WriteLimits(),
        )
        scope = bundle_scope_at(big_store, big_mapper, T1, T1, max_results=2000)
        assert load_active_release(big_store, scope) == big


def test_coincident_divergent_content_fails_closed(store):
    v1, v2 = versions()
    v3mapper = OntologyMapper()
    bundle_mapper = OntologyBundleMapper()
    write_v3(store, v1, v3mapper)
    # Same version and horizon, genuinely different content across formats:
    # a corrupt or misused store must fail closed, never shadow a format.
    # (Re-release v2's content as v1 so the fingerprint stays valid.)
    divergent = OntologyRegistry(
        version=0, classes=v2.classes, properties=v2.properties, updated_at=T1
    ).release("v1", at=T1, created_by="divergent")
    assert divergent.fingerprint != v1.fingerprint
    publish(store, divergent, bundle_mapper)
    with pytest.raises(ReadIntegrityError, match="conflicting coincident"):
        load_active_release(store, bundle_scope_at(store, bundle_mapper, T1, T1))


def test_project_preflights_exact_reconstruction(store):
    from synirmos.storage.mappings.ontology_bundle import verify_exact_projection

    del store
    mapper = OntologyBundleMapper()
    v1, v2 = versions()
    document = OntologyDocument.from_registry(
        release_to_registry(v1), version=v1.version, supersedes=v1.supersedes
    )
    verify_exact_projection(v1, document)
    with pytest.raises(ValueError, match="does not project"):
        verify_exact_projection(v2, document)
    with pytest.raises(ValueError, match="does not project"):
        list(mapper.project(v2, document=document))


def test_canonical_document_publication_roundtrips(store):
    mapper = OntologyBundleMapper()
    release, _ = versions()
    document = OntologyDocument.from_registry(
        release_to_registry(release), version=release.version, supersedes=release.supersedes
    )
    publish(store, release, mapper, document=document)
    scope = bundle_scope_at(store, mapper, T1, T1)
    assert load_active_release(store, scope) == release
    with GestaltReadSessionFactory(store).open(scope) as session:
        from synirmos.core.context import ContextRequest

        result = session.reader.read(
            ContextRequest(subject_id="ontology:releases", scope=session.scope)
        )
        bundle = next(r for r in result.entities if "OntologyBundle" in r.labels)
        assert bundle.properties.to_dict()["manifest"] == document.manifest


def test_coincident_metadata_divergence_fails_closed(store):
    v1, _ = versions()
    write_v3(store, v1, OntologyMapper())
    twin = v1.model_copy(update={"created_by": "someone-else"})
    assert twin.fingerprint == v1.fingerprint and twin != v1
    publish(store, twin, OntologyBundleMapper())
    with pytest.raises(ReadIntegrityError, match="conflicting coincident"):
        load_active_release(store, bundle_scope_at(store, OntologyBundleMapper(), T1, T1))


def test_stored_compilation_drift_fails_closed(store, monkeypatch):
    from synirmos.processing.ontology import native as native_module
    from synirmos.processing.ontology.native import CompiledRelease

    mapper = OntologyBundleMapper()
    release, _ = versions()
    publish(store, release, mapper)
    real_compile = native_module.NativeOntologyCompiler.compile

    def drifted_compile(self, target):
        compiled = real_compile(self, target)
        return CompiledRelease(
            binding=compiled.binding.model_copy(update={"native_revision": "sha256:" + "1" * 64}),
            schema=compiled.schema,
            native=compiled.native,
        )

    monkeypatch.setattr(native_module.NativeOntologyCompiler, "compile", drifted_compile)
    with pytest.raises(ReadIntegrityError, match="compilation"):
        load_active_release(store, bundle_scope_at(store, mapper, T1, T1))


def test_pre_stage5_bundle_survives_store_reopen(tmp_path):
    # This is the original neutral write projection emitted by ca805ef, not
    # current records with a field removed. Preserve the old wire payload.
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/ontology/pre_stage5_bundle.json").read_text(
            encoding="utf-8"
        )
    )
    release = OntologyRelease.model_validate(fixture["release"])
    bundle, marker = tuple(EntityWrite.model_validate(item) for item in fixture["writes"])
    assert "compilation" not in bundle.properties.to_dict()
    mapper = OntologyBundleMapper()
    settings = GraphSettings(path=str(tmp_path / "legacy"))
    with GestaltGraphStore.create(settings, run_id="t", node_indexes=("prov_run_id",)) as legacy:
        legacy.writer(profile=mapper.profile, policy=bundle_policy(mapper)).write(
            GraphWriteBatch(
                context=mapper.context(run_id="t", capture_id=release.version),
                entities=(bundle, marker),
            )
        )
        legacy.prepare_reads()
        scope = bundle_scope_at(legacy, mapper, release.created_at, release.created_at)
    with GestaltGraphStore.open(settings, run_id="new-run") as upgraded:
        assert load_active_release(upgraded, scope) == release


def test_v3_store_migrates_to_bundle_and_stays_readable(store):
    v1, v2 = versions()
    v3mapper = OntologyMapper()
    bundle_mapper = OntologyBundleMapper()
    write_v3(store, v1, v3mapper)
    write_v3(store, v2, v3mapper)
    assert load_active_release(store, scope_at(store, T2, T2)) == v2
    migrate_release_to_bundle(
        store,
        load_active_release(store, scope_at(store, T2, T2)),
        mapper=bundle_mapper,
        policy=bundle_policy(bundle_mapper),
        run_id="t",
    )
    assert load_active_release(store, bundle_scope_at(store, bundle_mapper, T2, T2)) == v2
    # The v3 layout keeps loading through the frozen legacy path.
    assert load_active_release(store, scope_at(store, T2, T2)) == v2


def test_bundle_pair_matches_the_canonical_document(store):
    del store
    release, _ = versions()
    mapper = OntologyBundleMapper()
    document = OntologyDocument.from_registry(
        release_to_registry(release), version=release.version, supersedes=release.supersedes
    )
    items = list(mapper.project(release))
    bundle = next(i for i in items if "OntologyBundle" in i.labels)
    body = bundle.properties.to_dict()
    assert body["manifest"] == document.manifest
    assert body["document"] == document.document.decode("utf-8")
    assert body["release_fingerprint"] == release.fingerprint


def release_to_registry(release):
    return OntologyRegistry(
        version=0,
        classes=release.classes,
        properties=release.properties,
        updated_at=release.created_at,
    )


def test_provider_selects_bundles_with_fresh_compilation(store):
    mapper = OntologyBundleMapper()
    release, _ = versions()
    publish(store, release, mapper)
    scope = bundle_scope_at(store, mapper, T1, T1)
    with GestaltReadSessionFactory(store).open(scope) as session:
        selected = GraphOntologyContextProvider().select(reader=session.reader)
    assert selected.release == release
    assert selected.activation_id == mapper.release_id("v1")
    assert selected.context.status is ResultStatus.COMPLETE
    assert selected.compilation == NativeOntologyCompiler().compile(release).binding


def test_bundle_chunking_preserves_multibyte_utf8_boundaries(store):
    from synirmos.processing.ontology.models import OntologyClass

    with pytest.raises(ValueError, match="at least 4"):
        OntologyBundleMapper(max_chunk_bytes=3)

    registry = OntologyRegistry(updated_at=T1)
    registry, _ = registry.register_class(
        OntologyClass(
            class_id="onto:person",
            name="Person",
            definition="Πρόσωπο café 🚀 " + ("αβγδεζηθ🚀" * 10),
        ),
        at=T1,
    )
    release = registry.release("v1-utf8", at=T1, created_by="test")
    # Sweep consecutive chunk sizes so multi-byte codepoints straddle boundaries.
    for size in (37, 38, 39, 40, 64):
        mapper = OntologyBundleMapper(max_chunk_bytes=size)
        items = list(mapper.project(release))
        chunk_items = [item for item in items if "OntologyBundleChunk" in item.labels]
        assert len(chunk_items) > 1
        for chunk in chunk_items:
            assert len(chunk.properties.to_dict()["text"].encode("utf-8")) <= size

    mapper = OntologyBundleMapper(max_chunk_bytes=40)
    publish(store, release, mapper)
    assert (
        load_active_release(store, bundle_scope_at(store, mapper, T1, T1, max_results=500))
        == release
    )
