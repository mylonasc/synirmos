"""Streaming assembly enforces both neutral wire and concrete native byte caps."""

import pytest

from synirmos.core.graph import Properties, VersionIntent, WriteLimits
from synirmos.core.models import CoverageGap, CoverageStatus
from synirmos.storage.batches import BatchPackingError, iter_write_batches
from tests.test_graph_writer import entity
from tests.test_graph_writer import world as writer_world


@pytest.fixture
def world(tmp_path):
    yield from writer_world.__wrapped__(tmp_path)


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
