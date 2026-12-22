"""#88: publication-time projection digests replace the audit rebuild-compare.

The digest must (1) be stamped at write time, (2) fail closed on forged native
payloads and on forged audit payloads, (3) leave logical identity unchanged,
and (4) keep correction destination checks exact. The companion guard in
``tests/test_one_pass_reads.py`` proves the read path actually takes the
single-canonicalization digest path."""

from __future__ import annotations

import json

import pytest
from gestaltdb.graphdb import Node
from gestaltdb.versioning import NodeVersionWrite

from synirmos.core.graph import Properties, VersionIntent
from synirmos.storage.backends import gestaltdb_writes as writes
from synirmos.storage.backends.gestaltdb_writes import FORMAT, StoredWrite, WriteConflictError
from tests.test_graph_writer import (
    VALID,
    correction,
    entity,
    native_version_id,
    seed,
)
from tests.test_graph_writer import world as world_fixture

world = world_fixture


def committed_audits(store) -> dict[str, dict]:
    return {
        version_id: json.loads(raw)
        for commit in store._db.temporal.iter_temporal_commits()
        for version_id, raw in commit.metadata["synirmos_graph"]["intents"].items()
    }


def test_publication_stamps_a_projection_digest(world):
    seed(world)
    payloads = committed_audits(world.store)
    assert payloads
    for raw in payloads.values():
        digest = raw["entity_digest"]
        assert digest.startswith("sha256:")
        audit = StoredWrite.model_validate_json(json.dumps(raw))
        assert writes._projection_digest(audit) == digest
        # A different projection cannot reuse the digest.
        forged = audit.model_copy(
            update={
                "write": audit.write.model_copy(update={"properties": Properties({"name": "x"})})
            }
        )
        assert writes._projection_digest(forged) != digest


def test_digest_never_changes_semantic_identity(world):
    stamped = StoredWrite.stamped(context=world.context(), write=entity(), knowledge_stamped=True)
    unstamped = StoredWrite(context=world.context(), write=entity(), knowledge_stamped=True)
    assert stamped.entity_digest is not None
    assert unstamped.entity_digest is None
    assert stamped.semantic_json == unstamped.semantic_json
    assert stamped.model_dump_json() != unstamped.model_dump_json()


def test_digest_path_fails_closed_on_forged_native_projection(world):
    audit = StoredWrite.stamped(context=world.context(), write=entity(), knowledge_stamped=True)
    world.store._db.temporal.commit_versions(
        [
            NodeVersionWrite.assertion(
                Node("document:a", properties={"name": "forged"}),
                (VALID, None),
                version_id=audit.version_id,
                knowledge_time=audit.write.visibility.available_at,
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


def test_digest_path_fails_closed_on_forged_audit_payload(world):
    original = entity()
    native = StoredWrite(context=world.context(), write=original, knowledge_stamped=True)
    attacker = StoredWrite.stamped(
        context=world.context(),
        write=original.model_copy(update={"properties": Properties({"name": "rewritten"})}),
        knowledge_stamped=True,
    )
    world.store._db.temporal.commit_versions(
        [native.native()],
        metadata={
            "synirmos_graph": {
                "format": FORMAT,
                "intents": {native.version_id: attacker.model_dump_json()},
            }
        },
    )
    # The forged audit carries its own valid digest, but it authorizes a
    # projection the store never recorded: comparing the stored projection
    # against that digest fails exactly like the rebuild comparison did.
    with pytest.raises(WriteConflictError, match="audit payload disagree"):
        world.writer().write(world.batch((entity(),)))


def test_correction_destination_check_stays_exact_under_digests(world):
    seed(world)
    world.writer().write(correction(world))
    audits = list(committed_audits(world.store).values())
    assert all(audit["entity_digest"] for audit in audits)
    # The next correction authenticates the current projection through the
    # digested latest version, and its own audit is stamped too.
    world.writer().write(
        world.batch(
            (
                entity(
                    properties=Properties({"name": "third"}),
                    intent=VersionIntent(
                        version_key="a:v3",
                        operation="correct",
                        supersedes_version_id=native_version_id("a:v2"),
                    ),
                ),
            )
        )
    )
    assert len(world.commits()) == 3
    assert all(audit["entity_digest"] for audit in committed_audits(world.store).values())
