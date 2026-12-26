"""Neutral JERE provider over a bounded tool context.

No network and no credentials: every model is an in-process
``GenericFakeChatModel`` with scripted replies, so tool rounds, retries,
budgets, caching, and grounding are reproducible. The provider implements the
neutral ``Extractor`` port: proposals carry caller-local keys, closed-vocabulary
classes/predicates, polarity, and byte-verified evidence spans. It mints no
canonical IDs and folds no predicates.
"""

from __future__ import annotations

import itertools
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from synirmos.core.context import ContextRequest, ExposureSet
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import ContentReference, TextDocument
from synirmos.core.extraction import ClaimPolarity, ExtractionOperation, ExtractionProfile
from synirmos.core.graph import (
    ApprovalStatus,
    EntityRecord,
    Properties,
    RelationshipRecord,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    Visibility,
)
from synirmos.core.models import LLMSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.agentic import JereExtractor
from synirmos.processing.agentic import (
    AgentCache,
    EntityView,
    ExposureParsingContext,
    InMemoryParsingContext,
    JereLimits,
    ProposerVocabulary,
    RelationView,
)
from synirmos.processing.agentic.evidence_spans import locate_quote

NOW = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)


class ScriptedChatModel(GenericFakeChatModel):
    """Fake chat model with native tool binding for agent tests."""

    def bind_tools(self, tools, **kwargs):
        return self


def fake_model(*contents: str) -> ScriptedChatModel:
    return ScriptedChatModel(messages=iter([AIMessage(content=c) for c in contents]))


def fake_tool_model(*messages: AIMessage) -> ScriptedChatModel:
    return ScriptedChatModel(messages=iter(messages))


def cycling_model(*contents: str) -> ScriptedChatModel:
    return ScriptedChatModel(messages=itertools.cycle([AIMessage(content=c) for c in contents]))


def tool_call(name: str, args: dict, call_id: str = "call-1") -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}]
    )


def vocabulary(
    classes=("Person", "Organization"), predicates=("worksFor", "relatedTo")
) -> ProposerVocabulary:
    return ProposerVocabulary(allowed_classes=classes, allowed_predicates=predicates)


def visibility(source="extract:test") -> Visibility:
    return Visibility(
        source_instance=source,
        collection_ids=(f"{source}:col",),
        approval=ApprovalStatus.APPROVED,
        timing=TIMING,
    )


def _spec(name):
    from synirmos.core.contracts import ArtifactSpec

    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )


def operation_for(text="Ada works at Acme", *, source="extract:test", key="one"):
    from synirmos.core.documents import DocumentRevision

    data = text.encode("utf-8")
    revision = DocumentRevision(
        document=TextDocument(key=SourceKey(source_instance=source, native_key=key)),
        content=ContentReference.from_bytes(data),
        timing=TIMING,
        media_type="text/plain",
        encoding="utf-8",
    )
    span_text = text
    from synirmos.core.documents import SourceSpan
    from synirmos.core.extraction import ExtractionSubject

    span = SourceSpan(
        revision_id=revision.revision_id,
        content=revision.content,
        start=0,
        end=len(data),
    )
    subject = ExtractionSubject(
        revision=revision, span=span, text=span_text, visibility=visibility(source)
    )
    point = ReadPoint(valid_time=NOW, info_horizon=NOW)
    pin = SnapshotPin(
        database_id="test:db",
        snapshot_id="s:1",
        provenance_fingerprint=json_fingerprint("p"),
        graph_profile_fingerprint=json_fingerprint("g"),
        point=point,
        ontology_release="release:one",
    )
    scope = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=(f"{source}:col",),
        source_instances=(source,),
    ).restrict(ScopeRequest(point=point))
    from synirmos.core.extraction import ExtractionLimits

    profile = ExtractionProfile(
        task=_spec("task"),
        model=_spec("model"),
        prompt=_spec("prompt"),
        tools=_spec("tools"),
        schema_fingerprint=vocabulary().fingerprint,
        ontology_release="release:one",
        limits=ExtractionLimits(),
    )
    exposure = ExposureSet(scope=scope, contexts=())
    return ExtractionOperation(subject=subject, profile=profile, exposure=exposure), data


def provider(
    chat_model,
    tmp_path,
    *,
    vocab=None,
    known_entities=(),
    known_relationships=(),
    limits=None,
    **overrides,
):
    settings_data = {"enabled": True, "privacy_consent": True}
    settings_data.update(overrides)
    settings = LLMSettings(**settings_data)
    return JereExtractor(
        chat_model,
        settings,
        cache=AgentCache(tmp_path / "jere-cache.json"),
        vocabulary=vocab or vocabulary(),
        known_entities=tuple(known_entities),
        known_relationships=tuple(known_relationships),
        limits=limits,
    )


