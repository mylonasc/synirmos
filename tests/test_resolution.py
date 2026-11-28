"""Slice 4: conservative resolution with alias-preserving merge/unmerge and idempotent writes."""

from datetime import UTC, datetime

import pytest

from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.resolution import ResolutionMap
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.resolved import MENTIONS, ResolvedMapper
from synirmos.storage.write_policy import WritePolicy

NOW = datetime(2026, 11, 28, tzinfo=UTC)


def visibility(collection):
    from synirmos.core.graph import Visibility

    timing = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
    return Visibility(
        source_instance="resolution:canonical",
        collection_ids=(collection,),
        approval=ApprovalStatus.APPROVED,
        timing=timing,
    )


def test_dedup_merge_unmerge_and_replay_idempotence(tmp_path):
    mapping = ResolutionMap()
    ada, created = mapping.resolve("onto:person", "Ada")
    assert created is True
    again, created_again = mapping.resolve("onto:person", "Ada")
    assert (again, created_again) == (ada, False)
    acme, _ = mapping.resolve("onto:organization", "Acme")
    # Names propose; reviewed decisions control merges.
    with pytest.raises(ValueError, match="reviewed"):
        mapping.merge(ada, acme, reviewed=False)
    mapping.merge(ada, acme, reviewed=True)
    assert mapping.resolve("onto:organization", "Acme")[0] == ada
    mapping.unmerge(ada, acme)
    assert mapping.resolve("onto:organization", "Acme")[0] == acme
    with pytest.raises(ValueError, match="no such merge"):
        mapping.unmerge(ada, acme)
    # Idempotent domain writes: same entity twice → one node, two mentions.
    mapper = ResolvedMapper()
    policy = WritePolicy(
        principal_id="t",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(ApprovalStatus.APPROVED,),
    )
    vis = visibility(mapper.collection_id)
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        writer = store.writer(profile=mapper.profile, policy=policy)
        context = mapper.context(run_id="t", capture_id="op:1")
        chunk_one = mapper.chunk_node("chunk:one", visibility=vis)
        chunk_two = mapper.chunk_node("chunk:two", visibility=vis)
        entity = mapper.entity(
            ada, "onto:person", "Ada", ontology_version="v1", operation_id="op:1", visibility=vis
        )
        first = mapper.mention(
            "chunk:one", ada, ontology_version="v1", operation_id="op:1", visibility=vis
        )
        second = mapper.mention(
            "chunk:two", ada, ontology_version="v1", operation_id="op:1", visibility=vis
        )
        for batch in iter_write_batches(
            [chunk_one, chunk_two, entity, first, second],
            context=context,
            payload_size=writer.encoded_payload_bytes,
        ):
            writer.write(batch)
        assert store.label_counts(("Entity",)) == {"Entity": 1}
        assert sorted(store.neighbors("chunk:one", MENTIONS)) == [ada]
        before = len(tuple(store._db.temporal.iter_temporal_commits()))
        for batch in iter_write_batches(
            [chunk_one, chunk_two, entity, first, second],
            context=context,
            payload_size=writer.encoded_payload_bytes,
        ):
            writer.write(batch)
        assert len(tuple(store._db.temporal.iter_temporal_commits())) == before
        # A deliberate new analysis uses a new operation and adds a version, never rewinds.
        context2 = mapper.context(run_id="t", capture_id="op:2")
        writer.write(
            next(
                iter_write_batches(
                    [
                        mapper.entity(
                            ada,
                            "onto:person",
                            "Ada",
                            ontology_version="v1",
                            operation_id="op:2",
                            visibility=vis,
                        )
                    ],
                    context=context2,
                    payload_size=writer.encoded_payload_bytes,
                )
            )
        )
        assert len(tuple(store._db.temporal.iter_temporal_commits())) == before + 1


def test_resolution_has_no_storage_or_model_imports(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = "import sys\nfrom synirmos.resolution import ResolutionMap\nfor name in sys.modules:\n    assert not name.startswith(('synirmos.storage', 'pygit2', 'gestaltdb')), name\n"
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "src")),
        check=True,
    )
