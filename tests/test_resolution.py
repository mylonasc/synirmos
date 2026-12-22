"""Slice 4: conservative qualified resolution with reviewed reversible merges."""

from datetime import UTC, datetime

import pytest

from synirmos.core.contracts import json_fingerprint
from synirmos.core.extraction import ReviewDecision
from synirmos.core.graph import ApprovalStatus
from synirmos.core.models import GraphSettings
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.resolution import ResolutionMap
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.resolved import MENTIONS, ResolvedMapper
from synirmos.storage.write_policy import WritePolicy

NOW = datetime(2026, 11, 28, tzinfo=UTC)


def review(decision_id="review:1", status=ApprovalStatus.APPROVED):
    return ReviewDecision(
        decision_id=decision_id,
        actor_id="reviewer:one",
        decided_at=NOW,
        status=status,
        rationale="human reviewed",
    )


def visibility(collection):
    from synirmos.core.graph import Visibility

    timing = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
    return Visibility(
        source_instance="resolution:canonical",
        collection_ids=(collection,),
        approval=ApprovalStatus.APPROVED,
        timing=timing,
    )


def test_same_spelling_with_different_qualified_mentions_stays_distinct():
    mapping = ResolutionMap()
    ada_one, created_one = mapping.resolve("docs:test:chunk:1:0", "onto:person", "Ada")
    ada_two, created_two = mapping.resolve("docs:test:chunk:2:0", "onto:person", "Ada")
    assert created_one and created_two and ada_one != ada_two
    assert mapping.candidates("onto:person", "Ada") == tuple(sorted((ada_one, ada_two)))
    assert mapping.candidates("onto:person", "  ADA ") == mapping.candidates("onto:person", "Ada")


def test_same_qualified_mention_replays_and_records_alias_variants():
    mapping = ResolutionMap()
    entity, created = mapping.resolve("docs:test:chunk:1:0", "onto:person", "Ada")
    assert created is True
    again, created_again = mapping.resolve("docs:test:chunk:1:0", "onto:person", "Ada")
    assert (again, created_again) == (entity, False)
    variant, created_variant = mapping.resolve(
        "docs:test:chunk:1:0", "onto:person", "Ada  Lovelace"
    )
    assert (variant, created_variant) == (entity, False)
    assert mapping.candidates("onto:person", "ada lovelace") == (entity,)


def test_mention_ids_must_be_qualified_and_classes_stable():
    mapping = ResolutionMap()
    with pytest.raises(ValueError, match="qualified"):
        mapping.resolve("bare-name", "onto:person", "Ada")
    with pytest.raises(ValueError, match="nonblank"):
        mapping.resolve("docs:test:1", "onto:person", "  ")
    entity, _ = mapping.resolve("docs:test:1", "onto:person", "Ada")
    with pytest.raises(ValueError, match="different class"):
        mapping.resolve("docs:test:1", "onto:organization", "Ada")
    assert mapping.resolve("docs:test:1", "onto:person", "Ada")[0] == entity


def test_merges_require_approved_review_and_replay_idempotently():
    mapping = ResolutionMap()
    ada, _ = mapping.resolve("docs:test:1", "onto:person", "Ada")
    acme, _ = mapping.resolve("docs:test:2", "onto:organization", "Acme")
    with pytest.raises(ValueError, match="ReviewDecision"):
        mapping.merge(ada, acme, review="approved")
    with pytest.raises(ValueError, match="approved"):
        mapping.merge(ada, acme, review=review(status=ApprovalStatus.REJECTED))
    with pytest.raises(ValueError, match="unknown"):
        mapping.merge(ada, "entity:missing", review=review())
    assert mapping.merge(ada, ada, review=review()) == ada
    assert mapping.merge(ada, acme, review=review()) == ada
    assert mapping.merge(ada, acme, review=review()) == ada
    assert mapping.resolve("docs:test:2", "onto:organization", "Acme")[0] == ada
    assert mapping.candidates("onto:organization", "Acme") == (ada,)