def exposed_operation(tmp_path, text, known_records, *, source="extract:test"):
    """Operation whose exposure receipts cover exactly ``known_records``."""
    from synirmos.core.context import ContextResult
    from synirmos.core.contracts import ArtifactSpec

    operation, data = operation_for(text, source=source)
    scope = operation.exposure.scope
    request = ContextRequest(subject_id="q", scope=scope)
    result = ContextResult.from_records(
        request=request,
        provider=ArtifactSpec(
            implementation="test:provider",
            implementation_version="1",
            config_fingerprint=json_fingerprint({}),
        ),
        entities=tuple(r for r in known_records if isinstance(r, EntityRecord)),
        relationships=tuple(r for r in known_records if isinstance(r, RelationshipRecord)),
    )
    exposure = ExposureSet(scope=scope, contexts=(result.exposure(),))
    return operation.model_copy(update={"exposure": exposure}), data


def valid_proposal() -> str:
    return json.dumps(
        {
            "entities": [
                {
                    "key": "e0",
                    "name": "Ada",
                    "class_id": "Person",
                    "evidence_quotes": ["Ada works"],
                },
                {
                    "key": "e1",
                    "name": "Acme",
                    "class_id": "Organization",
                    "evidence_quotes": ["Acme"],
                },
            ],
            "relations": [
                {
                    "key": "r0",
                    "source": "e0",
                    "target": "e1",
                    "predicate_id": "worksFor",
                    "polarity": "positive",
                    "evidence_quotes": ["Ada works at Acme"],
                }
            ],
            "abstained": False,
            "rationale": "Grounded in subject text.",
        }
    )


def test_single_shot_acceptance_is_grounded_and_cached(tmp_path):
    operation, data = operation_for()
    the_provider = provider(fake_model(valid_proposal()), tmp_path)

    got = the_provider.propose(operation, run_id="run:1")

    assert [e.local_key for e in got.entities] == ["e0", "e1"]
    assert [e.class_id for e in got.entities] == ["Person", "Organization"]
    assert got.relations[0].predicate_id == "worksFor"
    assert got.relations[0].polarity is ClaimPolarity.POSITIVE
    # No canonical IDs: only caller-local keys plus operation-scoped candidate IDs.
    assert all(e.reuse_entity_id is None for e in got.entities)
    assert {r.subject_key for r in got.relations} <= {"e0", "e1"}
    for item in (*got.entities, *got.relations):
        for evidence in item.evidence:
            evidence.verify(data)
    assert the_provider.report.cached is False
    assert the_provider.report.tool_steps == 0

    repeat = the_provider.propose(operation, run_id="run:2")
    assert repeat == got.model_copy(update={"run_id": "run:2"})
    assert the_provider.report.cached is True
    assert the_provider.invocations == 1


def test_empty_subject_abstains_without_calling_the_model(tmp_path):
    operation, _ = operation_for(text="   ")
    the_provider = provider(fake_model(valid_proposal()), tmp_path)

    got = the_provider.propose(operation, run_id="run:1")

    assert got.entities == () and got.relations == ()
    assert the_provider.invocations == 0
    assert the_provider.report.abstained is True


def test_ungrounded_endpoints_abstain_without_caching(tmp_path):
    bad = json.dumps(
        {
            "entities": [
                {"key": "e0", "name": "Ada", "class_id": "Person", "evidence_quotes": ["Ada"]}
            ],
            "relations": [
                {
                    "key": "r0",
                    "source": "e0",
                    "target": "topic:invented",
                    "predicate_id": "relatedTo",
                    "evidence_quotes": ["Ada works at Acme"],
                }
            ],
            "abstained": False,
            "rationale": "Bad.",
        }
    )
    operation, _ = operation_for()
    the_provider = provider(
        cycling_model(bad), tmp_path, max_attempts=1, limits=JereLimits(max_tool_steps=0)
    )

    first = the_provider.propose(operation, run_id="run:1")
    second = the_provider.propose(operation, run_id="run:2")

    assert [e.name for e in first.entities] == ["Ada"]
    assert first.relations == ()
    assert len(the_provider.report.rejected) == 1
    assert the_provider.report.rejected[0].kind == "relation"
    assert the_provider.report.rejected[0].code == "dangling-endpoint"
    assert "topic:invented" in (the_provider.report.reason or "")
    assert [e.name for e in second.entities] == ["Ada"] and second.relations == ()
    assert the_provider.report.cached is False
    assert the_provider.invocations == 2


def test_unknown_class_and_predicate_are_rejected_not_folded(tmp_path):
    bad_class = json.dumps(
        {
            "entities": [
                {"key": "e0", "name": "Ada", "class_id": "Robot", "evidence_quotes": ["Ada"]}
            ],
            "relations": [],
            "abstained": False,
            "rationale": "Bad class.",
        }
    )
    operation, _ = operation_for()
    the_provider = provider(cycling_model(bad_class), tmp_path)
    got = the_provider.propose(operation, run_id="run:1")
    assert got.entities == ()
    assert "Robot" in (the_provider.report.reason or "")

    bad_predicate = json.dumps(
        {
            "entities": [
                {"key": "e0", "name": "Ada", "class_id": "Person", "evidence_quotes": ["Ada"]}
            ],
            "relations": [
                {
                    "key": "r0",
                    "source": "e0",
                    "target": "e0",
                    "predicate_id": "DEFINES",
                    "evidence_quotes": ["Ada"],
                }
            ],
            "abstained": False,
            "rationale": "Bad predicate.",
        }
    )
    operation, _ = operation_for()
    the_provider = provider(cycling_model(bad_predicate), tmp_path)
    got = the_provider.propose(operation, run_id="run:1")
    assert got.relations == ()
    assert "DEFINES" in (the_provider.report.reason or "")


