"""Richer JERE context tools: source excerpts, text search and relation filters."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from synirmos.core.context import ContextRequest, ContextResult, ExposureSet
from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.graph import EntityRecord, Properties, RelationshipRecord
from synirmos.processing.agentic import (
    EntityView,
    ExposureParsingContext,
    InMemoryParsingContext,
    JereLimits,
    RelationView,
)
from synirmos.processing.agentic.jere_extractor import _tools_for
from tests.test_jere_basic import (
    NOW,
    fake_tool_model,
    operation_for,
    provider,
    tool_call,
    valid_proposal,
)


def _toolset(limits: JereLimits | None = None):
    context = InMemoryParsingContext(
        subject_id="subject:one",
        subject_text="Ada met Ada at Acme.",
        info_horizon=NOW,
        relations=(
            RelationView(source_id="a", target_id="b", relation="worksFor"),
            RelationView(source_id="b", target_id="c", relation="knows"),
            RelationView(source_id="a", target_id="c", relation="worksFor"),
        ),
    )
    tools = _tools_for(context, limits or JereLimits())
    return context, {tool.name: tool for tool in tools}


def test_subject_search_returns_offsets_repeated_matches_and_context():
    _, tools = _toolset()

    rendered = tools["search_subject_text"].invoke({"query": "ada", "context_chars": 2, "limit": 5})

    assert "[0:3] 'Ada'" in rendered
    assert "[8:11] 'Ada'" in rendered
    assert "window 'Ada m'" in rendered
    assert "window 't Ada a'" in rendered


def test_subject_excerpt_is_exact_clamped_and_output_bounded():
    context, tools = _toolset()
    limits = JereLimits(max_observation_chars=12)
    _, bounded_tools = _toolset(limits)

    plain = tools["get_subject_excerpt"].invoke({"start": 4, "length": 1_000})
    bounded = bounded_tools["get_subject_excerpt"].invoke({"start": 4, "length": 1_000})

    assert plain == "[4:20] met Ada at Acme."
    assert context.subject_excerpt(4, 1_000) == "met Ada at Acme."
    assert bounded.startswith("[4:")
    assert len(bounded) <= limits.max_observation_chars
    assert bounded_tools["get_subject_excerpt"].invoke({"start": 999, "length": 5}) == "[20:20] "


def test_exposure_context_limits_text_search_and_relations_to_its_view():
    operation, _ = operation_for(text="Ada works at Acme.")
    context = ExposureParsingContext(operation, operation.exposure)

    assert [match.quote for match in context.search_text("Acme")] == ["Acme"]
    assert context.subject_excerpt(0, 3) == "Ada"
    assert context.find_relations(source_id="missing") == ()


def test_tools_match_between_in_memory_and_exposure_contexts():
    operation, _ = operation_for(text="Ada works at Acme.")
    visible = operation.subject.visibility
    ada = EntityRecord(
        entity_id="topic:ada",
        version_id="v1",
        labels=("Topic",),
        properties=Properties({"name": "Ada"}),
        visibility=visible,
        evidence_ids=(),
    )
    acme = EntityRecord(
        entity_id="topic:acme",
        version_id="v1",
        labels=("Topic",),
        properties=Properties({"name": "Acme"}),
        visibility=visible,
        evidence_ids=(),
    )
    works_for = RelationshipRecord(
        relationship_id="rel:ada:acme",
        version_id="v1",
        source_id="topic:ada",
        target_id="topic:acme",
        predicate_id="worksFor",
        properties=Properties({}),
        visibility=visible,
        evidence_ids=(),
    )
    result = ContextResult.from_records(
        request=ContextRequest(subject_id="subject:one", scope=operation.exposure.scope),
        provider=ArtifactSpec(
            implementation="test:provider",
            implementation_version="1",
            config_fingerprint=json_fingerprint({}),
        ),
        entities=(ada, acme),
        relationships=(works_for,),
    )
    exposure = ExposureSet(scope=operation.exposure.scope, contexts=(result.exposure(),))
    exposed = ExposureParsingContext(operation.subject, exposure, (ada, acme), (works_for,))
    in_memory = InMemoryParsingContext(
        subject_id=operation.subject.revision.document.key.native_key,
        subject_text=operation.subject.text,
        info_horizon=operation.subject.visibility.timing.info_horizon,
        entities=(
            EntityView(entity_id="topic:ada", kind="Topic", name="Ada"),
            EntityView(entity_id="topic:acme", kind="Topic", name="Acme"),
        ),
        relations=(
            RelationView(source_id="topic:ada", target_id="topic:acme", relation="worksFor"),
        ),
    )
    calls = [
        ("search_entities", {"query": "ada"}),
        ("get_entity", {"entity_id": "topic:ada"}),
        ("list_relations", {"entity_id": "topic:ada"}),
        ("neighbors", {"entity_id": "topic:ada"}),
        ("find_relations", {"predicate": "worksFor"}),
        ("search_subject_text", {"query": "Ada"}),
        ("get_subject_excerpt", {"start": 0, "length": 3}),
    ]
    memory_tools = {tool.name: tool for tool in _tools_for(in_memory, JereLimits())}
    exposure_tools = {tool.name: tool for tool in _tools_for(exposed, JereLimits())}

    for name, args in calls:
        assert exposure_tools[name].invoke(args) == memory_tools[name].invoke(args), name


def test_relation_candidates_filter_source_target_and_predicate():
    _, tools = _toolset()

    by_source = tools["find_relations"].invoke({"source_id": "a", "predicate": "worksFor"})
    by_target = tools["find_relations"].invoke({"target_id": "c"})
    exact = tools["find_relations"].invoke(
        {"source_id": "a", "target_id": "c", "predicate": "worksFor"}
    )
    missing = tools["find_relations"].invoke({"source_id": "missing"})

    assert by_source.splitlines() == [
        "- a --worksFor--> b",
        "- a --worksFor--> c",
    ]
    assert by_target.splitlines() == [
        "- b --knows--> c",
        "- a --worksFor--> c",
    ]
    assert exact == "- a --worksFor--> c"
    assert missing == ""


def test_richer_tool_schemas_reject_malformed_arguments():
    _, tools = _toolset()

    with pytest.raises(ValidationError):
        tools["get_subject_excerpt"].invoke({"start": -1})
    with pytest.raises(ValidationError):
        tools["search_subject_text"].invoke({"query": ""})
    with pytest.raises(ValidationError):
        tools["search_subject_text"].invoke({"query": "Ada", "limit": 0})
    with pytest.raises(ValidationError):
        tools["find_relations"].invoke({"limit": 0})


def test_provider_dispatches_richer_tools_and_recovers_from_malformed_args(tmp_path):
    operation, _ = operation_for(text="Ada works at Acme.")
    model = fake_tool_model(
        AIMessage(
            content="",
            tool_calls=[
                *tool_call("search_subject_text", {"query": "Acme", "context_chars": 4}).tool_calls,
                *tool_call("get_subject_excerpt", {"start": 0, "length": 4}, "call-2").tool_calls,
                *tool_call("find_relations", {}, "call-3").tool_calls,
            ],
        ),
        tool_call("search_subject_text", {"query": ""}, "call-4"),
        AIMessage(content=valid_proposal()),
    )
    the_provider = provider(
        model,
        tmp_path,
        limits=JereLimits(max_tool_steps=4, max_observation_chars=64, enable_subject_tools=True),
    )

    got = the_provider.propose(operation, run_id="run:1")

    assert [entity.local_key for entity in got.entities] == ["e0", "e1"]
    assert the_provider.report.tool_steps == 4
    assert the_provider.report.abstained is False
    assert the_provider.invocations == 1
