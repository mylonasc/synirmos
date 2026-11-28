"""Slice 1: ontology releases persist as data with horizon-enforced reads."""

from datetime import UTC, datetime

from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus, GraphWriteBatch
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import ReadPoint
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyClass
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.ontology import OntologyMapper, load_active_release
from synirmos.storage.ontology import ontology_profile
from synirmos.storage.write_policy import WritePolicy

T1 = datetime(2026, 11, 20, tzinfo=UTC)
T2 = datetime(2026, 11, 21, tzinfo=UTC)


def registry_v1():
    registry = OntologyRegistry(updated_at=T1)
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:person", name="Person"), at=T1
    )
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:organization", name="Organization"), at=T1
    )
    registry, _ = registry.register_property(
        __import__(
            "synirmos.processing.ontology.models", fromlist=["OntologyProperty"]
        ).OntologyProperty(
            property_id="onto:works_for",
            name="worksFor",
            domains=("onto:person",),
            ranges=("onto:organization",),
            contextualizing=True,
        ),
        at=T1,
    )
    return registry


def scope_at(store, valid, horizon):
    from synirmos.core.graph import ScopeGrant, ScopeRequest, SnapshotPin

    mapper = OntologyMapper()
    point = ReadPoint(valid_time=valid, info_horizon=horizon)
    pin = SnapshotPin(
        database_id="test:onto",
        snapshot_id="s:1",
        provenance_fingerprint=json_fingerprint("p"),
        graph_profile_fingerprint=ontology_profile().fingerprint,
        point=point,
    )
    grant = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=(mapper.collection_id,),
        source_instances=(mapper.source_instance,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    return grant.restrict(ScopeRequest(point=point))


def write_release(store, release, mapper, policy):
    writer = store.writer(profile=mapper.profile, policy=policy)
    context = mapper.context(run_id="t", capture_id=release.version)
    for batch in iter_write_batches(
        mapper.project(release), context=context, payload_size=writer.encoded_payload_bytes
    ):
        writer.write(batch)
    store.prepare_reads()


def test_full_ontology_roundtrip(tmp_path):
    mapper = OntologyMapper()
    policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    v1 = registry_v1().release("v1", at=T1, created_by="test")
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        write_release(store, v1, mapper, policy)
        old = load_active_release(store, scope_at(store, T1, T1))
        assert old.version == "v1" and {c.class_id for c in old.classes} == {
            "onto:person",
            "onto:organization",
        }
        assert compile_schema(old).allowed_predicates == ("onto:works_for",)
        # v2: add concept, deprecate organization, remove property via retraction.
        registry = registry_v1()
        registry, _ = registry.register_class(
            OntologyClass(class_id="onto:concept", name="Concept"), at=T2
        )
        registry, _ = registry.deprecate_class("onto:organization", at=T2)
        v2 = registry.release("v2", at=T2, created_by="test", supersedes="v1")
        v2 = v2.model_copy(update={"properties": ()})
        write_release(store, v2, mapper, policy)
        writer = store.writer(profile=mapper.profile, policy=policy)
        context = mapper.context(run_id="t", capture_id="v2-retract")
        for batch in iter_write_batches(
            mapper.retract_removed(v1, v2, at=T2),
            context=context,
            payload_size=writer.encoded_payload_bytes,
        ):
            if isinstance(batch, GraphWriteBatch):
                writer.write(batch)
        store.prepare_reads()
        still_old = load_active_release(store, scope_at(store, T1, T1))
        assert {c.class_id for c in still_old.classes} == {"onto:person", "onto:organization"}
        assert compile_schema(still_old).allowed_classes == ("onto:organization", "onto:person")
        new = load_active_release(store, scope_at(store, T2, T2))
        assert "onto:concept" in {c.class_id for c in new.classes}
        assert compile_schema(new).allowed_predicates == ()
        assert compile_schema(new).allowed_classes == ("onto:concept", "onto:person")
        # Future observation with old valid time stays invisible at the old horizon.
        from synirmos.core.graph import (
            EntityWrite,
            Properties,
            VersionIntent,
            Visibility,
        )
        from synirmos.core.temporal import RevisionTiming, ValidInterval

        timing = RevisionTiming(valid=ValidInterval(start=T1), observed_at=T2, info_horizon=T2)
        visibility = Visibility(
            source_instance=mapper.source_instance,
            collection_ids=(mapper.collection_id,),
            approval=ApprovalStatus.APPROVED,
            timing=timing,
        )
        future = EntityWrite(
            entity_id="ontology:class:onto:future",
            labels=("OntologyClass",),
            properties=Properties({"class_id": "onto:future", "name": "Future"}),
            visibility=visibility,
            intent=VersionIntent(version_key="future:1"),
        )
        from synirmos.core.graph import WriteContext

        ctx = WriteContext(
            run_id="t",
            operation_id="op:future",
            profile_fingerprint=mapper.profile.fingerprint,
            mapping=mapper.profile.mapping,
        )
        writer.write(GraphWriteBatch(context=ctx, entities=(future,)))
        store.prepare_reads()
        assert "onto:future" not in {
            c.class_id for c in load_active_release(store, scope_at(store, T1, T1)).classes
        }
        assert "onto:future" in {
            c.class_id for c in load_active_release(store, scope_at(store, T2, T2)).classes
        }