def test_ambiguous_and_missing_quotes_fail_closed(tmp_path):
    # Ambiguous entity quotes fail closed when strict single-occurrence grounding is requested.
    ambiguous_entity = json.dumps(
        {
            "entities": [
                {
                    "key": "e0",
                    "name": "Ann",
                    "class_id": "Person",
                    "evidence_quotes": ["Ann"],
                }
            ],
            "relations": [],
            "abstained": False,
            "rationale": "Ambiguous entity quote.",
        }
    )
    operation, _ = operation_for(text="Ann met Ann")
    strict_provider = provider(
        cycling_model(ambiguous_entity),
        tmp_path / "strict",
        limits=JereLimits(allow_repeated_entity_quotes=False),
    )
    got = strict_provider.propose(operation, run_id="run:1")
    assert got.entities == ()
    assert "mbiguous" in (strict_provider.report.reason or "")

    # Ambiguous relation quotes always fail closed even under default limits.
    ambiguous_relation = json.dumps(
        {
            "entities": [
                {"key": "e0", "name": "Ada", "class_id": "Person", "evidence_quotes": ["Ada"]},
                {
                    "key": "e1",
                    "name": "Acme",
                    "class_id": "Organization",
                    "evidence_quotes": ["Acme"],
                },
            ],
            "relations": [
                {
                    "key": "r0",
                    "source": "e0",
                    "target": "e1",
                    "predicate_id": "worksFor",
                    "evidence_quotes": ["at"],
                }
            ],
            "abstained": False,
            "rationale": "Ambiguous relation quote.",
        }
    )
    rel_op, _ = operation_for(text="Ada works at Acme at noon")
    rel_provider = provider(cycling_model(ambiguous_relation), tmp_path / "rel")
    got_rel = rel_provider.propose(rel_op, run_id="run:rel")
    assert got_rel.relations == ()
    assert "mbiguous" in (rel_provider.report.reason or "")

    missing = json.dumps(
        {
            "entities": [
                {
                    "key": "e0",
                    "name": "Zed",
                    "class_id": "Person",
                    "evidence_quotes": ["Zed"],
                }
            ],
            "relations": [],
            "abstained": False,
            "rationale": "Missing.",
        }
    )
    operation, _ = operation_for(text="Nobody here")
    the_provider = provider(cycling_model(missing), tmp_path / "missing")
    got = the_provider.propose(operation, run_id="run:1")
    assert got.entities == ()


def test_unicode_quotes_map_to_exact_byte_spans():
    assert locate_quote("Café Münchën", "Café") == (0, 4)
    text = "Café Münchën — Ada"
    start, end = locate_quote(text, "Münchën — Ada")
    assert text[start:end] == "Münchën — Ada"
    with pytest.raises(LookupError):
        locate_quote("Ada met Ada", "Ada")
    with pytest.raises(LookupError):
        locate_quote("Ada", "Zed")
    with pytest.raises(LookupError):
        locate_quote("Ada", "")


def test_negative_polarity_and_explicit_reuse_round_trip(tmp_path):
    from synirmos.core.context import ContextExposure, RecordReference

    operation, data = operation_for()
    receipt = RecordReference(
        record_id="entity:ada",
        version_id="v9",
        payload_fingerprint=json_fingerprint("exposed"),
    )
    from synirmos.core.limits import ReadUsage

    exposure = ExposureSet(
        scope=operation.exposure.scope,
        contexts=(
            ContextExposure(
                scope_fingerprint=operation.exposure.scope.fingerprint,
                context_fingerprint=json_fingerprint("ctx"),
                entity_versions=(receipt,),
                relationship_versions=(),
                evidence_versions=(),
                usage=ReadUsage(results=1, output_bytes=1),
            ),
        ),
    )
    operation = operation.model_copy(update={"exposure": exposure})
    proposal = json.dumps(
        {
            "entities": [
                {
                    "key": "e0",
                    "name": "Ada",
                    "class_id": "Person",
                    "evidence_quotes": ["Ada"],
                    "reuse": "entity:ada",
                }
            ],
            "relations": [
                {
                    "key": "r0",
                    "source": "e0",
                    "target": "e0",
                    "predicate_id": "relatedTo",
                    "polarity": "negative",
                    "evidence_quotes": ["Ada"],
                }
            ],
            "abstained": False,
            "rationale": "Reuse and polarity.",
        }
    )
    the_provider = provider(fake_model(proposal), tmp_path)
    got = the_provider.propose(operation, run_id="run:1")
    assert got.entities[0].reuse_entity_id == "entity:ada"
    assert got.relations[0].polarity is ClaimPolarity.NEGATIVE
    for item in (*got.entities, *got.relations):
        for evidence in item.evidence:
            evidence.verify(data)


