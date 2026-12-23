"""Pure, versioned prompt builders for the JERE provider.

The builders perform no I/O and never call a model, graph, or store. Prompt
identity is explicit: :data:`JERE_PROMPT_VERSION` participates in the provider
cache key, so editing a prompt requires a version bump and invalidates old
entries instead of silently reusing proposals made under different wording.

Framework tool objects are accepted only to render their existing names,
argument names and descriptions; this module does not dispatch tools.
"""

from __future__ import annotations

from collections.abc import Sequence

from langchain_core.tools import StructuredTool

from ...core.extraction import ExtractionSubject
from .vocabulary import ProposerVocabulary

__all__ = [
    "JERE_PROMPT_VERSION",
    "feedback_message",
    "subject_message",
    "system_message",
    "tool_specs",
]

JERE_PROMPT_VERSION = "v3"


def tool_specs(tools: Sequence[StructuredTool]) -> str:
    """Render tool names, sorted argument names and descriptions."""

    lines = []
    for tool in tools:
        properties = tool.args_schema.model_json_schema().get("properties", {})
        params = ", ".join(sorted(properties))
        lines.append(f"- {tool.name}({params}): {tool.description}")
    return "\n".join(lines)


def system_message(
    vocabulary: ProposerVocabulary,
    tools: Sequence[StructuredTool],
    *,
    max_entities: int,
    max_relations: int,
    max_tool_steps: int | None = None,
) -> str:
    """Build the versioned system prompt for one vocabulary, tool set, and tool budget.

    Args:
        vocabulary: Allowed ontology class and predicate identifiers.
        tools: Active tools bound for this JERE run (empty when no tools are
            enabled).
        max_entities: Maximum number of entity candidates allowed.
        max_relations: Maximum number of relation candidates allowed.
        max_tool_steps: Optional maximum number of total tool calls (including
            parallel calls) dynamically injected into the prompt.

    Returns:
        Deterministic system prompt string.
    """

    classes = ", ".join(sorted(set(vocabulary.allowed_classes))) or "(none)"
    predicates = ", ".join(sorted(set(vocabulary.allowed_predicates))) or "(none)"
    if not tools or max_tool_steps == 0:
        tool_guidance = (
            "No context tools are available; return the final extraction JSON directly "
            "from the subject text."
        )
    elif max_tool_steps is not None:
        tool_guidance = (
            f"You may make at most {max_tool_steps} total tool call(s) across the run "
            "(including parallel calls); tools are optional when the subject text is already "
            "sufficient. Available tools:\n" + tool_specs(tools)
        )
    else:
        tool_guidance = "Available tools:\n" + tool_specs(tools)
    return (
        "You are a joint entity-and-relation extractor. "
        "Use ONLY the subject text and the observations returned by the context tools. "
        "Reply with exactly one JSON object per turn: either a tool call or the final extraction "
        '{"entities": [...], "relations": [...], "abstained": false, "rationale": "..."}. '
        "New entities use caller-local keys "
        '{"key": "e0", "name": ..., "class_id": ..., "evidence_quotes": [...]} '
        f"with class_id in: {classes}, and optional "
        '"attributes": {...} and "valid_interval": {"start": ..., "end": ...}. '
        "Relations use "
        '{"key": "r0", "source": ..., "target": ..., "predicate_id": ..., '
        '"polarity": "positive"|"negative", "evidence_quotes": [...]} '
        f"with predicate_id in: {predicates}, and optional "
        '"attributes": {...}, "valid_interval": {"start": ..., "end": ...}, '
        '"epistemic_world": "world"|..., and "holder_agent_id": ...; '
        "endpoints must be declared keys, "
        'or declare a reuse entry {"key": ..., "reuse": "<exposed-ID>", ...} '
        "to link an already observed entity. "
        f"Return at most {max_entities} entities and {max_relations} relations. "
        "Every evidence quote must be an exact, unique substring of the subject text. "
        "Never invent identifiers, classes, or predicates. "
        "If the evidence is insufficient, return the abstain object "
        '{"entities": [], "relations": [], "abstained": true, "rationale": "..."}. ' + tool_guidance
    )


def subject_message(subject: ExtractionSubject, *, max_context_chars: int) -> str:
    """Render the first user turn, bounded by the caller's context limit."""

    return f"Subject {subject.subject_id}:\n{subject.text[:max_context_chars]}"


def feedback_message(text: str) -> str:
    """Render a validation/retry note as the next user turn."""

    return text
