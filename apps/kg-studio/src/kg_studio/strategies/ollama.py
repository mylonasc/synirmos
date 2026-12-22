"""Ollama chat extraction: an explicit, bounded local LLM proposer.

The adapter prompts for JSON, but trusts nothing: class/predicate IDs must be in
the caller schema, quoted surfaces must be found in the subject text, and every
candidate still passes the library's schema and byte-verification boundary.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any

from synirmos.core.extraction import (
    EntityCandidate,
    ExtractionCandidates,
    ExtractionOperation,
    RelationCandidate,
)
from synirmos.extraction.schema import ExtractionSchema
from synirmos.integrations.llm_providers.ollama import list_installed_models

from ..config import OLLAMA_DEFAULT_BASE_URL
from ..models import ClassSpec, PredicateSpec
from ..neutral import artifact, evidence_span
from .base import ProposalOutcome, descriptor

_FIELDS = [
    {
        "key": "model",
        "label": "Ollama model",
        "type": "select",
        "default": "qwen3.8:27b",
        "options_source": "ollama_models",
        "help": "Installed local models; refresh after pulling a new one.",
    },
    {
        "key": "temperature",
        "label": "Temperature",
        "type": "slider",
        "default": 0.0,
        "min": 0.0,
        "max": 1.0,
        "step": 0.05,
    },
    {
        "key": "num_ctx",
        "label": "Context window",
        "type": "number",
        "default": 8192,
        "min": 2048,
        "max": 32768,
        "step": 1024,
        "integer": True,
        "advanced": True,
    },
    {
        "key": "timeout",
        "label": "Request timeout (s)",
        "type": "number",
        "default": 120,
        "min": 10,
        "max": 600,
        "step": 10,
        "integer": True,
        "advanced": True,
    },
    {
        "key": "max_entities",
        "label": "Entities per chunk",
        "type": "number",
        "default": 60,
        "min": 5,
        "max": 200,
        "step": 5,
        "integer": True,
    },
    {
        "key": "include_relations",
        "label": "Extract relations",
        "type": "boolean",
        "default": True,
    },
    {
        "key": "base_url",
        "label": "Ollama base URL",
        "type": "text",
        "default": OLLAMA_DEFAULT_BASE_URL,
        "advanced": True,
        "help": "The studio only calls the URL you configure here.",
    },
    {
        "key": "instructions",
        "label": "Extra instructions",
        "type": "textarea",
        "default": "",
        "advanced": True,
        "placeholder": "Optional domain guidance appended to the prompt.",
    },
]

_SYSTEM = (
    "You are a precise information-extraction engine. Return a single JSON object "
    "and no prose. Never invent identifiers, entity surfaces or relations."
)


def descriptor_for(base_url: str = OLLAMA_DEFAULT_BASE_URL) -> dict[str, Any]:
    models, error = list_models(base_url, timeout=1.5)
    details = [
        "Sends each chunk to a local Ollama chat model and validates the JSON reply.",
        "Surfaces are grounded against source text; unknown IDs are discarded.",
        "Not a canonical publisher: every proposal stays review-only.",
    ]
    if error:
        details.append(f"Ollama probe failed: {error}")
    return descriptor(
        strategy_id="ollama",
        name="Ollama chat LLM",
        kind="ner",
        status="ready" if not error else "unavailable",
        summary="Local instruction-following extraction with grounded surfaces.",
        details=details,
        fields=_FIELDS,
        capabilities={"relations": True, "confidence": True, "external": True, "llm": True},
        install_hint=None
        if not error
        else "Start Ollama and pull a chat model, for example: ollama pull qwen3.8:27b",
        tag=f"{len(models)} models" if models else "local LLM",
    )


def list_models(base_url: str, *, timeout: float = 4.0) -> tuple[list[str], str | None]:
    try:
        installed = list_installed_models(base_url=base_url, timeout=timeout)
    except Exception as exc:
        return [], str(exc)
    names = sorted({item.name.strip() for item in installed if item.name.strip()})
    return names, None


def _build_prompt(
    operation: ExtractionOperation,
    classes: list[ClassSpec],
    predicates: list[PredicateSpec],
    config: dict[str, Any],
) -> tuple[str, str]:
    class_lines = [
        f"- {item.id} | {item.name} | {item.description or 'no description'}" for item in classes
    ]
    predicate_lines = [
        f"- {item.id} | {item.name} | subject: {item.subject_classes or 'any'} | "
        f"object: {item.object_classes or 'any'}"
        for item in predicates
    ]
    relations = bool(config.get("include_relations", True))
    schema = {
        "entities": [{"text": "exact surface", "class_id": "allowed id", "confidence": 0.0}],
        "relations": (
            [
                {
                    "subject": "exact subject surface",
                    "object": "exact object surface",
                    "predicate_id": "allowed id",
                    "confidence": 0.0,
                }
            ]
            if relations
            else []
        ),
    }
    extra = str(config.get("instructions", "")).strip()
    user = "\n".join(
        [
            "Allowed classes (id | label | description):",
            *class_lines,
            "",
            "Allowed predicates (id | label | domain | range):",
            *predicate_lines,
            "",
            f"Return at most {int(config.get('max_entities', 60))} entities."
            + (" Include relations." if relations else " Do not include relations."),
            "Surface text must be copied verbatim from the input.",
            f"JSON shape: {json.dumps(schema)}",
            *([f"Domain guidance: {extra}"] if extra else []),
            "",
            "INPUT:",
            operation.subject.text,
        ]
    )
    return _SYSTEM, user


class OllamaExtractor:
    name = "ollama"
    version = "1"

    def __init__(
        self,
        schema: ExtractionSchema,
        classes: list[ClassSpec],
        predicates: list[PredicateSpec],
        config: dict[str, Any],
    ) -> None:
        self._schema = schema
        self._classes = classes
        self._predicates = predicates
        self._config = config
        self._classes_by_id = {item.id: item for item in classes}
        self._predicates_by_id = {item.id: item for item in predicates}
        self.outcome = ProposalOutcome()

    @property
    def task_spec(self):
        return artifact(
            "ollama/task",
            config={
                "schema": self._schema.fingerprint,
                "config": {key: value for key, value in self._config.items() if key != "base_url"},
            },
        )

    @property
    def model_spec(self):
        return artifact(
            "ollama/model",
            version="1",
            config={
                "model": self._config.get("model"),
                "temperature": self._config.get("temperature"),
                "num_ctx": self._config.get("num_ctx"),
            },
        )

    @property
    def prompt_spec(self):
        return artifact("ollama/prompt", config={"system": _SYSTEM})

    @property
    def tools_spec(self):
        return artifact("ollama/no-tools")

    # -- request ------------------------------------------------------------

    def _chat(self, system: str, user: str) -> tuple[str, dict[str, Any]]:
        base_url = str(self._config.get("base_url", OLLAMA_DEFAULT_BASE_URL)).rstrip("/")
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("Ollama base URL must use http(s)")
        body = json.dumps(
            {
                "model": self._config["model"],
                "stream": False,
                "format": "json",
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "options": {
                    "temperature": float(self._config.get("temperature", 0.0)),
                    "num_ctx": int(self._config.get("num_ctx", 8192)),
                },
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            f"{base_url}/api/chat",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        timeout = float(self._config.get("timeout", 120))
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"Ollama HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Ollama request failed: {exc.reason}") from exc
        message = payload.get("message") or {}
        content = str(message.get("content", "")).strip()
        telemetry = {
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "eval_count": payload.get("eval_count"),
            "prompt_eval_count": payload.get("prompt_eval_count"),
            "model": payload.get("model", self._config.get("model")),
            "thinking_chars": len(str(message.get("thinking", "") or "")),
        }
        return content, telemetry

    # -- proposal -----------------------------------------------------------

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        text = operation.subject.text
        self.outcome = ProposalOutcome()
        system, user = _build_prompt(operation, self._classes, self._predicates, self._config)
        content, telemetry = self._chat(system, user)
        payload = _parse_json(content)
        raw_entities = payload.get("entities", [])
        raw_relations = (
            payload.get("relations", []) if self._config.get("include_relations", True) else []
        )
        if not isinstance(raw_entities, list):
            raw_entities = []
        if not isinstance(raw_relations, list):
            raw_relations = []
        groups: dict[tuple[str, str], list[tuple[int, int]]] = {}
        confidence_by_group: dict[tuple[str, str], float] = {}
        order: list[tuple[str, str]] = []
        dropped = 0
        for item in raw_entities:
            if not isinstance(item, dict):
                dropped += 1
                continue
            class_id = str(item.get("class_id", "")).strip()
            surface = str(item.get("text", "")).strip()
            if class_id not in self._classes_by_id or not surface:
                dropped += 1
                continue
            spans = _find_surfaces(text, surface, item)
            if not spans:
                dropped += 1
                continue
            key = (class_id, surface)
            if key not in groups:
                groups[key] = []
                order.append(key)
            confidence_by_group[key] = max(confidence_by_group.get(key, 0.0), _confidence(item))
            for span in spans:
                if span not in groups[key]:
                    groups[key].append(span)
        local_by_group: dict[tuple[str, str], str] = {}
        entities: list[EntityCandidate] = []
        max_entities = int(self._config.get("max_entities", 60))
        if len(order) > max_entities:
            self.outcome.warnings.append(
                f"entity budget reached: kept {max_entities} of {len(order)} model items"
            )
        for index, key in enumerate(order[:max_entities]):
            class_id, surface = key
            spans = sorted(groups[key])[:6]
            local_key = f"e{index}"
            local_by_group[key] = local_key
            entities.append(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key=local_key,
                    name=surface,
                    class_id=class_id,
                    evidence=tuple(evidence_span(operation, start, end) for start, end in spans),
                )
            )
            self.outcome.confidence[f"entity:{local_key}"] = confidence_by_group[key]
        relations: list[RelationCandidate] = []
        seen: set[tuple[str, str, str]] = set()
        for item in raw_relations:
            if not isinstance(item, dict):
                dropped += 1
                continue
            predicate_id = str(item.get("predicate_id", "")).strip()
            subject = str(item.get("subject", "")).strip()
            obj = str(item.get("object", "")).strip()
            if predicate_id not in self._predicates_by_id or not subject or not obj:
                dropped += 1
                continue
            subject_key = _match_group(groups, local_by_group, subject)
            object_key = _match_group(groups, local_by_group, obj)
            if subject_key is None or object_key is None or subject_key == object_key:
                dropped += 1
                continue
            predicate = self._predicates_by_id[predicate_id]
            subject_class = next(
                class_id for (class_id, _name), key in local_by_group.items() if key == subject_key
            )
            object_class = next(
                class_id for (class_id, _name), key in local_by_group.items() if key == object_key
            )
            if predicate.subject_classes and subject_class not in predicate.subject_classes:
                dropped += 1
                continue
            if predicate.object_classes and object_class not in predicate.object_classes:
                dropped += 1
                continue
            dedupe = (subject_key, predicate_id, object_key)
            if dedupe in seen:
                continue
            seen.add(dedupe)
            quote = str(item.get("quote", "") or "").strip()
            span = _relation_span(text, subject, obj, quote)
            if span is None:
                dropped += 1
                continue
            local_key = f"r{len(relations)}"
            relations.append(
                RelationCandidate(
                    operation_id=operation.operation_id,
                    local_key=local_key,
                    subject_key=subject_key,
                    predicate_id=predicate_id,
                    object_key=object_key,
                    evidence=(evidence_span(operation, *span),),
                )
            )
            self.outcome.confidence[f"relation:{local_key}"] = _confidence(item)
        if dropped:
            self.outcome.warnings.append(f"discarded {dropped} ungrounded or off-schema items")
        self.outcome.diagnostics.update(
            {
                "backend": "ollama",
                **telemetry,
                "response_chars": len(content),
                "entities_kept": len(entities),
                "relations_kept": len(relations),
                "items_dropped": dropped,
            }
        )
        return ExtractionCandidates(
            operation=operation,
            run_id=run_id,
            entities=tuple(entities),
            relations=tuple(relations),
        )


def _confidence(item: dict[str, Any]) -> float:
    value = item.get("confidence", 0.7)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.7
    return round(min(1.0, max(0.0, number)), 3)


def _parse_json(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise RuntimeError("the model did not return a JSON object")
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON from the model: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("the model returned JSON that is not an object")
    return payload


def _find_surfaces(text: str, surface: str, item: dict[str, Any]) -> list[tuple[int, int]]:
    start, end = item.get("start"), item.get("end")
    if isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(text):
        if text[start:end] == surface:
            return [(start, end)]
    spans = []
    cursor = 0
    while len(spans) < 4:
        found = text.find(surface, cursor)
        if found < 0:
            break
        spans.append((found, found + len(surface)))
        cursor = found + max(1, len(surface))
    return spans


def _match_group(
    groups: dict[tuple[str, str], list[tuple[int, int]]],
    local_by_group: dict[tuple[str, str], str],
    surface: str,
) -> str | None:
    for (_class_id, name), key in local_by_group.items():
        if name == surface and key is not None:
            return key
    folded = surface.casefold()
    for (_class_id, name), key in local_by_group.items():
        if name.casefold() == folded:
            return key
    return None


def _unique_find(text: str, needle: str) -> int:
    """Return index only when ``needle`` occurs uniquely in ``text``; else -1."""
    first = text.find(needle)
    if first < 0 or text.find(needle, first + 1) >= 0:
        return -1
    return first


def _relation_span(text: str, subject: str, obj: str, quote: str) -> tuple[int, int] | None:
    quote = quote.strip()
    if quote:
        found = _unique_find(text, quote)
        if found >= 0:
            return found, found + len(quote)
    first = _unique_find(text, subject)
    second = _unique_find(text, obj)
    if first < 0 or second < 0:
        return None
    start = min(first, second)
    end = max(first + len(subject), second + len(obj))
    return max(0, start - 20), min(len(text), end + 20)


def fields_for() -> list[dict[str, Any]]:
    return _FIELDS