def test_tool_round_trip_can_reference_observed_entities(tmp_path):
    vis = visibility()
    known = EntityRecord(
        entity_id="topic:sparse",
        version_id="v1",
        labels=("Topic",),
        properties=Properties({"name": "sparse training", "description": "sparse graphs"}),
        visibility=vis,
        evidence_ids=(),
    )
    operation, _ = exposed_operation(
        tmp_path, "Training covers sparse training.", (known,), source="extract:test"
    )
    final = json.dumps(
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
            "rationale": "Linked after a context lookup.",
        }
    )
    vocab = vocabulary(classes=("Topic",), predicates=("relatedTo",))
    # The operation profile binds the default test vocabulary; rebuild it for Topic.
    profile = operation.profile.model_copy(update={"schema_fingerprint": vocab.fingerprint})
    operation = operation.model_copy(update={"profile": profile})
    model = fake_tool_model(
        tool_call("search_entities", {"query": "sparse", "limit": 5}),
        AIMessage(content=final),
    )
    the_provider = provider(model, tmp_path, vocab=vocab, known_entities=(known,))

    got = the_provider.propose(operation, run_id="run:1")

    assert got.entities[0].reuse_entity_id == "topic:sparse"
    assert the_provider.report.tool_steps == 1
    assert the_provider.invocations == 1


def test_invalid_tool_arguments_become_model_feedback_not_crashes(tmp_path):
    vis = visibility()
    known = EntityRecord(
        entity_id="topic:sparse",
        version_id="v1",
        labels=("Topic",),
        properties=Properties({"name": "sparse training"}),
        visibility=vis,
        evidence_ids=(),
    )
    operation, _ = exposed_operation(
        tmp_path, "Training covers sparse training.", (known,), source="extract:test"
    )
    vocab = vocabulary(classes=("Topic",), predicates=("relatedTo",))
    profile = operation.profile.model_copy(update={"schema_fingerprint": vocab.fingerprint})
    operation = operation.model_copy(update={"profile": profile})
    final = json.dumps(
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
            "rationale": "Recovered after tool error.",
        }
    )
    model = fake_tool_model(
        tool_call("search_entities", {"query": "sparse", "limit": 0}),
        AIMessage(content=final),
    )
    the_provider = provider(model, tmp_path, vocab=vocab, known_entities=(known,))

    got = the_provider.propose(operation, run_id="run:1")

    assert got.entities[0].reuse_entity_id == "topic:sparse"
    assert the_provider.report.tool_steps == 1
    assert the_provider.invocations == 1


def test_unknown_tool_names_fail_closed_with_feedback(tmp_path):
    operation, _ = operation_for()
    model = fake_tool_model(
        tool_call("invent_tool", {"query": "x"}),
        AIMessage(
            content=json.dumps(
                {"entities": [], "relations": [], "abstained": True, "rationale": "No usable tool."}
            )
        ),
    )
    the_provider = provider(model, tmp_path)

    got = the_provider.propose(operation, run_id="run:1")

    assert got.entities == () and got.relations == ()


@pytest.mark.parametrize("limit", [0, 1])
def test_tool_step_limit_stops_the_loop_after_dispatch(tmp_path, monkeypatch, limit):
    known = EntityRecord(
        entity_id="entity:ada",
        version_id="v:ada",
        labels=("Person",),
        visibility=visibility(),
        properties=Properties({"name": "Ada"}),
    )
    operation, _ = exposed_operation(tmp_path, "Ada works at Acme", (known,))
    seen = []
    monkeypatch.setattr(
        ExposureParsingContext, "search_entities", lambda *a, **kw: seen.append(a) or ()
    )
    model = fake_tool_model(
        AIMessage(
            content="",
            tool_calls=[
                *tool_call("search_entities", {"query": "Ada"}).tool_calls,
                *tool_call("search_entities", {"query": "Acme"}, "call-2").tool_calls,
            ],
        ),
        AIMessage(content=valid_proposal()),
    )
    the_provider = provider(
        model,
        tmp_path,
        known_entities=(known,),
        limits=JereLimits(max_tool_steps=limit),
    )

    got = the_provider.propose(operation, run_id="run:1")

    assert got.entities == () and got.relations == ()
    assert "too many tool steps" in (the_provider.report.reason or "")
    assert the_provider.report.tool_steps == 2
    # When max_tool_steps == 0 no tools are bound; otherwise the batch ran before post-hoc check.
    assert len(seen) == (0 if limit == 0 else 2)
    assert the_provider.invocations == 1


@pytest.mark.parametrize("retry", [False, True])
def test_invalid_reply_retries_then_accepts(tmp_path, retry):
    operation, _ = operation_for()
    first = (
        AIMessage(content="not JSON") if retry else tool_call("search_entities", {"query": "Ada"})
    )
    model = fake_tool_model(first, AIMessage(content=valid_proposal()))
    the_provider = provider(
        model, tmp_path, max_attempts=2, limits=JereLimits(enable_subject_tools=True)
    )

    got = the_provider.propose(operation, run_id="run:1")

    assert [entity.name for entity in got.entities] == ["Ada", "Acme"]
    assert not the_provider.report.abstained
    assert the_provider.invocations == (2 if retry else 1)
    assert the_provider.report.tool_steps == int(not retry)


