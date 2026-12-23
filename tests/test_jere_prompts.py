"""Pure prompt builders and explicit JERE limits.

Prompts are deterministic and versioned; limits are ordinary constructor values
whose identity participates in the cache key. No model, graph, or TOML surface
is introduced here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from synirmos.processing.agentic import (
    JERE_PROMPT_VERSION,
    JereLimits,
    ProposerVocabulary,
    feedback_message,
    subject_message,
    system_message,
    tool_specs,
)
from tests.test_jere_basic import (
    fake_model,
    operation_for,
    provider,
    valid_proposal,
    vocabulary,
)

FIXTURE = Path(__file__).parent / "fixtures" / "jere" / "prompts.json"


class _SearchArgs(BaseModel):
    query: str = ""
    limit: int = Field(default=20, ge=1, le=50)


def _search_entities(query: str = "", limit: int = 20) -> str:
    return ""


def _get_entity(entity_id: str) -> str:
    return ""


def _prompt_tools():
    return [
        StructuredTool.from_function(
            func=_search_entities,
            name="search_entities",
            description="Search exposed entities by name, description, or ID substring.",
            args_schema=_SearchArgs,
        ),
        StructuredTool.from_function(
            func=_get_entity,
            name="get_entity",
            description="Fetch one exposed entity by exact ID.",
        ),
    ]


def _render_prompts() -> dict[str, str]:
    operation, _ = operation_for(text="Ada works at Acme")
    vocab: ProposerVocabulary = vocabulary()
    tools = _prompt_tools()
    return {
        "version": JERE_PROMPT_VERSION,
        "tools": tool_specs(tools),
        "system": system_message(
            vocab,
            tools,
            max_entities=32,
            max_relations=64,
            max_tool_steps=JereLimits().max_tool_steps,
        ),
        "subject": subject_message(operation.subject, max_context_chars=4000),
        "feedback": feedback_message("Invalid proposal: missing evidence."),
    }


def test_prompt_builders_match_the_versioned_golden():
    assert _render_prompts() == json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_prompt_builders_are_pure_and_do_not_mutate_inputs():
    first = _render_prompts()
    second = _render_prompts()

    assert first == second
    assert "Person" in first["system"]
    assert "worksFor" in first["system"]
    assert "at most 32 entities and 64 relations" in first["system"]
    assert first["subject"].endswith("Ada works at Acme")


def test_prompt_limits_render_into_the_builder():
    operation, _ = operation_for(text="Ada works at Acme")
    rendered = system_message(
        vocabulary(),
        _prompt_tools(),
        max_entities=7,
        max_relations=9,
        max_tool_steps=6,
    )

    assert "at most 7 entities and 9 relations" in rendered
    assert "at most 6 total tool call(s)" in rendered
    assert subject_message(operation.subject, max_context_chars=3).endswith("Ada")

    no_tools = system_message(
        vocabulary(),
        _prompt_tools(),
        max_entities=7,
        max_relations=9,
        max_tool_steps=0,
    )
    assert "No context tools are available" in no_tools
    assert "search_entities" not in no_tools

    empty_tools = system_message(vocabulary(), (), max_entities=7, max_relations=9)
    assert "No context tools are available" in empty_tools


def test_limits_validate_bounds():
    with pytest.raises(ValueError):
        JereLimits(max_context_chars=0)
    with pytest.raises(ValueError):
        JereLimits(max_observation_chars=0)
    with pytest.raises(ValueError):
        JereLimits(max_entities=0)
    with pytest.raises(ValueError):
        JereLimits(max_relations=0)
    with pytest.raises(ValueError):
        JereLimits(max_tool_steps=-1)
    with pytest.raises(ValueError):
        JereLimits(request_timeout_seconds=0)
    assert JereLimits().max_tool_steps == 10
    assert JereLimits().request_timeout_seconds == 30.0
    assert JereLimits(request_timeout_seconds=None).request_timeout_seconds is None


def test_context_limit_abstains_before_calling_the_model(tmp_path):
    operation, _ = operation_for(text="Ada works at Acme")
    the_provider = provider(
        fake_model(valid_proposal()),
        tmp_path,
        limits=JereLimits(max_context_chars=4),
    )

    got = the_provider.propose(operation, run_id="run:1")

    assert not got.entities and not got.relations
    assert the_provider.report.abstained is True
    assert "context limit" in (the_provider.report.reason or "")
    assert the_provider.invocations == 0


def test_limits_and_prompt_version_invalidate_the_cache(tmp_path):
    operation, _ = operation_for()
    model = fake_model(valid_proposal(), valid_proposal(), valid_proposal())
    small = JereLimits(max_entities=8)

    first = provider(model, tmp_path)
    assert first.propose(operation, run_id="run:1").entities
    assert first.report.cached is False

    second = provider(model, tmp_path, limits=small)
    assert second.propose(operation, run_id="run:2").entities
    assert second.report.cached is False

    same = provider(model, tmp_path, limits=small)
    assert same.propose(operation, run_id="run:3").entities
    assert same.report.cached is True
    assert same.invocations == 0

    changed_prompt = provider(model, tmp_path, limits=small, prompt_version="v2")
    assert changed_prompt.propose(operation, run_id="run:4").entities
    assert changed_prompt.report.cached is False
    assert changed_prompt.invocations == 1
