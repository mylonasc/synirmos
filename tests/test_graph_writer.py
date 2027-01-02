"""Neutral writer conformance against real LMDB; no Git, model or transport."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from gestaltdb.graphdb import GraphDB, Node
from gestaltdb.temporal import as_temporal_instant
from gestaltdb.versioning import NodeVersionWrite
from pydantic import ValidationError

from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.graph import (
    EntityWrite,
    GraphProfile,
    GraphWriteBatch,
    IndexRequirement,
    Properties,
    RelationshipWrite,
    VersionIntent,
    Visibility,
    WriteContext,
    WriteHistoryLimits,
    WriteLimits,
    WriteOperation,
)
from synirmos.core.models import GraphSettings
from synirmos.core.ports.graph import GraphWriter
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.backends.gestaltdb_writes import (
    FORMAT,
    StoredWrite,
    WriteConflictError,
    WriteLimitError,
    native_version_id,
)
from synirmos.storage.errors import GraphClosedError, GraphError, IndexNotReadyError
from synirmos.storage.profiles import ProfileViolationError

VALID = datetime(2026, 11, 1, tzinfo=UTC)
OBSERVED = datetime(2026, 11, 28, tzinfo=UTC)
LATER = OBSERVED + timedelta(hours=1)
HASH = json_fingerprint({})
PREDICATE = "https://example.test/ontology/refersTo"


def visibility(**updates):
    return Visibility(
        **(
            dict(
                source_instance="text:public",
                collection_ids=("collection:notes",),
                timing=RevisionTiming(
                    valid=ValidInterval(start=VALID), observed_at=OBSERVED, info_horizon=OBSERVED
                ),
            )
            | updates
        )
    )


def entity(name="a", **updates):
    return EntityWrite(
        **(
            dict(
                entity_id=f"document:{name}",
                labels=("Document",),
                properties=Properties({"name": name}),
                visibility=visibility(),
                evidence_ids=(f"evidence:{name}",),
                intent=VersionIntent(version_key=f"{name}:v1"),
            )
            | updates
        )
    )


def relationship(**updates):
    return RelationshipWrite(
        **(
            dict(
                relationship_id="relation:ab",
                predicate_id=PREDICATE,
                source_id="document:a",
                target_id="document:b",
                properties=Properties({"name": "ref", "strength": 1}),
                visibility=visibility(),
                evidence_ids=("evidence:ab",),
                intent=VersionIntent(version_key="ab:v1"),
            )
            | updates
        )
    )


@dataclass
class World:
    store: GestaltGraphStore
    profile: GraphProfile
    settings: GraphSettings

    def context(self, **updates):
        return WriteContext(
            **(
                dict(
                    run_id=self.store.run_id,
                    operation_id="operation:ingest",
                    mapping=self.profile.mapping,
                    profile_fingerprint=self.profile.fingerprint,
                )
                | updates
            )
        )

    def batch(self, entities=(), relationships=(), **updates):
        return GraphWriteBatch(
            **(
                dict(context=self.context(), entities=entities, relationships=relationships)
                | updates
            )
        )

    def writer(self, **updates):
        return self.store.writer(**(dict(profile=self.profile) | updates))

    def commits(self):
        return list(self.store._db.temporal.iter_temporal_commits())


@pytest.fixture
def world(tmp_path):
    mapping = ArtifactSpec(
        implementation="test:mapper", implementation_version="1", config_fingerprint=HASH
    )
    profile = GraphProfile(
        profile_id="profile:docs",
        version="1",
        identity_version="neutral-test-v1",
        mapping=mapping,
        labels=("Document", "Section"),
        predicates=(PREDICATE,),
        required_properties=("name",),
        indexes=(
            IndexRequirement(entity_kind="node", property_name="name"),
            IndexRequirement(entity_kind="edge", property_name="strength"),
        ),
        required_capabilities=("temporal", "atomic_history_current"),
    )
    settings = GraphSettings(path=str(tmp_path / "graph"))
    with GestaltGraphStore.create(
        settings, run_id="run:one", node_indexes=("name",), edge_indexes=("strength",)
    ) as store:
        yield World(store, profile, settings)


def seed(world):
    batch = world.batch((entity("a"), entity("b")), (relationship(),))
    world.writer().write(batch)
    return batch


def correction(world, **updates):
    return world.batch(
        (
            entity(
                properties=Properties({"name": "corrected"}),
                intent=VersionIntent(
                    version_key="a:v2",
                    operation=WriteOperation.CORRECT,
                    supersedes_version_id=native_version_id("a:v1"),
                ),
                **updates,
            ),
        ),
        context=world.context(operation_id="operation:correction"),
    )


def retract(write, key):
    timing = RevisionTiming(valid=ValidInterval(start=LATER), observed_at=LATER, info_horizon=LATER)
    return type(write).model_validate(
        write.model_dump(mode="json")
        | {
            "intent": VersionIntent(version_key=key, operation=WriteOperation.RETRACT),
            "visibility": write.visibility.model_copy(update={"timing": timing}),
        }
    )


def test_one_native_commit_contains_mixed_batch_and_exact_source_times(world):
    writer = world.writer()
    assert isinstance(writer, GraphWriter)
    batch = world.batch((entity("a"), entity("b")), (relationship(),))
    receipt = writer.write(batch)
    assert receipt.operation_id == batch.context.operation_id
    assert receipt.version_keys == ("a:v1", "b:v1", "ab:v1")
    (commit,) = world.commits()
    assert len(commit.versions) == 3
    assert "principal_id" not in commit.metadata
    assert "authorization_fingerprint" not in commit.metadata
    assert all(
        version.horizons["knowledge_time"] == as_temporal_instant(OBSERVED)
        for version in commit.versions
    )
    assert (
        world.store._db.temporal.get_node_as_of(
            "document:a", valid_time=VALID, knowledge_horizon=OBSERVED - timedelta(seconds=1)
        )
        is None
    )
    found = world.store.node_as_of("document:a", VALID)
    assert found["name"] == "a"
    assert found["prov_info_horizon"] == OBSERVED.isoformat()
    assert found["prov_visibility"] == entity().visibility.model_dump(mode="json")
    assert world.store.node_as_of("document:a", VALID - timedelta(seconds=1)) is None
    assert world.store.edge_as_of("relation:ab", VALID)["type"] == PREDICATE
    assert world.store.label_counts(("Document",)) == {"Document": 2}
    assert world.store.find_nodes("Document", "name", "a")


def test_replay_after_reopen_and_different_run_does_not_duplicate_or_rewind(world):
    batch = seed(world)
    world.writer().write(correction(world))
    world.store.close()
    with GestaltGraphStore.open(
        world.settings, run_id="run:retry", node_indexes=("name",), edge_indexes=("strength",)
    ) as reopened:
        world.store = reopened
        retry = GraphWriteBatch.model_validate(
            batch.model_dump(mode="json") | {"context": world.context()}
        )
        assert world.writer().write(retry).version_keys == ("a:v1", "b:v1", "ab:v1")
        assert len(world.commits()) == 2
        assert reopened.current_node("document:a")["name"] == "corrected"
        assert reopened.current_node("document:a")["prov_run_id"] == "run:one"
        assert len(reopened.node_history("document:a")) == 2


@pytest.mark.parametrize(
    "updates",
    [
        {"properties": Properties({"name": "different"})},
        {"labels": ("Section",)},
        {"entity_id": "document:different"},
        {"evidence_ids": ("evidence:changed",)},
        {
            "visibility": visibility(
                timing=RevisionTiming(
                    valid=ValidInterval(start=VALID), observed_at=LATER, info_horizon=LATER
                )
            )
        },
    ],
)
def test_same_retry_key_with_changed_payload_or_provenance_fails(world, updates):
    seed(world)
    with pytest.raises(WriteConflictError, match="Retry key"):
        world.writer().write(world.batch((entity(**updates),)))
    assert len(world.commits()) == 1


def test_operation_identity_and_entity_kind_cannot_hide_retry_conflicts(world):
    seed(world)
    with pytest.raises(WriteConflictError, match="Retry key"):
        world.writer().write(
            world.batch((entity(),), context=world.context(operation_id="changed"))
        )
    with pytest.raises(WriteConflictError, match="Retry key"):
        world.writer().write(
            world.batch(relationships=(relationship(intent=VersionIntent(version_key="a:v1")),))
        )


@pytest.mark.parametrize("fault", [RuntimeError, KeyboardInterrupt])
def test_failure_after_history_and_nodes_rolls_back_every_layer_then_replays(
    world, monkeypatch, fault
):
    batch = world.batch((entity("a"), entity("b")), (relationship(),))
    with monkeypatch.context() as guarded:

        def fail(self, edge):
            raise fault("interrupt projection")

        guarded.setattr(GraphDB, "put_edge", fail)
        with pytest.raises(fault, match="interrupt projection"):
            world.writer().write(batch)
    assert world.commits() == []
    assert world.store.current_node("document:a") is None
    assert world.store.current_node("document:b") is None
    assert world.store._db.temporal.get_node_as_of("document:a", valid_time=VALID) is None
    assert world.store._db.get_edge("relation:ab") is None
    world.store.close()
    with GestaltGraphStore.open(
        world.settings, run_id="run:recovery", node_indexes=("name",), edge_indexes=("strength",)
    ) as reopened:
        world.store = reopened
        retry = world.batch(batch.entities, batch.relationships)
        assert world.writer().write(retry).version_keys == ("a:v1", "b:v1", "ab:v1")
        assert len(world.commits()) == 1


def test_writer_owned_record_and_encoded_byte_caps_are_enforced_before_publication(world):
    batch = world.batch((entity("a"), entity("b")))
    with pytest.raises(WriteLimitError, match="max_records"):
        world.writer(limits=WriteLimits(max_records=1)).write(batch)
    wire_size = len(batch.model_dump_json().encode("utf-8"))
    with pytest.raises(WriteLimitError, match="Encoded native"):
        world.writer(limits=WriteLimits(max_payload_bytes=wire_size + 50)).write(batch)
    with pytest.raises(WriteLimitError, match="writer max_payload_bytes"):
        world.writer(limits=WriteLimits(max_payload_bytes=1)).write(batch)
    assert world.commits() == []


def test_caller_limits_and_unsafe_model_copies_are_revalidated(world):
    batch = world.batch((entity(),))
    invalid = batch.model_copy(update={"entities": (entity(), entity())})
    with pytest.raises(ValidationError, match="duplicate version keys"):
        world.writer().write(invalid)
    limited = world.batch((entity(),), limits=WriteLimits(max_records=1))
    invalid = limited.model_copy(update={"entities": (entity(), entity("b"))})
    with pytest.raises(ValidationError, match="max_records"):
        world.writer().write(invalid)
    duplicate_destination = entity(intent=VersionIntent(version_key="another"))
    with pytest.raises(WriteConflictError, match="same logical destination"):
        world.writer().write(world.batch((entity(), duplicate_destination)))
    assert world.commits() == []


@pytest.mark.parametrize(
    "updates, message",
    [
        ({"profile_fingerprint": json_fingerprint("other")}, "profile fingerprint"),
        (
            {
                "mapping": ArtifactSpec(
                    implementation="other", implementation_version="1", config_fingerprint=HASH
                )
            },
            "mapping",
        ),
        ({"run_id": "wrong-run"}, "Single writer"),
    ],
)
def test_context_conflicts_fail_before_native_writes(world, updates, message):
    with pytest.raises(GraphError, match=message):
        world.writer().write(world.batch((entity(),), context=world.context(**updates)))
    assert world.commits() == []


def test_profile_validation_is_wired_to_writer(world):
    for updates in (
        {"labels": ()},
        {"labels": ("Invented",)},
        {"properties": Properties({})},
        {"properties": Properties({"name": "a", "prov_forged": "x"})},
    ):
        with pytest.raises(ProfileViolationError):
            world.writer().write(world.batch((entity(**updates),)))
    with pytest.raises(ProfileViolationError, match="unavailable"):
        world.writer(
            profile=world.profile.model_copy(update={"required_capabilities": ("native-ann",)})
        )
    assert world.commits() == []


@pytest.mark.parametrize("history", [False, True])
def test_unmanaged_existing_data_is_rejected_not_silently_migrated(world, history):
    db = world.store._db
    db.put_node(Node("document:a", properties={"unmanaged": True}))
    if history:
        db.temporal.put_node_version(Node("document:a"), valid=(VALID, None))
    with pytest.raises(WriteConflictError, match="format|projection"):
        world.writer().write(world.batch((entity(),)))
    assert db.get_node("document:a").properties == {"unmanaged": True}


def test_missing_and_retracted_endpoints_cannot_publish_partial_batches(world):
    with pytest.raises(WriteConflictError, match="endpoint"):
        world.writer().write(world.batch((entity(),), (relationship(),)))
    assert world.commits() == []
    seed(world)
    world.writer().write(world.batch((retract(entity("b"), "b:retract"),)))
    edge = relationship(intent=VersionIntent(version_key="ab:v2"))
    with pytest.raises(WriteConflictError, match="endpoint"):
        world.writer().write(world.batch(relationships=(edge,)))
    assert len(world.commits()) == 2


def test_node_retraction_keeps_audit_and_never_cascades_to_incident_edges(world):
    original = seed(world)
    retired = retract(entity(), "a:retract")
    world.writer().write(world.batch((retired,)))
    projection = world.store._db.get_node("document:a")
    assert projection.labels == ()
    assert "name" not in projection.properties
    assert projection.properties["prov_operation"] == "retract"
    assert world.store._db.get_edge("relation:ab") is not None
    assert world.store._db.temporal.get_node_as_of("document:a", valid_time=LATER) is None
    assert world.store.node_as_of("document:a", VALID)["name"] == "a"
    last = world.commits()[-1]
    raw = last.metadata["synirmos_graph"]["intents"][native_version_id("a:retract")]
    assert StoredWrite.model_validate_json(raw).write.properties.to_dict() == {"name": "a"}
    world.writer().write(world.batch((retired,)))
    world.writer().write(original)  # does not resurrect node/projection
    assert len(world.commits()) == 2
    assert world.store._db.get_node("document:a").labels == ()


def test_edge_retraction_retains_domain_payload_and_replay_cannot_resurrect_it(world):
    original = seed(world)
    retired = retract(relationship(), "ab:retract")
    world.writer().write(world.batch(relationships=(retired,)))
    assert world.store._db.get_edge("relation:ab") is None
    assert world.store.edge_as_of("relation:ab", VALID)["type"] == PREDICATE
    world.writer().write(original)
    assert world.store._db.get_edge("relation:ab") is None
    assert len(world.commits()) == 2


def test_retraction_must_keep_last_payload_and_native_correction_requires_real_target(world):
    seed(world)
    with pytest.raises(WriteConflictError, match="last destination payload"):
        world.writer().write(
            world.batch((retract(entity(properties=Properties({"name": "forged"})), "bad"),))
        )
    with pytest.raises(WriteConflictError, match="last destination payload"):
        world.writer().write(world.batch((retract(entity("unknown"), "unknown:retract"),)))
    bad = entity(
        intent=VersionIntent(
            version_key="bad-correction",
            operation=WriteOperation.CORRECT,
            supersedes_version_id=native_version_id("missing"),
        )
    )
    with pytest.raises(ValueError, match="does not exist"):
        world.writer().write(world.batch((bad,)))
    assert len(world.commits()) == 1


@pytest.mark.parametrize(
    "limits", [WriteHistoryLimits(max_versions=1), WriteHistoryLimits(max_payload_bytes=1)]
)
def test_cumulative_history_admission_caps_stop_without_publishing(world, limits):
    batch = seed(world)
    with pytest.raises(WriteLimitError, match="history"):
        world.writer(history_limits=limits).write(batch)
    assert len(world.commits()) == 1


def test_sibling_audits_reuse_one_validated_commit_without_detaching(world, monkeypatch):
    batch = seed(world)
    calls = []
    from gestaltdb.temporal_engine import TemporalEngine

    read = TemporalEngine.get_temporal_commit_metadata

    def count(self, commit_id, **kwargs):
        calls.append(commit_id)
        return read(self, commit_id, **kwargs)

    def unexpected(*args, **kwargs):
        pytest.fail("metadata-only admission should not detach commit payloads")

    monkeypatch.setattr(TemporalEngine, "get_temporal_commit_metadata", count)
    monkeypatch.setattr(TemporalEngine, "get_temporal_commit", unexpected)
    world.writer().write(batch)
    assert calls == [world.commits()[0].commit_id]


def test_missing_indexes_fail_explicitly_and_borrowed_writer_invalidates_on_close(
    world, monkeypatch
):
    writer = world.writer()
    with monkeypatch.context() as guarded:
        stats = world.store._db.index_statistics()
        guarded.setattr(
            GraphDB, "index_statistics", lambda self: stats | {"indexed_edge_properties": ()}
        )
        with pytest.raises(IndexNotReadyError):
            writer.write(world.batch((entity(),)))
    world.store.close()
    with pytest.raises(GraphClosedError):
        writer.write(world.batch((entity(),)))


def test_empty_batch_is_noop_and_non_lmdb_is_explicitly_unsupported(world, monkeypatch):
    assert world.writer().write(world.batch()).version_keys == ()
    assert world.commits() == []
    manifest = world.store._db.manifest
    monkeypatch.setattr(
        type(world.store._db),
        "manifest",
        property(lambda self: manifest | {"backend": {"name": "leveldb"}}),
    )
    with pytest.raises(GraphError, match="only on verified LMDB"):
        world.writer()


def test_native_payload_and_audit_must_agree_even_with_valid_native_commit(world):
    audit = StoredWrite(context=world.context(), write=entity())
    world.store._db.temporal.commit_versions(
        [
            NodeVersionWrite.assertion(
                Node("document:a", properties={"name": "forged"}),
                (VALID, None),
                version_id=audit.version_id,
            )
        ],
        metadata={
            "synirmos_graph": {
                "format": FORMAT,
                "intents": {audit.version_id: audit.model_dump_json()},
            }
        },
    )
    with pytest.raises(WriteConflictError, match="audit payload disagree"):
        world.writer().write(world.batch((entity(),)))


@pytest.mark.parametrize("knowledge_time", [None, LATER])
def test_stamped_audit_requires_the_exact_native_horizon(world, knowledge_time):
    audit = StoredWrite(context=world.context(), write=entity(), knowledge_stamped=True)
    world.store._db.temporal.commit_versions(
        [
            NodeVersionWrite.assertion(
                audit.entity(),
                (VALID, None),
                version_id=audit.version_id,
                knowledge_time=knowledge_time,
            )
        ],
        metadata={
            "synirmos_graph": {
                "format": FORMAT,
                "intents": {audit.version_id: audit.model_dump_json()},
            }
        },
    )
    with pytest.raises(WriteConflictError, match="audit payload disagree"):
        world.writer().write(world.batch((entity(),)))


def test_legacy_unstamped_write_retries_without_rewriting_history(world):
    legacy = StoredWrite(context=world.context(), write=entity())
    with world.store._db.transaction() as transaction:
        transaction.temporal.commit_versions(
            [legacy.native()],
            metadata={
                "synirmos_graph": {
                    "format": FORMAT,
                    "intents": {
                        legacy.version_id: legacy.model_dump_json(exclude={"knowledge_stamped"}),
                    },
                }
            },
        )
        transaction.put_node(legacy.entity())
    world.writer().write(world.batch((entity(),)))
    (commit,) = world.commits()
    assert not commit.versions[0].horizons
    world.writer().write(correction(world))
    assert len(world.commits()) == 2
    assert world.commits()[1].versions[0].horizons["knowledge_time"] == as_temporal_instant(
        OBSERVED
    )


@pytest.mark.parametrize("raw", [None, "not valid JSON"])
def test_missing_or_invalid_native_audit_fails_closed(world, raw):
    audit = StoredWrite(context=world.context(), write=entity())
    intents = {} if raw is None else {audit.version_id: raw}
    world.store._db.temporal.commit_versions(
        [audit.native()], metadata={"synirmos_graph": {"format": FORMAT, "intents": intents}}
    )
    with pytest.raises(WriteConflictError, match="audit payload"):
        world.writer().write(world.batch((entity(),)))


def test_required_profile_index_is_checked_even_if_not_an_owner_default(world):
    profile = world.profile.model_copy(
        update={"indexes": (IndexRequirement(entity_kind="node", property_name="missing"),)}
    )
    batch = world.batch((entity(),), context=world.context(profile_fingerprint=profile.fingerprint))
    with pytest.raises(IndexNotReadyError, match="Required profile index"):
        world.writer(profile=profile).write(batch)
    assert world.commits() == []


def test_caller_encoded_payload_cap_is_not_overridden_by_writer_default(world):
    batch = world.batch((entity(), entity("b")))
    batch = world.batch(
        batch.entities,
        limits=WriteLimits(max_payload_bytes=len(batch.model_dump_json().encode("utf-8")) + 200),
    )
    with pytest.raises(WriteLimitError, match="Encoded native"):
        world.writer().write(batch)
    assert world.commits() == []


def test_relationship_correction_changes_endpoints_without_losing_native_history(world):
    seed(world)
    changed = relationship(
        target_id="document:a",
        properties=Properties({"name": "corrected relation"}),
        intent=VersionIntent(
            version_key="ab:v2",
            operation=WriteOperation.CORRECT,
            supersedes_version_id=native_version_id("ab:v1"),
        ),
    )
    world.writer().write(world.batch(relationships=(changed,)))
    assert world.store._db.get_edge("relation:ab").target == "document:a"
    history = world.store._db.temporal.history()
    original = history.get_edge_version(native_version_id("ab:v1"))
    corrected = history.get_edge_version(native_version_id("ab:v2"))
    assert original.edge.target == "document:b"
    assert corrected.edge.target == "document:a"
    assert corrected.supersedes_version_id == original.version_id
    assert len(world.commits()) == 2


@pytest.mark.parametrize("batch_size", [1, 8, 32])
def test_commit_growth_is_per_batch_and_replay_adds_no_commits(world, batch_size):
    batches = [
        world.batch(tuple(entity(str(index)) for index in range(start, start + batch_size)))
        for start in range(0, 32, batch_size)
    ]
    writer = world.writer()
    for batch in batches:
        writer.write(batch)
    assert len(world.commits()) == 32 // batch_size
    assert sum(len(commit.versions) for commit in world.commits()) == 32
    for batch in reversed(batches):
        writer.write(batch)
    assert len(world.commits()) == 32 // batch_size


def test_write_admission_batches_destination_and_endpoint_history_lookups(world, monkeypatch):
    from gestaltdb.temporal_engine import TemporalEngine

    world.writer().write(world.batch((entity("a"), entity("b"), entity("c")), (relationship(),)))
    node_batches: list[tuple[str, ...]] = []
    edge_batches: list[tuple[str, ...]] = []
    orig_node_batch = TemporalEngine.iter_node_versions_batch
    orig_edge_batch = TemporalEngine.iter_edge_versions_batch

    def track_node_batch(self, logical_ids, **kwargs):
        batch = tuple(logical_ids)
        node_batches.append(batch)
        return orig_node_batch(self, batch, **kwargs)

    def track_edge_batch(self, logical_ids, **kwargs):
        batch = tuple(logical_ids)
        edge_batches.append(batch)
        return orig_edge_batch(self, batch, **kwargs)

    def unexpected_single(*args, **kwargs):
        pytest.fail("write admission must batch destination and endpoint history lookups")

    monkeypatch.setattr(TemporalEngine, "iter_node_versions_batch", track_node_batch)
    monkeypatch.setattr(TemporalEngine, "iter_edge_versions_batch", track_edge_batch)
    monkeypatch.setattr(TemporalEngine, "iter_node_versions", unexpected_single)
    monkeypatch.setattr(TemporalEngine, "iter_edge_versions", unexpected_single)

    rel_bc = relationship(
        relationship_id="relation:bc",
        source_id="document:b",
        target_id="document:c",
        intent=VersionIntent(version_key="bc:v1"),
    )
    updated_a = entity(
        "a",
        properties=Properties({"name": "a-updated"}),
        intent=VersionIntent(
            version_key="a:v2",
            operation=WriteOperation.CORRECT,
            supersedes_version_id=native_version_id("a:v1"),
        ),
    )
    world.writer().write(world.batch((updated_a, entity("d")), (rel_bc,)))

    assert node_batches == [
        ("document:a", "document:d"),
        ("document:b", "document:c"),
    ]
    assert edge_batches == [("relation:bc",)]
    assert world.store.current_node("document:a")["name"] == "a-updated"
    assert world.store.current_node("document:d")["name"] == "d"
    assert world.store._db.get_edge("relation:bc") is not None


def test_neutral_admission_never_repairs_stale_indexes(world, monkeypatch):
    db = world.store._db
    db.temporal.commit_versions(
        [NodeVersionWrite.assertion(Node("unrelated"), (VALID, None))], index_mode="defer"
    )
    stale = db.stale_indexes()
    assert stale
    monkeypatch.setattr(
        GraphDB,
        "rebuild_deferred_indexes",
        lambda self: pytest.fail("hidden writer admission repair"),
    )
    with pytest.raises(IndexNotReadyError, match="prepare_reads"):
        world.writer().write(world.batch((entity(),)))
    assert db.stale_indexes() == stale


def test_verify_version_avoids_native_entity_rebuild_for_stamped_audits(world, monkeypatch):
    from synirmos.storage.backends import gestaltdb_writes as gw

    world.writer().write(world.batch((entity("a"),)))
    (version,) = world.store._db.temporal.iter_node_versions("document:a")
    metadata = world.store._db.temporal.get_temporal_commit_metadata(version.commit_id)
    assert metadata is not None
    raw = metadata["synirmos_graph"]["intents"][version.version_id]
    audit = gw.StoredWrite.model_validate_json(raw)
    assert audit.entity_digest is not None

    monkeypatch.setattr(
        gw.StoredWrite,
        "native",
        lambda self: pytest.fail(
            "_verify_version must not rebuild native write for stamped audits"
        ),
    )
    gw._verify_version(audit, version)
    with pytest.raises(WriteConflictError, match="disagree"):
        gw._verify_version(audit, version.__class__(**{**version.__dict__, "logical_id": "other"}))


def test_canonical_json_fast_path_preserves_strict_validation():
    from pydantic import ValidationError

    from synirmos.core.contracts import canonical_json

    assert canonical_json({"b": [1, 2.5, True, None, "x"], "a": {}}) == (
        '{"a":{},"b":[1,2.5,true,null,"x"]}'
    )
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError, match="JSON compliant"):
            canonical_json(bad)
    for bad in ((1, 2), {1: "a"}, b"raw"):
        with pytest.raises(ValidationError):
            canonical_json(bad)  # type: ignore[arg-type]
    deep: object = 1
    for _ in range(70):
        deep = [deep]
    assert canonical_json(deep).startswith("[" * 70)  # type: ignore[arg-type]