def test_attempts_bound_the_retry_loop(tmp_path):
    operation, _ = operation_for()
    model = fake_tool_model(AIMessage(content="not JSON"), AIMessage(content="still not JSON"))
    the_provider = provider(
        model, tmp_path, max_attempts=2, limits=JereLimits(enable_subject_tools=True)
    )

    got = the_provider.propose(operation, run_id="run:1")

    assert got.entities == () and the_provider.report.abstained
    assert "model returned no final answer" in (the_provider.report.reason or "")
    assert the_provider.invocations == 2


def test_operations_do_not_share_proposal_state(tmp_path):
    operation, _ = operation_for()
    the_provider = provider(cycling_model(valid_proposal()), tmp_path)
    first = the_provider.propose(operation, run_id="run:1")
    assert first.entities
    operation2, _ = operation_for(text="Ada works at Acme daily.", key="two")
    second = the_provider.propose(operation2, run_id="run:2")
    assert [entity.name for entity in second.entities] == ["Ada", "Acme"]
    assert the_provider.invocations == 2


def test_context_accessors_are_bounded_and_digestable():
    parsing_context = InMemoryParsingContext(
        subject_id="s",
        subject_text="t",
        info_horizon=NOW,
        entities=(
            EntityView(entity_id="a", kind="TOPIC", name="alpha"),
            EntityView(entity_id="b", kind="TOPIC", name="beta sparse"),
        ),
        relations=(RelationView(source_id="a", target_id="b", relation="RELATED_TO"),),
    )

    assert [entity.entity_id for entity in parsing_context.search_entities("sparse")] == ["b"]
    assert parsing_context.get_entity("missing") is None
    assert parsing_context.list_entities(limit=1)[0].entity_id == "a"
    assert parsing_context.neighbors("a") == ("b",)
    assert [match.quote for match in parsing_context.search_text("t")] == ["t"]
    assert parsing_context.subject_excerpt(0, 1) == "t"
    assert parsing_context.find_relations(source_id="a")[0].target_id == "b"
    assert parsing_context.snapshot_digest() == parsing_context.snapshot_digest()


def test_exposure_adapter_rejects_unexposed_or_tampered_records():
    vis = visibility()
    known = EntityRecord(
        entity_id="topic:sparse",
        version_id="v1",
        labels=("Topic",),
        properties=Properties({"name": "sparse"}),
        visibility=vis,
        evidence_ids=(),
    )
    hidden = EntityRecord(
        entity_id="topic:hidden",
        version_id="v1",
        labels=("Topic",),
        properties=Properties({"name": "hidden"}),
        visibility=vis,
        evidence_ids=(),
    )
    operation, _ = operation_for()
    scope = operation.exposure.scope
    request = ContextRequest(subject_id="q", scope=scope)
    from synirmos.core.context import ContextResult
    from synirmos.core.contracts import ArtifactSpec

    result = ContextResult.from_records(
        request=request,
        provider=ArtifactSpec(
            implementation="test:provider",
            implementation_version="1",
            config_fingerprint=json_fingerprint({}),
        ),
        entities=(known,),
    )
    exposure = ExposureSet(scope=scope, contexts=(result.exposure(),))
    subject = operation.subject
    handle = ExposureParsingContext(subject, exposure, (known,), ())
    assert [e.entity_id for e in handle.list_entities()] == ["topic:sparse"]
    with pytest.raises(ValueError, match="not in the exposure set"):
        ExposureParsingContext(subject, exposure, (known, hidden), ())
    tampered = known.model_copy(update={"version_id": "v2"})
    with pytest.raises(ValueError, match="version mismatch|payload mismatch"):
        ExposureParsingContext(subject, exposure, (tampered,), ())
    renamed = known.model_copy(update={"properties": Properties({"name": "changed"})})
    with pytest.raises(ValueError, match="payload mismatch"):
        ExposureParsingContext(subject, exposure, (renamed,), ())


def test_provider_has_no_agent_storage_or_model_imports(tmp_path):
    import os
    import subprocess
    import sys

    code = "import sys\nfrom synirmos.processing.agentic import JereExtractor\nfor name in sys.modules:\n    assert not name.startswith(('synirmos.storage', 'pygit2', 'gestaltdb')), name\n"
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "src")),
        check=True,
    )