def test_unmerge_restores_alias_added_during_merge_without_leaking():
    mapping = ResolutionMap()
    alice, _ = mapping.resolve("docs:test:alice", "class", "Alice")
    bob, _ = mapping.resolve("docs:test:bob", "class", "Bob Smith")
    mapping.merge(alice, bob, review=review("merge:1"))
    assert mapping.resolve("docs:test:bob", "class", "Bob  Smith")[0] == alice
    mapping.unmerge(alice, bob, review=review("unmerge:1"))
    assert mapping.resolve("docs:test:bob", "class", "Bob  Smith")[0] == bob
    assert mapping.candidates("class", "bob smith") == (bob,)
    assert mapping.candidates("class", "alice") == (alice,)
    with pytest.raises(ValueError, match="no such merge"):
        mapping.unmerge(alice, bob, review=review("unmerge:2"))


def test_new_qualified_mention_with_same_name_does_not_auto_merge():
    mapping = ResolutionMap()
    alice, _ = mapping.resolve("docs:test:alice", "class", "Alice")
    bob, _ = mapping.resolve("docs:test:bob", "class", "Bob Smith")
    mapping.merge(alice, bob, review=review())
    other, created = mapping.resolve("docs:test:bob:second", "class", "Bob Smith")
    assert created and other not in (alice, bob)
    assert mapping.candidates("class", "Bob Smith") == tuple(sorted((alice, other)))
    mapping.unmerge(alice, bob, review=review("unmerge:1"))
    assert mapping.candidates("class", "Bob Smith") == tuple(sorted((bob, other)))


def test_nested_merges_allow_independent_unmerge_but_chain_requires_order():
    mapping = ResolutionMap()
    survivor, _ = mapping.resolve("docs:test:a", "class", "A")
    first, _ = mapping.resolve("docs:test:b", "class", "B")
    second, _ = mapping.resolve("docs:test:c", "class", "C")
    mapping.merge(survivor, first, review=review("m1"))
    mapping.merge(survivor, second, review=review("m2"))
    assert mapping.resolve("docs:test:b", "class", "B")[0] == survivor
    mapping.unmerge(survivor, first, review=review("u1"))
    assert mapping.resolve("docs:test:b", "class", "B")[0] == first
    assert mapping.resolve("docs:test:c", "class", "C")[0] == survivor
    mapping.unmerge(survivor, second, review=review("u2"))
    assert mapping.resolve("docs:test:c", "class", "C")[0] == second

    chained = ResolutionMap()
    outer, _ = chained.resolve("docs:test:a", "class", "A")
    middle, _ = chained.resolve("docs:test:b", "class", "B")
    chained.merge(outer, middle, review=review("m1"))
    top, _ = chained.resolve("docs:test:top", "class", "Top")
    chained.merge(top, outer, review=review("m2"))
    inner, _ = chained.resolve("docs:test:c", "class", "C")
    # Absorbed-into-absorbed and survivor-retired merges fail explicitly while chained.
    with pytest.raises(ValueError, match="itself merged"):
        chained.merge(outer, inner, review=review("m3"))
    with pytest.raises(ValueError, match="itself merged"):
        chained.merge(middle, inner, review=review("m4"))
    with pytest.raises(ValueError, match="outer merge first"):
        chained.unmerge(outer, middle, review=review("u1"))
    chained.unmerge(top, outer, review=review("u2"))
    chained.unmerge(outer, middle, review=review("u3"))
    assert chained.resolve("docs:test:b", "class", "B")[0] == middle
    chained.merge(outer, inner, review=review("m5"))
    assert chained.resolve("docs:test:c", "class", "C")[0] == outer


