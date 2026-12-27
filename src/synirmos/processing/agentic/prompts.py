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
from ...core.graph import EntityRecord
from ..ontology.vocabulary import OntologySlice
from .vocabulary import ProposerVocabulary

__all__ = [
    "AGENTIC_LOOP_PROMPT_VERSION",
    "JERE_PROMPT_VERSION",
    "feedback_message",
    "render_known_entities",
    "render_slice_vocabulary",
    "slice_system_message",
    "subject_message",
    "system_message",
    "tool_specs",
]

JERE_PROMPT_VERSION = "v4"
AGENTIC_LOOP_PROMPT_VERSION = "v1"


def render_known_entities(
    entities: Sequence[EntityRecord],
    *,
    max_entities: int,
    max_chars: int,
) -> str:
    """Render a compact, bounded working-set list of already-approved KG entities."""
    if not entities or max_entities < 1 or max_chars < 1:
        return ""
    lines: list[str] = []
    used = 0
    for record in entities[:max_entities]:
        props = record.properties.to_dict()
        name = str(props.get("name") or record.entity_id).strip()
        class_id = str(props.get("class_id") or (record.labels[0] if record.labels else "Entity"))
        line = f"- {record.entity_id} | {name} ({class_id})"
        extra = len(line) + (1 if lines else 0)
        if used + extra > max_chars:
            break
        lines.append(line)
        used += extra
    return "\n".join(lines)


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
            "from the subject text and any inline known entities listed below."
        )
    elif max_tool_steps is not None:
        tool_guidance = (
            f"You may make at most {max_tool_steps} total tool call(s) across the run "
            "(including parallel calls); tools are optional when the subject text and "
            "any inline known entities are already sufficient — do not call graph search "
            "tools for entities already listed inline. Available tools:\n" + tool_specs(tools)
        )
    else:
        tool_guidance = "Available tools:\n" + tool_specs(tools)
    return (
        "You are a joint entity-and-relation extractor. "
        "Use ONLY the subject text, any inline known entities provided in the prompt, "
        "and observations returned by the context tools. "
        "Reply with exactly one JSON object per turn: either a tool call or the final extraction "
        '{"entities": [...], "relations": [...], "abstained": false, "rationale": "..."}. '
        "New entities use caller-local keys "
        '{"key": "e0", "name": ..., "class_id": ..., "evidence_quotes": [...]} '
        f"with class_id in: {classes}, and optional "
        '"valid_interval": {"start": ..., "end": ...}. '
        'Omit "attributes" unless the ontology declares typed attributes; never invent undeclared attributes. '
        "To link a mentioned entity to an exposed known KG entity, include "
        '"reuse": "<exposed-ID>" on that same entity object (keeping "key", "name", "class_id", and "evidence_quotes"). '
        "Relations use "
        '{"key": "r0", "source": "e0", "target": "e1", "predicate_id": ..., '
        '"polarity": "positive"|"negative", "evidence_quotes": [...]} '
        f"with predicate_id in: {predicates}, and optional "
        '"valid_interval": {"start": ..., "end": ...}, '
        '"epistemic_world": "world"|..., and "holder_agent_id": ...; '
        'relation "source" and "target" must always be declared entity "key" strings (never raw entity IDs or objects). '
        f"Return at most {max_entities} entities and {max_relations} relations. "
        "Every entity evidence quote must be an exact verbatim substring of the subject text, "
        "and every relation evidence quote must be an exact, unique substring (e.g. the supporting sentence). "
        "Never invent identifiers, classes, or predicates. "
        "If the evidence is insufficient, return the abstain object "
        '{"entities": [], "relations": [], "abstained": true, "rationale": "..."}. ' + tool_guidance
    )


def subject_message(
    subject: ExtractionSubject,
    *,
    max_context_chars: int,
    known_entities_block: str = "",
) -> str:
    """Render the first user turn, bounded by the caller's context limit."""

    base = f"Subject {subject.subject_id}:\n{subject.text[:max_context_chars]}"
    if not known_entities_block:
        return base
    return (
        f"{base}\n\n"
        "Known approved KG entities (when an individual below appears in the subject, "
        'emit a full entity entry with "key", "name", "class_id", "evidence_quotes", and '
        '"reuse": "<entity_id>", then reference its "key" in relations; '
        "no search_entities call is needed for listed IDs):\n"
        f"{known_entities_block}"
    )