@pytest.mark.parametrize(
    ("encoding", "text", "raw", "quote"),
    [
        (
            "latin-1",
            "Café Ada works at Acme",
            "Café Ada works at Acme".encode("latin-1"),
            "Café Ada",
        ),
        ("utf-8-sig", "Ada works at Acme", b"\xef\xbb\xbfAda works at Acme", "Ada"),
    ],
)
def test_jere_extractor_preserves_subject_encoding(tmp_path, encoding, text, raw, quote):
    from synirmos.core.documents import DocumentRevision, SourceSpan
    from synirmos.core.extraction import ExtractionSubject

    base_op, _ = operation_for(source="extract:enc")
    revision = DocumentRevision(
        document=TextDocument(key=SourceKey(source_instance="extract:enc", native_key=encoding)),
        content=ContentReference.from_bytes(raw),
        timing=TIMING,
        media_type="text/plain",
        encoding=encoding,
    )
    span = SourceSpan(
        revision_id=revision.revision_id, content=revision.content, start=0, end=len(raw)
    )
    subject = ExtractionSubject(
        revision=revision, span=span, text=text, visibility=visibility("extract:enc")
    )
    subject.verify(raw)
    operation = ExtractionOperation(
        subject=subject, profile=base_op.profile, exposure=base_op.exposure
    )
    payload = json.dumps(
        {
            "entities": [
                {"key": "e1", "name": quote, "class_id": "Person", "evidence_quotes": [quote]}
            ],
            "relations": [],
        }
    )
    extractor = provider(fake_model(payload), tmp_path)
    candidates = extractor.propose(operation, run_id="run:enc")
    assert len(candidates.entities) == 1
    ev = candidates.entities[0].evidence[0]
    assert ev.encoding == encoding
    ev.verify(raw)


def test_jere_enforces_schema_fingerprint_profile_limits_and_tools_spec(tmp_path):
    from synirmos.core.extraction import ExtractionLimits
    from synirmos.extraction.profiles import profile_for_extractor
    from synirmos.extraction.schema import ExtractionSchema

    schema = ExtractionSchema(
        allowed_classes=("Person", "Organization"),
        allowed_predicates=("worksFor", "relatedTo"),
    )
    operation, _ = operation_for()
    extractor = JereExtractor(
        fake_model(valid_proposal()),
        LLMSettings(enabled=True, privacy_consent=True),
        cache=AgentCache(tmp_path / "jere-cache.json"),
        vocabulary=vocabulary(),
        schema_fingerprint=schema.fingerprint,
    )
    # profile_for_extractor must succeed (exercises tools_spec without raising).
    derived_profile = profile_for_extractor(extractor, schema, ontology_release="release:one")
    assert derived_profile.schema_fingerprint == schema.fingerprint

    # Mismatched schema_fingerprint fails closed.
    with pytest.raises(ValueError, match="schema fingerprint mismatch"):
        extractor.propose(operation, run_id="run:bad-schema")

    # Zero max_entities or max_model_calls in operation profile abstains before calling the model.
    zero_profile = profile_for_extractor(
        extractor,
        schema,
        ontology_release="release:one",
        limits=ExtractionLimits(max_entities=0),
    )
    zero_op = operation.model_copy(update={"profile": zero_profile})
    empty = extractor.propose(zero_op, run_id="run:zero")
    assert not empty.entities and extractor.report.abstained and extractor.invocations == 0

    # Tighter profile.limits.max_entities rejects oversized model output and abstains.
    tight_profile = profile_for_extractor(
        extractor,
        schema,
        ontology_release="release:one",
        limits=ExtractionLimits(max_entities=1),
    )
    tight_op = operation.model_copy(update={"profile": tight_profile})
    tight_extractor = JereExtractor(
        cycling_model(valid_proposal()),
        LLMSettings(enabled=True, privacy_consent=True, max_attempts=1),
        cache=AgentCache(tmp_path / "jere-tight.json"),
        vocabulary=vocabulary(),
        schema_fingerprint=schema.fingerprint,
    )
    tight_profile = profile_for_extractor(
        tight_extractor,
        schema,
        ontology_release="release:one",
        limits=ExtractionLimits(max_entities=1),
    )
    tight_op = operation.model_copy(update={"profile": tight_profile})
    abstained = tight_extractor.propose(tight_op, run_id="run:tight")
    assert not abstained.entities and tight_extractor.report.abstained
    assert "at most 1 allowed" in (tight_extractor.report.reason or "")