def test_resolution_state_survives_restart_and_replay():
    mapping = ResolutionMap()
    ada, _ = mapping.resolve("docs:test:1", "onto:person", "Ada")
    acme, _ = mapping.resolve("docs:test:2", "onto:organization", "Acme")
    mapping.merge(ada, acme, review=review("merge:1"))
    state = mapping.to_state()
    restarted = ResolutionMap.from_state(state)
    assert restarted.resolve("docs:test:2", "onto:organization", "Acme")[0] == ada
    assert restarted.candidates("onto:organization", "Acme") == (ada,)
    assert restarted.merge(ada, acme, review=review("merge:1")) == ada
    restarted.unmerge(ada, acme, review=review("unmerge:1"))
    assert restarted.resolve("docs:test:2", "onto:organization", "Acme")[0] == acme
    with pytest.raises(ValueError, match="unsupported"):
        ResolutionMap.from_state({"format": "resolution-map-v1"})


def test_dedup_merge_unmerge_and_replay_idempotence(tmp_path):
    mapping = ResolutionMap()
    ada, created = mapping.resolve("docs:test:ada:1", "onto:person", "Ada")
    assert created is True
    again, created_again = mapping.resolve("docs:test:ada:1", "onto:person", "Ada")
    assert (again, created_again) == (ada, False)
    acme, _ = mapping.resolve("docs:test:acme:1", "onto:organization", "Acme")
    with pytest.raises(ValueError, match="ReviewDecision"):
        mapping.merge(ada, acme, review="approved")
    mapping.merge(ada, acme, review=review())
    assert mapping.resolve("docs:test:acme:1", "onto:organization", "Acme")[0] == ada
    mapping.unmerge(ada, acme, review=review("unmerge:1"))
    assert mapping.resolve("docs:test:acme:1", "onto:organization", "Acme")[0] == acme
    with pytest.raises(ValueError, match="no such merge"):
        mapping.unmerge(ada, acme, review=review("unmerge:2"))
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
            ada,
            "onto:person",
            "Ada",
            ontology_version="v1",
            operation_id="op:1",
            visibility=vis,
            assertion_id="assert:test:ada:op1",
        )
        first = mapper.mention(
            "chunk:one",
            ada,
            ontology_version="v1",
            operation_id="op:1",
            visibility=vis,
            assertion_id="assert:test:mention:one",
        )
        second = mapper.mention(
            "chunk:two",
            ada,
            ontology_version="v1",
            operation_id="op:1",
            visibility=vis,
            assertion_id="assert:test:mention:two",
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
                            assertion_id="assert:test:ada:op2",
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


def test_resolution_validation_guards_and_cycle_detection():
    from synirmos.resolution import normalize

    with pytest.raises(ValueError, match="nonblank"):
        normalize("   ")
    mapping = ResolutionMap()
    with pytest.raises(ValueError, match="mention IDs"):
        mapping.resolve("   ", "onto:person", "Ada")
    with pytest.raises(ValueError, match="class IDs"):
        mapping.resolve("docs:test:1", "   ", "Ada")

    a, _ = mapping.resolve("docs:test:a", "onto:person", "A")
    b, _ = mapping.resolve("docs:test:b", "onto:person", "B")
    c, _ = mapping.resolve("docs:test:c", "onto:person", "C")
    with pytest.raises(ValueError, match="survivor"):
        mapping.merge("   ", b, review=review())
    with pytest.raises(ValueError, match="absorbed"):
        mapping.merge(a, "   ", review=review())

    mapping.merge(a, b, review=review("m:1"))
    with pytest.raises(ValueError, match="already merged"):
        mapping.merge(c, b, review=review("m:2"))

    with pytest.raises(ValueError, match="invalid resolution entity state"):
        ResolutionMap.from_state(
            {"format": "resolution-map-v2", "entities": {a: "corrupted"}, "mentions": {}}
        )

    cycled = ResolutionMap.from_state(
        {
            "format": "resolution-map-v2",
            "mentions": {"docs:test:a": a},
            "entities": {
                a: {
                    "class_id": "onto:person",
                    "canonical": "A",
                    "aliases": ["A"],
                    "merged_into": b,
                },
                b: {
                    "class_id": "onto:person",
                    "canonical": "B",
                    "aliases": ["B"],
                    "merged_into": a,
                },
            },
            "merges": [],
        }
    )
    with pytest.raises(ValueError, match="cycle"):
        cycled.resolve("docs:test:a", "onto:person", "A")
