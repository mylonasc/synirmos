"""Bounded rolling discourse context: horizon/capture binding, eviction, cache identity.

A discourse window is the only sanctioned way earlier chunk results may steer a
later JERE proposal. It is fixed by (capture ID, information horizon, explicit
caps), refuses unapproved or post-horizon records, rolls oldest-first within its
budgets, and its identity is part of the extractor cache key — so the
single-subject chunk extraction contract never changes and stale rolling state
cannot silently reuse a cached proposal. Models stay scripted: no network.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from langchain_core.messages import AIMessage

from synirmos.core.graph import (
    ApprovalStatus,
    EntityRecord,
    Properties,
    RelationshipRecord,
    Visibility,
)
from synirmos.core.models import LLMSettings
from synirmos.core.temporal import RevisionTiming
from synirmos.extraction.agentic import JereExtractor
from synirmos.extraction.schema import ExtractionSchema
from synirmos.processing.agentic import (
    AgentCache,
    DiscourseLimits,
    DiscourseWindow,
    RollingDiscourse,
)
from synirmos.runtime.worker import JereJobSpec
from tests.test_jere_basic import (
    NOW,
    TIMING,
    exposed_operation,
    fake_tool_model,
    operation_for,
    tool_call,
    vocabulary,
)


def visibility(source="extract:test", *, timing: RevisionTiming = TIMING, approved=True):
    return Visibility(
        source_instance=source,
        collection_ids=(f"{source}:col",),
        approval=ApprovalStatus.APPROVED if approved else ApprovalStatus.PROPOSED,
        timing=timing,
    )


def entity(entity_id: str, name: str, *, when: RevisionTiming = TIMING, approved=True):
    return EntityRecord(
        entity_id=entity_id,
        version_id="v1",
        labels=("Topic",),
        properties=Properties({"name": name}),
        visibility=visibility(timing=when, approved=approved),
        evidence_ids=(),
    )


def relationship(relationship_id: str, source_id: str, target_id: str):
    return RelationshipRecord(
        relationship_id=relationship_id,
        version_id="v1",
        predicate_id="relatedTo",
        source_id=source_id,
        target_id=target_id,
        properties=Properties({}),
        visibility=visibility(),
        evidence_ids=(),
    )


def window(*, capture="capture:chapter-1", horizon=NOW, limits=None, entities=(), relations=()):
    return DiscourseWindow(
        capture_id=capture,
        info_horizon=horizon,
        entities=tuple(entities),
        relationships=tuple(relations),
        limits=limits or DiscourseLimits(),
    )


def test_window_rolls_oldest_first_within_caps():
    rolling = RollingDiscourse(
        capture_id="capture:chapter-1", info_horizon=NOW, limits=DiscourseLimits(max_entities=2)
    )
    for index in range(4):
        rolling.add_entity(entity(f"entity:{index}", f"n{index}"))
    assert [item.entity_id for item in rolling.window().entities] == ["entity:2", "entity:3"]
    rolling.add_entity(entity("entity:2", "n2"))  # duplicates never double-admit
    assert len(rolling.window().entities) == 2


def test_post_horizon_and_unapproved_records_are_refused():
    rolling = RollingDiscourse(capture_id="capture:chapter-1", info_horizon=NOW)
    later = RevisionTiming(
        valid=TIMING.valid,
        observed_at=NOW + timedelta(days=1),
        info_horizon=NOW + timedelta(days=1),
    )
    with pytest.raises(ValueError, match="knowable only after the window horizon"):
        rolling.add_entity(entity("entity:late", "late", when=later))
    with pytest.raises(ValueError, match="not an approved record"):
        rolling.add_entity(entity("entity:proposed", "proposed", approved=False))
    assert rolling.window().entities == ()


@pytest.mark.parametrize("kind", ["entity", "relationship"])
def test_review_cutoff_and_distinct_ids_at_every_ingress(kind):
    record = entity("a", "A") if kind == "entity" else relationship("r", "a", "b")
    field = "entities" if kind == "entity" else "relationships"
    rolling = RollingDiscourse(capture_id="capture:1", info_horizon=NOW)
    add = getattr(rolling, f"add_{kind}")

    def reviewed(at):
        return record.model_copy(
            update={"visibility": record.visibility.model_copy(update={"reviewed_at": at})}
        )

    exact = reviewed(NOW)
    add(exact)
    snapshot = rolling.window()
    assert getattr(snapshot, field) == (exact,)
    late = reviewed(NOW + timedelta(microseconds=1))
    with pytest.raises(ValueError, match="window horizon"):
        add(late)
    for records, error in [((late,), "window horizon"), ((exact, exact), "duplicate")]:
        with pytest.raises(ValueError, match=error):
            DiscourseWindow.model_validate(snapshot.model_copy(update={field: records}))


def test_invalid_snapshot_refused_before_provider_use(tmp_path):
    known = entity("topic:sparse", "sparse training")
    invalid = window(entities=[known]).model_copy(
        update={"limits": DiscourseLimits(max_entities=0)}
    )
    with pytest.raises(ValueError, match="entity cap"):
        topic_provider(tmp_path, (known,), discourse=invalid)
    with pytest.raises(ValueError, match="byte budget"):
        window(limits=DiscourseLimits(max_context_bytes=512), entities=[entity("a", "x" * 900)])


def test_bulk_eviction_serializes_only_new_record(monkeypatch):
    from synirmos.processing.agentic import discourse

    rolling = RollingDiscourse(
        capture_id="capture:1",
        info_horizon=NOW,
        limits=DiscourseLimits(max_entities=64, max_context_bytes=18000),
    )
    for i in range(32):
        rolling.add_entity(entity(f"e:{i}", "small"))
    sizes = []
    measure = discourse._payload_bytes

    def counted(record):
        sizes.append(record.entity_id)
        return measure(record)

    monkeypatch.setattr(discourse, "_payload_bytes", counted)
    rolling.add_entity(entity("large", "x" * 17000))
    assert sizes == ["large"]
    assert len(rolling.window().entities) <= 2


def test_byte_budget_evicts_then_refuses():
    limits = DiscourseLimits(max_entities=10, max_relationships=10).model_copy(
        update={"max_context_bytes": 512}
    )
    rolling = RollingDiscourse(capture_id="capture:chapter-1", info_horizon=NOW, limits=limits)
    small = entity("entity:small", "s")
    huge = EntityRecord(
        entity_id="entity:huge",
        version_id="v1",
        labels=("Topic",),
        properties=Properties({"name": "x" * 800}),
        visibility=visibility(),
        evidence_ids=(),
    )
    rolling.add_entity(small)
    with pytest.raises(ValueError, match="context byte budget"):
        rolling.add_entity(huge)
    assert rolling.window().entities == (small,)


def test_byte_budget_is_shared_across_slots():
    limits = DiscourseLimits(max_entities=4, max_relationships=4).model_copy(
        update={"max_context_bytes": 1_000}
    )
    held = RollingDiscourse(capture_id="capture:chapter-1", info_horizon=NOW, limits=limits)
    held.add_entity(entity("entity:a", "a"))
    with pytest.raises(ValueError, match="context byte budget"):
        held.add_relationship(relationship("rel:1", "entity:a", "entity:b"))
    roomy = RollingDiscourse(capture_id="capture:chapter-1", info_horizon=NOW, limits=limits)
    roomy.add_relationship(relationship("rel:1", "entity:a", "entity:b"))
    assert roomy.window().relationships  # the same record fits with room left


def test_shared_budget_rolls_older_records_out():
    limits = DiscourseLimits(max_entities=4, max_relationships=4).model_copy(
        update={"max_context_bytes": 1_100}
    )
    rolling = RollingDiscourse(capture_id="capture:chapter-1", info_horizon=NOW, limits=limits)
    rolling.add_entity(entity("entity:a", "a"))
    rolling.add_relationship(relationship("rel:1", "entity:a", "entity:b"))
    rolling.add_relationship(relationship("rel:2", "entity:a", "entity:b"))
    final = rolling.window()
    assert [item.relationship_id for item in final.relationships] == ["rel:2"]
    assert [item.entity_id for item in final.entities] == ["entity:a"]
    assert final.context_bytes() <= limits.max_context_bytes


def test_window_identity_binds_capture_horizon_and_order():
    first, second = entity("entity:a", "a"), entity("entity:b", "b")
    same = window(entities=[first, second]).context_id
    assert window(entities=[first, second]).context_id == same
    assert window(entities=[second, first]).context_id != same
    assert window(capture="capture:chapter-2", entities=[first, second]).context_id != same
    assert window(horizon=NOW + timedelta(days=1), entities=[first, second]).context_id != same


def test_window_rejects_over_limit_snapshots():
    limits = DiscourseLimits(max_relationships=1)
    with pytest.raises(ValueError, match="relationship cap"):
        window(
            limits=limits,
            relations=[relationship(f"rel:{i}", "entity:a", "entity:b") for i in range(2)],
        ).check_within_limits()


def test_job_spec_round_trips_discourse_through_the_queue():
    operation, _ = operation_for("Ada works at Acme")
    spec = JereJobSpec(
        operation=operation,
        extraction_schema=ExtractionSchema(
            allowed_classes=("Person",), allowed_predicates=("worksFor",)
        ),
        original_b64="aW5wdXQ=",
        llm=LLMSettings(enabled=True, privacy_consent=True),
        discourse=window(entities=[entity("entity:ada", "Ada")]),
    )
    restored = JereJobSpec.model_validate_json(spec.model_dump_json())
    assert restored.discourse == spec.discourse
    assert restored.discourse.context_id == spec.discourse.context_id
    for key, value, error in [
        ("max_entities", 0, "entity cap"),
        ("approval", "proposed", "not an approved"),
    ]:
        payload = spec.model_dump(mode="json")
        data = payload["discourse"]
        target = data["limits"] if key == "max_entities" else data["entities"][0]["visibility"]
        target[key] = value
        with pytest.raises(ValueError, match=error):
            JereJobSpec.model_validate(payload)


def topic_provider(tmp_path, known, *, discourse=None):
    """Provider whose rolling window (only) admits the known topic record."""
    vocab = vocabulary(classes=("Topic",), predicates=("relatedTo",))
    operation, data = exposed_operation(tmp_path, "Training covers sparse training.", known)
    profile = operation.profile.model_copy(update={"schema_fingerprint": vocab.fingerprint})
    operation = operation.model_copy(update={"profile": profile})
    the_provider = JereExtractor(
        fake_tool_model(
            tool_call("search_entities", {"query": "sparse", "limit": 5}),
            AIMessage(content=_final()),
        ),
        LLMSettings(enabled=True, privacy_consent=True),
        cache=AgentCache(tmp_path / "jere-cache.json"),
        vocabulary=vocab,
        discourse=discourse,
    )
    return the_provider, operation, data


def _final():
    import json

    return json.dumps(
        {
            "entities": [
                {
                    "key": "e0",
                    "name": "sparse training",
                    "class_id": "Topic",
                    "evidence_quotes": ["sparse training"],
                    "reuse": "topic:sparse",
                }
            ],
            "relations": [],
            "abstained": False,
            "rationale": "Linked through the rolling window.",
        }
    )


def test_rolling_window_feeds_known_state_but_not_the_subject(tmp_path):
    known = entity("topic:sparse", "sparse training")
    the_provider, operation, data = topic_provider(
        tmp_path, (known,), discourse=window(entities=[known])
    )
    got = the_provider.propose(operation, run_id="run:1")
    assert got.entities[0].reuse_entity_id == "topic:sparse"
    for item in (*got.entities, *got.relations):
        for evidence in item.evidence:
            evidence.verify(data)  # single-subject contract: spans stay in this subject
    assert the_provider.report.cached is False
    the_provider.propose(operation, run_id="run:1")
    assert the_provider.report.cached is True and the_provider.invocations == 1


def test_windowed_and_unwindowed_attempts_never_share_a_cache_entry(tmp_path):
    known = entity("topic:sparse", "sparse training")
    plain, operation, _ = topic_provider(tmp_path, (known,))
    plain.propose(operation, run_id="run:1")
    assert plain.invocations == 1
    windowed, operation2, _ = topic_provider(tmp_path, (known,), discourse=window(entities=[known]))
    windowed.propose(operation2, run_id="run:1")
    # Same operation, same model script, same cache file — but the bound
    # discourse identity makes this a distinct attempt, never a stale hit.
    assert windowed.invocations == 1
    assert windowed.report.cached is False