def test_graph_tools_are_skipped_without_graph_context(tmp_path, monkeypatch):
    operation, _ = operation_for()
    seen_graph = []
    monkeypatch.setattr(
        ExposureParsingContext, "search_entities", lambda *a, **kw: seen_graph.append(a) or ()
    )
    captured_prompts: list[str] = []
    captured_tools: list[list[str]] = []

    from synirmos.processing.agentic import jere_extractor as jere_mod

    real_create_agent = jere_mod.create_agent

    def spy_create_agent(model, tools, *, system_prompt, **kwargs):
        captured_tools.append([tool.name for tool in tools])
        captured_prompts.append(system_prompt)
        return real_create_agent(model, tools, system_prompt=system_prompt, **kwargs)

    monkeypatch.setattr(jere_mod, "create_agent", spy_create_agent)

    # Without known_entities/known_relationships and when subject fits in prompt,
    # both graph tools and redundant subject-window tools are omitted by default.
    auto_no_tools_provider = provider(
        fake_tool_model(AIMessage(content=valid_proposal())),
        tmp_path / "auto-no-tools",
        limits=JereLimits(max_tool_steps=8),
    )
    assert auto_no_tools_provider.has_graph_context is False
    got_auto = auto_no_tools_provider.propose(operation, run_id="run:auto")
    assert [e.name for e in got_auto.entities] == ["Ada", "Acme"]
    assert captured_tools[-1] == []
    assert "No context tools are available" in captured_prompts[-1]

    # When subject tools are explicitly enabled, only subject tools are bound without graph context.
    no_graph_provider = provider(
        fake_tool_model(
            tool_call("search_subject_text", {"query": "Ada"}),
            AIMessage(content=valid_proposal()),
        ),
        tmp_path / "no-graph",
        limits=JereLimits(max_tool_steps=8, enable_subject_tools=True),
    )
    assert no_graph_provider.has_graph_context is False
    got = no_graph_provider.propose(operation, run_id="run:no-graph")
    assert [e.name for e in got.entities] == ["Ada", "Acme"]
    assert captured_tools[-1] == ["get_subject_excerpt", "search_subject_text"]
    assert "at most 8 total tool call(s)" in captured_prompts[-1]
    assert "search_entities" not in captured_prompts[-1]
    assert not seen_graph

    # With known_entities provided, graph tools are bound and callable.
    known = EntityRecord(
        entity_id="entity:ada",
        version_id="v:ada",
        labels=("Person",),
        visibility=visibility(),
        properties=Properties({"name": "Ada"}),
    )
    with_graph_op, _ = exposed_operation(tmp_path, "Ada works at Acme", (known,))
    with_graph_provider = provider(
        fake_tool_model(
            tool_call("search_entities", {"query": "Ada"}),
            AIMessage(content=valid_proposal()),
        ),
        tmp_path / "with-graph",
        known_entities=(known,),
        limits=JereLimits(max_tool_steps=10),
    )
    assert with_graph_provider.has_graph_context is True
    assert with_graph_provider.tools_spec != no_graph_provider.tools_spec
    got_graph = with_graph_provider.propose(with_graph_op, run_id="run:with-graph")
    assert [e.name for e in got_graph.entities] == ["Ada", "Acme"]
    assert "search_entities" in captured_tools[-1]
    assert "at most 10 total tool call(s)" in captured_prompts[-1]
    assert len(seen_graph) == 1