def render_slice_vocabulary(seed_slice: OntologySlice, *, max_def_chars: int = 120) -> str:
    """Render a compact seed OntologySlice with definitions & domain/range signatures."""
    class_lines: list[str] = []
    for cls in seed_slice.vocabulary.classes:
        ext = f" [{cls.external_id}]" if cls.external_id else ""
        defn = cls.definition.strip()[:max_def_chars]
        suffix = f": {defn}" if defn else ""
        class_lines.append(f"- {cls.class_id}{ext} ({cls.name}){suffix}")
    domains = seed_slice.sub_schema.domains.to_dict()
    ranges = seed_slice.sub_schema.ranges.to_dict()
    pred_lines: list[str] = []
    for prop in seed_slice.vocabulary.properties:
        dom_s = ", ".join(domains.get(prop.property_id, ("any",))[:3])
        rng_s = ", ".join(ranges.get(prop.property_id, ("any",))[:3])
        pred_lines.append(f"- {prop.property_id} ({prop.name}) [{dom_s} -> {rng_s}]")
    classes_block = "\n".join(class_lines) or "(none)"
    preds_block = "\n".join(pred_lines) or "(none)"
    return f"Seed ontology classes:\n{classes_block}\n\nSeed ontology relations:\n{preds_block}"


def slice_system_message(
    seed_slice: OntologySlice,
    tools: Sequence[StructuredTool],
    *,
    max_entities: int,
    max_relations: int,
    max_tool_steps: int,
) -> str:
    """Versioned compact system prompt for the L6 LangChain extraction+mapping+linking loop."""
    vocab_block = render_slice_vocabulary(seed_slice)
    tools_block = tool_specs(tools) if tools else "(no tools available)"
    return (
        "You are a grounded ontology-driven entity extraction, ontology-mapping, and "
        "conservative entity-disambiguation agent. Use ONLY the subject text, the compact "
        "seed ontology slice below, and observations returned by the read-only search tools.\n\n"
        f"{vocab_block}\n\n"
        f"Available tools (budget: at most {max_tool_steps} total calls):\n{tools_block}\n\n"
        "Rules:\n"
        "1. Map mentions to exact canonical ontology class_id / predicate_id from the seed slice "
        "or returned by search_ontology / get_ontology_term. Never invent IDs.\n"
        "2. Use search_graph / get_graph_entity to disambiguate mentions against existing KG entities. "
        'Only set "reuse": "<exposed-entity-id>" when unambiguous and confirmed by an exposed ID. '
        "When multiple KG entities could match or identity is uncertain, NEVER auto-merge on name "
        'similarity — omit "reuse" and record an entry in "link_suggestions" with "status": "ambiguous" '
        'or "candidate", candidate entity_ids, and rationale.\n'
        "3. Every evidence quote MUST be an exact verbatim substring of the subject text.\n"
        f"4. Return at most {max_entities} entities and {max_relations} relations.\n"
        "5. Return ONE final JSON object:\n"
        '{"entities": [{"key": "e0", "name": "...", "class_id": "onto:...", '
        '"evidence_quotes": ["..."], "reuse": "<optional-exposed-id>"}], '
        '"relations": [{"key": "r0", "source": "e0", "target": "e1", '
        '"predicate_id": "onto:...", "polarity": "positive", "evidence_quotes": ["..."]}], '
        '"link_suggestions": [{"mention_key": "e0", "status": "ambiguous"|"candidate", '
        '"candidates": [{"entity_id": "...", "name": "...", "class_id": "...", "score": 0.5}], '
        '"rationale": "..."}], "abstained": false, "rationale": "..."}'
    )


def feedback_message(text: str) -> str:
    """Render a validation/retry note as the next user turn."""

    return text
