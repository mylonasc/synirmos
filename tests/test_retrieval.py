"""Slice 5 (retrieval): tag-toggle changes traversal without code changes."""

from datetime import UTC, datetime

from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import (
    ApprovalStatus,
    Properties,
    RelationshipWrite,
    VersionIntent,
)
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.retrieval.retriever import retrieve
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider, OntologyMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.write_policy import WritePolicy

NOW = datetime(2026, 11, 28, tzinfo=UTC)
T1 = datetime(2026, 11, 20, tzinfo=UTC)
T2 = datetime(2026, 11, 21, tzinfo=UTC)


def test_tag_toggle_uses_verified_same_pin_policy_and_reports_uncited_fixture(tmp_path):
    from synirmos.core.graph import Visibility

    ontology = OntologyMapper()
    resolved = ResolvedMapper()
    o_policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(ontology.source_instance,),
        collection_ids=(ontology.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    r_policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(resolved.source_instance,),
        collection_ids=(resolved.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    registry = OntologyRegistry(updated_at=T1)
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:person", name="Person"), at=T1
    )
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:organization", name="Organization"), at=T1
    )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id="onto:works_for",
            name="worksFor",
            domains=("onto:person",),
            ranges=("onto:organization",),
            contextualizing=True,
        ),
        at=T1,
    )
    v1 = registry.release("v1", at=T1, created_by="test")
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        o_writer = store.writer(profile=ontology.profile, policy=o_policy)
        o_context = ontology.context(run_id="t", capture_id="v1")
        for batch in iter_write_batches(
            ontology.project(v1), context=o_context, payload_size=o_writer.encoded_payload_bytes
        ):
            o_writer.write(batch)
        # Data: one chunk mentioning Ada, linked to Ada entity, plus worksFor Ada->Acme.
        timing = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
        vis_resolved = Visibility(
            source_instance=resolved.source_instance,
            collection_ids=(resolved.collection_id,),
            approval=ApprovalStatus.APPROVED,
            timing=timing,
        )
        r_writer = store.writer(profile=resolved.profile, policy=r_policy)
        r_context = resolved.context(run_id="t", capture_id="data")
        chunk = resolved.chunk_node("chunk:ada", visibility=vis_resolved)
        ada = resolved.entity(
            "entity:ada",
            "onto:person",
            "Ada",
            ontology_version="v1",
            operation_id="op:1",
            visibility=vis_resolved,
        )
        acme = resolved.entity(
            "entity:acme",
            "onto:organization",
            "Acme",
            ontology_version="v1",
            operation_id="op:1",
            visibility=vis_resolved,
        )
        mention = resolved.mention(
            "chunk:ada",
            "entity:ada",
            ontology_version="v1",
            operation_id="op:1",
            visibility=vis_resolved,
        )
        # worksFor edge needs a profile allowing it; write directly with a test profile.
        from synirmos.core.contracts import ArtifactSpec
        from synirmos.core.graph import WriteContext

        profile = resolved.profile.model_copy(
            update={
                "predicates": ("MENTIONS", "onto:works_for"),
                "mapping": ArtifactSpec(
                    implementation="test:retrieval",
                    implementation_version="1",
                    config_fingerprint=json_fingerprint({}),
                ),
            }
        )
        works = RelationshipWrite(
            relationship_id="edge:works",
            predicate_id="onto:works_for",
            source_id="entity:ada",
            target_id="entity:acme",
            properties=Properties({"ontology_version": "v1"}),
            visibility=vis_resolved,
            intent=VersionIntent(version_key="works:v1:op:1"),
        )
        # Chunk text for lexical entry.
        chunk_textual = chunk.model_copy(
            update={"properties": Properties({"text": "Ada works at Acme"})}
        )
        for batch in iter_write_batches(
            [chunk_textual, ada, acme, mention],
            context=r_context,
            payload_size=r_writer.encoded_payload_bytes,
        ):
            r_writer.write(batch)
        test_writer = store.writer(profile=profile, policy=r_policy)
        test_context = WriteContext(
            run_id="t",
            operation_id="op:test",
            profile_fingerprint=profile.fingerprint,
            mapping=profile.mapping,
        )
        for batch in iter_write_batches(
            [works], context=test_context, payload_size=test_writer.encoded_payload_bytes
        ):
            test_writer.write(batch)
        store.prepare_reads()
        from synirmos.core.graph import ScopeGrant, ScopeRequest
        from synirmos.core.temporal import ReadPoint
        from synirmos.storage.mappings.ontology import load_active_release
        from synirmos.storage.readers import GestaltReadSessionFactory

        def scope_at(valid, horizon):
            point = ReadPoint(valid_time=valid, info_horizon=horizon)
            pin = GestaltReadSessionFactory(store).pin(
                graph_profile_fingerprint=resolved.profile.fingerprint,
                point=point,
            )
            grant = ScopeGrant(
                principal_id="u",
                authorization_fingerprint=json_fingerprint("a"),
                snapshot=pin,
                collection_ids=(resolved.collection_id, ontology.collection_id),
                source_instances=(resolved.source_instance, ontology.source_instance),
                approvals=(ApprovalStatus.APPROVED,),
            )
            return grant.restrict(ScopeRequest(point=point))

        def onto_scope_at(valid, horizon):
            point = ReadPoint(valid_time=valid, info_horizon=horizon)
            pin = GestaltReadSessionFactory(store).pin(
                graph_profile_fingerprint=ontology.profile.fingerprint,
                point=point,
            )
            grant = ScopeGrant(
                principal_id="u",
                authorization_fingerprint=json_fingerprint("a"),
                snapshot=pin,
                collection_ids=(ontology.collection_id,),
                source_instances=(ontology.source_instance,),
                approvals=(ApprovalStatus.APPROVED,),
            )
            return grant.restrict(ScopeRequest(point=point))

        with GestaltReadSessionFactory(store).open(scope_at(NOW, NOW)) as session:
            release = load_active_release(store, onto_scope_at(T1, T1))
            assert compile_schema(release).allowed_predicates == ("onto:works_for",)
            got = retrieve(
                "Ada",
                scope_at(NOW, NOW),
                reader=session.reader,
                ontology=GraphOntologyContextProvider(),
                expected_release_id=ontology.release_id("v1"),
            )
            assert got["chunk_ids"] == ["chunk:ada"]
            assert got["entity_ids"] == ["entity:ada"]
            assert ("entity:ada", "onto:works_for", "entity:acme") in got["traversed"]
            assert got["citations"] == [] and got["status"] == "partial"
            assert got["metrics"]["traversed_edges"] == 1
        # v2 flips the tag off; same retriever code traverses nothing new.
        registry2, _ = registry.register_property(
            OntologyProperty(property_id="onto:mentions", name="mentions"), at=T2
        )
        # Flip contextualizing off via a new release (status unchanged, tag off).
        v2_props = tuple(
            p.model_copy(update={"contextualizing": False})
            if p.property_id == "onto:works_for"
            else p
            for p in v1.properties
        )
        v2 = OntologyRegistry(classes=v1.classes, properties=v2_props, updated_at=T2).release(
            "v2", at=T2, created_by="test", supersedes="v1"
        )
        o_context2 = ontology.context(run_id="t", capture_id="v2")
        for batch in iter_write_batches(
            ontology.project(v2), context=o_context2, payload_size=o_writer.encoded_payload_bytes
        ):
            o_writer.write(batch)
        store.prepare_reads()
        with GestaltReadSessionFactory(store).open(scope_at(NOW, NOW)) as session2:
            release2 = load_active_release(store, onto_scope_at(T2, T2))
            assert release2.version == "v2"
            got2 = retrieve(
                "Ada",
                scope_at(NOW, NOW),
                reader=session2.reader,
                ontology=GraphOntologyContextProvider(),
                expected_release_id=ontology.release_id("v2"),
            )
            assert got2["predicates"] == ()
            assert got2["traversed"] == []
            assert got2["chunk_ids"] == ["chunk:ada"]
