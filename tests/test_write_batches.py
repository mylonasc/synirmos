"""Streaming assembly enforces both neutral wire and concrete native byte caps."""

import pytest

from synirmos.core.graph import Properties, VersionIntent, WriteLimits
from synirmos.core.models import CoverageGap, CoverageStatus
from synirmos.storage.backends.gestaltdb_writes import WriteConflictError
from synirmos.storage.batches import BatchPackingError, iter_write_batches
from tests.test_graph_writer import entity
from tests.test_graph_writer import world as writer_world


@pytest.fixture
def world(tmp_path):
    yield from writer_world.__wrapped__(tmp_path)


@pytest.mark.parametrize("overflow", [0, 1])
def test_packed_publication_exact_native_boundary_and_replay(world, overflow):
    writer = world.writer()
    rows = (entity("a"), entity("b", properties=Properties({"name": '雪"\\'})))
    size = writer.encoded_payload_bytes(world.batch(rows))
    batch = world.batch(rows, limits=WriteLimits(max_payload_bytes=size - overflow))
    receipt = writer.write_packed(batch)
    assert len(world.commits()) == 1 + overflow
    assert writer.write_packed(batch) == receipt
    assert len(world.commits()) == 1 + overflow


def test_packed_preflight_rejects_late_oversize_before_publication(world):
    writer = world.writer()
    rows = (entity("a"), entity("b", properties=Properties({"name": "雪" * 2000})))
    size = writer.encoded_payload_bytes(world.batch(rows[1:]))
    with pytest.raises(BatchPackingError):
        writer.write_packed(world.batch(rows, limits=WriteLimits(max_payload_bytes=size - 1)))
    assert world.commits() == []


def test_stream_keeps_valid_prefix_before_oversize(world):
    first = entity("a")
    stream = iter_write_batches(
        [first, entity("b", properties=Properties({"name": "雪" * 2000}))],
        context=world.context(),
        limits=WriteLimits(max_payload_bytes=4096),
    )
    assert next(stream).entities == (first,)
    with pytest.raises(BatchPackingError):
        next(stream)


def test_late_projection_failure_aborts_multiple_commits_and_reopens(world, monkeypatch):
    writer = world.writer()
    batch = world.batch((entity("a"), entity("b"), entity("c")))
    publish = writer._publish
    calls = []

    def fail_after_second(db, rows, metadata, cap):
        publish(db, rows, metadata, cap)
        calls.append(len(rows))
        if len(calls) == 2:
            raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(writer, "_publish", fail_after_second)
        with pytest.raises(RuntimeError, match="interrupted"):
            writer.write_packed(batch, batch_limits=WriteLimits(max_records=1))
    assert calls == [1, 1]
    assert world.commits() == []
    assert all(world.store._db.get_node(row.entity_id) is None for row in batch.entities)
    writer.write_packed(batch, batch_limits=WriteLimits(max_records=2))
    assert [len(commit.versions) for commit in world.commits()] == [2, 1]


def test_packed_mixed_retry_only_audits_new_versions(world):
    writer = world.writer()
    writer.write(world.batch((entity("a"),)))
    writer.write_packed(world.batch((entity("a"), entity("b"))))
    first, second = world.commits()
    assert len(second.versions) == 1
    assert second.versions[0].version_id != first.versions[0].version_id


def test_late_native_conflict_rolls_back_entire_observation(world):
    writer = world.writer()
    writer.write(world.batch((entity("b"),)))
    rows = (entity("a"), entity("b", properties=Properties({"name": "different"})))
    cap = writer.encoded_payload_bytes(world.batch(rows)) - 1
    with pytest.raises(WriteConflictError, match="Retry key"):
        writer.write_packed(world.batch(rows, limits=WriteLimits(max_payload_bytes=cap)))
    assert len(world.commits()) == 1
    assert world.store._db.get_node("document:a") is None
    writer.write_packed(
        world.batch((entity("a"), entity("b")), limits=WriteLimits(max_payload_bytes=cap))
    )
    assert len(world.commits()) == 2


def test_packer_uses_one_batch_plus_lookahead_and_keeps_gaps_explicit(world):
    seen = []
    gap = CoverageGap(
        code="fixture", status=CoverageStatus.PARTIAL, message="missing", source="fixture"
    )

    def source():
        for name in ("a", "b", "c", "d"):
            seen.append(name)
            yield entity(name)
        yield gap

    packed = iter_write_batches(
        source(), context=world.context(), limits=WriteLimits(max_records=2)
    )
    first = next(packed)
    assert len(first.entities) == 2
    assert seen == ["a", "b", "c"]
    rest = list(packed)
    assert rest[0] == gap
    assert len(rest[1].entities) == 2
    assert all(
        len(b.model_dump_json().encode()) <= b.limits.max_payload_bytes for b in (first, rest[1])
    )


