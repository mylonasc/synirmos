"""Explicit test fake: capitalized mentions and arbitrary compatible relations.

Matching quote bytes is not semantic support. Never treat this fake's class or
relation choices (including negation) as extraction/validation acceptance.
"""

from __future__ import annotations

import re
from typing import Any

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.documents import SourceSpan
from ..core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    ExtractionSubject,
    RelationCandidate,
)
from ..core.primitives import FrozenModel
from .schema import ExtractionSchema

_CAPITAL = re.compile(r"\b[A-Z][\w\-]*\b")


def _byte_span(subject: ExtractionSubject, start_char: int, end_char: int) -> SourceSpan:
    encoding = subject.revision.encoding.lower()
    byte_encoding = "utf-8" if encoding == "utf-8-sig" else encoding
    bom = (
        3
        if encoding == "utf-8-sig"
        and (subject.span.end - subject.span.start) == len(subject.text.encode("utf-8")) + 3
        else 0
    )
    prefix = len(subject.text[:start_char].encode(byte_encoding))
    length = len(subject.text[start_char:end_char].encode(byte_encoding))
    start = subject.span.start + bom + prefix
    return SourceSpan(
        revision_id=subject.span.revision_id,
        content=subject.span.content,
        start=start,
        end=start + length,
    )


class CapitalizedMentionFake:
    """Test wiring only; schema-compatible output is not semantic validation."""

    def __init__(self, schema: ExtractionSchema) -> None:
        self._schema = schema

    @property
    def schema(self) -> ExtractionSchema:
        return self._schema

    @property
    def task_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation="synirmos.extraction.fakes:CapitalizedMentionFake",
            implementation_version="1",
            config_fingerprint=json_fingerprint({"schema": self._schema.fingerprint}),
        )

    @property
    def model_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation="synirmos.extraction.fakes:CapitalizedMentionFake/no-model",
            implementation_version="0",
            config_fingerprint=json_fingerprint({}),
        )

    @property
    def prompt_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation="synirmos.extraction.fakes:CapitalizedMentionFake/no-prompt",
            implementation_version="0",
            config_fingerprint=json_fingerprint({}),
        )

    @property
    def tools_spec(self) -> ArtifactSpec:
        return ArtifactSpec(
            implementation="synirmos.extraction.fakes:CapitalizedMentionFake/no-tools",
            implementation_version="0",
            config_fingerprint=json_fingerprint({}),
        )

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        if operation.profile.schema_fingerprint != self._schema.fingerprint:
            raise ValueError("Extraction schema fingerprint mismatch; rebuild the operation")
        subject = operation.subject
        limits = operation.profile.limits
        names: list[tuple[str, int, int]] = []
        seen: set[str] = set()
        for match in _CAPITAL.finditer(subject.text):
            name = match.group(0)
            if name not in seen:
                seen.add(name)
                names.append((name, match.start(), match.end()))
            if len(names) >= limits.max_entities:
                break
        entities: list[EntityCandidate] = []
        for index, (name, start, end) in enumerate(names):
            if not self._schema.allowed_classes:
                break
            class_id = self._schema.allowed_classes[index % len(self._schema.allowed_classes)]
            span = _byte_span(subject, start, end)
            entities.append(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key=f"e{index}",
                    name=name,
                    class_id=class_id,
                    evidence=(
                        EvidenceSpan(span=span, quote=name, encoding=subject.revision.encoding),
                    ),
                )
            )
        relations: list[RelationCandidate] = []
        if len(entities) >= 2 and self._schema.allowed_predicates and limits.max_relations >= 1:
            first, second = entities[0], entities[1]
            predicate = _compatible_predicate(self._schema, first.class_id, second.class_id)
            if predicate is not None:
                start = names[0][1]
                end = names[1][2]
                span = _byte_span(subject, start, end)
                relations.append(
                    RelationCandidate(
                        operation_id=operation.operation_id,
                        local_key="r0",
                        subject_key=first.local_key,
                        predicate_id=predicate,
                        object_key=second.local_key,
                        evidence=(
                            EvidenceSpan(
                                span=span,
                                quote=subject.text[start:end],
                                encoding=subject.revision.encoding,
                            ),
                        ),
                    )
                )
        # Truncate evidence deterministically without inventing new spans.
        total_evidence = sum(len(e.evidence) for e in (*entities, *relations))
        if total_evidence > limits.max_evidence_spans:
            raise ValueError("deterministic evidence exceeds extraction limits")
        return ExtractionCandidates(
            operation=operation, run_id=run_id, entities=tuple(entities), relations=tuple(relations)
        )


def _compatible_predicate(
    schema: ExtractionSchema, subject_class: str, object_class: str
) -> str | None:
    for predicate in schema.allowed_predicates:
        try:
            schema.check_predicate(predicate, subject_class, object_class)
            return predicate
        except ValueError:
            continue
    return None


class FakeToolCall(FrozenModel):
    """One scripted tool call inside a worker-safe fake model reply."""

    name: str
    args: dict[str, Any] = {}
    call_id: str = "call-1"


class FakeChatMessage(FrozenModel):
    """One scripted chat-model reply: optional tool calls plus text content."""

    content: str = ""
    tool_calls: tuple[FakeToolCall, ...] = ()


def scripted_chat_model(script: tuple[FakeChatMessage, ...]):
    """Rebuild a scripted tool-calling LangChain chat model for offline tests/workers."""

    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    class _ScriptedToolModel(GenericFakeChatModel):
        def bind_tools(self, tools: Any, **kwargs: Any):  # type: ignore[override]
            return self

    messages = [
        AIMessage(
            content=item.content,
            tool_calls=[
                {
                    "name": call.name,
                    "args": dict(call.args),
                    "id": call.call_id,
                    "type": "tool_call",
                }
                for call in item.tool_calls
            ],
        )
        for item in script
    ]
    return _ScriptedToolModel(messages=iter(messages))