def test_request_timeout_abstains_cleanly(tmp_path):
    import time

    from langchain_core.outputs import ChatGeneration, ChatResult

    class SlowChatModel(ScriptedChatModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            time.sleep(0.25)
            return ChatResult(
                generations=[ChatGeneration(message=AIMessage(content=valid_proposal()))]
            )

    operation, _ = operation_for()
    slow = SlowChatModel(messages=iter([AIMessage(content=valid_proposal())]))
    the_provider = provider(
        slow,
        tmp_path,
        max_attempts=2,
        limits=JereLimits(request_timeout_seconds=0.05),
    )

    got = the_provider.propose(operation, run_id="run:timeout")

    assert got.entities == () and got.relations == ()
    assert the_provider.report.abstained is True
    assert "timed out" in (the_provider.report.reason or "")
    assert the_provider.invocations == 1


def test_from_provider_propagates_request_timeout_seconds(tmp_path):
    from synirmos.integrations.llm_providers.base import (
        ChatModelConfig,
        EmbeddingModelConfig,
        LLMProvider,
        ProviderConfig,
    )

    seen_configs: list[ChatModelConfig] = []

    class DummyConfig(ProviderConfig):
        provider: str = "dummy"

    class DummyProvider(LLMProvider[DummyConfig]):
        provider_name = "dummy"
        config_type = DummyConfig

        def _create_chat_model(self, config: ChatModelConfig):
            seen_configs.append(config)
            return fake_model(valid_proposal())

        def _create_embedding_model(self, config: EmbeddingModelConfig):
            raise NotImplementedError

    extractor = JereExtractor.from_provider(
        DummyProvider(),
        "dummy-model",
        cache=AgentCache(tmp_path / "cache.json"),
        vocabulary=vocabulary(),
        limits=JereLimits(request_timeout_seconds=17.5),
    )
    assert extractor.limits.request_timeout_seconds == 17.5
    assert seen_configs[0].timeout == 17.5


def test_repeated_entity_quote_grounds_all_verbatim_spans(tmp_path):
    from synirmos.processing.agentic import evidence_spans_for, locate_all_quotes

    text = "The Aurora method works; Aurora method scales; Aurora method holds."
    assert locate_all_quotes(text, "Aurora method") == ((4, 17), (25, 38), (47, 60))
    operation, _ = operation_for(text=text)
    spans = evidence_spans_for(operation.subject, "Aurora method")
    assert len(spans) == 3
    assert [(s.start, s.end) for s in spans] == [(4, 17), (25, 38), (47, 60)]

    proposal = json.dumps(
        {
            "entities": [
                {
                    "key": "e0",
                    "name": "Aurora method",
                    "class_id": "Organization",
                    "evidence_quotes": ["Aurora method"],
                }
            ],
            "relations": [],
            "abstained": False,
            "rationale": "Repeated verbatim mention.",
        }
    )
    the_provider = provider(fake_model(proposal), tmp_path)
    got = the_provider.propose(operation, run_id="run:multi")
    assert len(got.entities) == 1
    assert len(got.entities[0].evidence) == 3
    assert [(ev.span.start, ev.span.end) for ev in got.entities[0].evidence] == [
        (4, 17),
        (25, 38),
        (47, 60),
    ]


def test_inline_known_entities_respects_exposure_and_disable_graph_tools(tmp_path):
    from synirmos.core.context import ContextExposure, RecordReference
    from synirmos.core.limits import ReadUsage

    operation, _ = operation_for()
    exposed_entity = EntityRecord(
        entity_id="entity:ada",
        version_id="v1",
        labels=("Person",),
        properties={"name": "Ada", "class_id": "Person"},
        visibility=operation.subject.visibility,
        evidence_ids=("ev:1",),
    )
    hidden_entity = EntityRecord(
        entity_id="entity:secret",
        version_id="v1",
        labels=("Person",),
        properties={"name": "Secret", "class_id": "Person"},
        visibility=operation.subject.visibility,
        evidence_ids=("ev:2",),
    )
    receipt = RecordReference(
        record_id="entity:ada",
        version_id="v1",
        payload_fingerprint=json_fingerprint(exposed_entity.model_dump(mode="json")),
    )
    exposure = ExposureSet(
        scope=operation.exposure.scope,
        contexts=(
            ContextExposure(
                scope_fingerprint=operation.exposure.scope.fingerprint,
                context_fingerprint=json_fingerprint("ctx"),
                entity_versions=(receipt,),
                relationship_versions=(),
                evidence_versions=(),
                usage=ReadUsage(results=1, output_bytes=1),
            ),
        ),
    )
    op = operation.model_copy(update={"exposure": exposure})

    seen_tools: list[list[str]] = []
    seen_humans: list[str] = []

    class CapturingChatModel(ScriptedChatModel):
        def bind_tools(self, tools, **kwargs):
            seen_tools.append([tool.name for tool in tools])
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            seen_humans.append(str(messages[-1].content))
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    reply = json.dumps(
        {
            "entities": [
                {
                    "key": "e0",
                    "name": "Ada",
                    "class_id": "Person",
                    "evidence_quotes": ["Ada"],
                    "reuse": "entity:ada",
                },
                {
                    "key": "e1",
                    "name": "Acme",
                    "class_id": "Organization",
                    "evidence_quotes": ["Acme"],
                },
            ],
            "relations": [],
            "abstained": False,
            "rationale": "Inline known entity reuse.",
        }
    )
    unexposed_provider = provider(
        CapturingChatModel(messages=iter([AIMessage(content=reply)])),
        tmp_path / "unexposed",
        known_entities=(exposed_entity, hidden_entity),
        limits=JereLimits(inline_known_entities=16, enable_graph_tools=False),
    )
    with pytest.raises(ValueError, match="not in the exposure set"):
        unexposed_provider.propose(op, run_id="run:unexposed")

    the_provider = provider(
        CapturingChatModel(messages=iter([AIMessage(content=reply)])),
        tmp_path / "inline-notools",
        known_entities=(exposed_entity,),
        limits=JereLimits(inline_known_entities=16, enable_graph_tools=False),
    )
    got = the_provider.propose(op, run_id="run:inline")
    assert got.entities[0].reuse_entity_id == "entity:ada"
    assert "entity:ada" in seen_humans[0]
    assert "entity:secret" not in seen_humans[0]
    assert seen_tools == []

    # Reused entities that omit name/class_id are hydrated from the verified exposed record,
    # and relation endpoints referencing {"reuse": ...} or the exposed ID normalize cleanly.
    shorthand_reply = json.dumps(
        {
            "entities": [
                {"key": "e0", "reuse": "entity:ada", "evidence_quotes": ["Ada"]},
                {
                    "key": "e1",
                    "name": "Acme",
                    "class_id": "Organization",
                    "evidence_quotes": ["Acme"],
                },
            ],
            "relations": [
                {
                    "key": "r0",
                    "source": {"reuse": "entity:ada"},
                    "target": "e1",
                    "predicate_id": "worksFor",
                    "evidence_quotes": ["Ada works at Acme"],
                }
            ],
            "abstained": False,
            "rationale": "Shorthand reuse.",
        }
    )
    shorthand_provider = provider(
        fake_model(shorthand_reply),
        tmp_path / "shorthand-reuse",
        known_entities=(exposed_entity,),
        limits=JereLimits(inline_known_entities=16, enable_graph_tools=False),
    )
    got_short = shorthand_provider.propose(op, run_id="run:short")
    assert len(got_short.entities) == 2
    assert got_short.entities[0].name == "Ada"
    assert got_short.entities[0].class_id == "Person"
    assert got_short.entities[0].reuse_entity_id == "entity:ada"
    assert len(got_short.relations) == 1
    assert got_short.relations[0].subject_key == "e0"