def test_native_sizing_prevents_wire_small_native_oversized_publication(world):
    writer = world.writer()
    one = world.batch((entity(),))
    native_size = writer.encoded_payload_bytes(one)
    limits = WriteLimits(max_payload_bytes=native_size + 200)
    records = [entity(str(i)) for i in range(4)]
    batches = list(
        iter_write_batches(
            records,
            context=world.context(),
            limits=limits,
            payload_size=writer.encoded_payload_bytes,
        )
    )
    assert len(batches) == 4
    for batch in batches:
        assert writer.encoded_payload_bytes(batch) <= limits.max_payload_bytes
        writer.write(batch)
    assert len(world.commits()) == 4


@pytest.mark.parametrize("native", [False, True])
def test_complete_oversized_records_fail_instead_of_cutting_content(world, native):
    writer = world.writer()
    record = entity(properties=Properties({"name": "x" * 5000}))
    with pytest.raises(BatchPackingError, match="complete mapping record"):
        list(
            iter_write_batches(
                (record,),
                context=world.context(),
                limits=WriteLimits(max_payload_bytes=1000),
                payload_size=writer.encoded_payload_bytes if native else None,
            )
        )
    assert world.commits() == []


def test_ordered_same_destination_updates_and_duplicate_keys_form_separate_batches(world):
    first = entity()
    second = entity(
        intent=VersionIntent(version_key="a:v2"), properties=Properties({"name": "changed"})
    )
    batches = list(iter_write_batches((first, second, second), context=world.context()))
    assert [len(batch.entities) for batch in batches] == [1, 1, 1]
    for batch in batches:
        world.writer().write(batch)
    assert world.store.current_node(first.entity_id)["name"] == "changed"
    assert len(world.commits()) == 2


def test_empty_and_gap_only_streams_do_not_invent_batches_and_invalid_types_fail(world):
    assert list(iter_write_batches((), context=world.context())) == []
    gap = CoverageGap(
        code="fixture", status=CoverageStatus.PARTIAL, message="missing", source="fixture"
    )
    assert list(iter_write_batches((gap,), context=world.context())) == [gap]
    with pytest.raises(TypeError, match="neutral writes"):
        list(iter_write_batches(("not-a-record",), context=world.context()))


def test_model_copied_invalid_context_is_not_hidden_by_packing(world):
    invalid = world.context().model_copy(update={"operation_id": None})
    with pytest.raises(ValueError):
        list(iter_write_batches((entity(),), context=invalid))


def test_incremental_native_sizer_matches_encoded_payload_bytes_and_custom_callback(world):
    from synirmos.core.graph import RelationshipWrite, WriteOperation

    writer = world.writer()
    ctx = world.context()
    e1 = entity("n1", properties=Properties({"name": "first", "tags": ["a", "b"]}))
    e2 = entity("n2", properties=Properties({"name": "second"}))
    rel = RelationshipWrite(
        relationship_id="r1",
        predicate_id="LINKED",
        source_id=e1.entity_id,
        target_id=e2.entity_id,
        properties=Properties({"weight": 1}),
        visibility=e1.visibility,
        intent=VersionIntent(version_key="r1:v1"),
    )
    retract = entity(
        "n3",
        intent=VersionIntent(version_key="n3:retract", operation=WriteOperation.RETRACT),
    )
    records = [e1, e2, rel, retract]

    # Exact byte equality between incremental sizer and full encoded_payload_bytes
    base, per_record = writer._incremental_encoded_sizer(ctx)
    running = base
    for idx, rec in enumerate(records):
        running += per_record(rec) + (1 if idx > 0 else 0)
        partial = world.batch(
            tuple(r for r in records[: idx + 1] if not isinstance(r, RelationshipWrite)),
            tuple(r for r in records[: idx + 1] if isinstance(r, RelationshipWrite)),
        )
        assert running == writer.encoded_payload_bytes(partial)

    # Identical batch boundaries vs opaque custom payload_size callable
    one_size = writer.encoded_payload_bytes(world.batch((e1,)))
    limits = WriteLimits(max_payload_bytes=one_size * 2)
    fast = list(
        iter_write_batches(
            records, context=ctx, limits=limits, payload_size=writer.encoded_payload_bytes
        )
    )
    opaque = list(
        iter_write_batches(
            records,
            context=ctx,
            limits=limits,
            payload_size=lambda b: writer.encoded_payload_bytes(b),
        )
    )
    assert fast == opaque
