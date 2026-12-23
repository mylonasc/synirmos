"""Strategy registry: one source of truth for API metadata and adapter wiring."""

from __future__ import annotations

from typing import Any

from synirmos.extraction.schema import ExtractionSchema

from ..fields import normalize_config
from ..models import ClassSpec, PredicateSpec
from . import gliner, gliner_relex, heuristic, ollama, resolution
from .base import ProposalOutcome, StudioExtractor


class StrategyUnavailable(RuntimeError):
    """The strategy exists but cannot run in this environment."""

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint


_NER_MODULES = {
    "heuristic": heuristic,
    "ollama": ollama,
    "gliner": gliner,
    "gliner-relex": gliner_relex,
}

_DEFAULT_NER = "heuristic"


def ner_ids() -> list[str]:
    return list(_NER_MODULES)


def fields_for(strategy_id: str) -> list[dict[str, Any]]:
    try:
        module = _NER_MODULES[strategy_id]
    except KeyError as exc:
        raise ValueError(f"unknown extraction strategy {strategy_id!r}") from exc
    return module.fields_for()


def resolution_fields_for(strategy_id: str) -> list[dict[str, Any]]:
    return resolution.fields_for(strategy_id)


def normalize_ner_config(
    strategy_id: str, config: dict[str, Any] | None
) -> tuple[dict[str, Any], list[str]]:
    return normalize_config(fields_for(strategy_id), config)


def normalize_resolution_config(
    strategy_id: str, config: dict[str, Any] | None
) -> tuple[dict[str, Any], list[str]]:
    return normalize_config(resolution_fields_for(strategy_id), config)


def create_extractor(
    strategy_id: str,
    schema: ExtractionSchema,
    classes: list[ClassSpec],
    predicates: list[PredicateSpec],
    config: dict[str, Any],
) -> StudioExtractor:
    if strategy_id == "heuristic":
        return heuristic.HeuristicExtractor(schema, classes, predicates, config)
    if strategy_id == "gliner":
        try:
            return gliner.StudioGlinerExtractor(schema, classes, predicates, config)
        except RuntimeError as exc:
            raise StrategyUnavailable(str(exc), hint=gliner.INSTALL_HINT) from exc
    if strategy_id == "gliner-relex":
        try:
            return gliner_relex.StudioGlinerRelexExtractor(schema, classes, predicates, config)
        except RuntimeError as exc:
            raise StrategyUnavailable(str(exc), hint=gliner_relex.INSTALL_HINT) from exc
    if strategy_id == "ollama":
        return ollama.OllamaExtractor(schema, classes, predicates, config)
    raise ValueError(f"unknown extraction strategy {strategy_id!r}")


def catalog(*, ollama_base_url: str | None = None) -> dict[str, Any]:
    """Descriptors for every strategy, including unavailable ones and hints."""

    strategies = [
        heuristic.descriptor_for(),
        ollama.descriptor_for(ollama_base_url) if ollama_base_url else ollama.descriptor_for(),
        gliner.descriptor_for(),
        gliner_relex.descriptor_for(),
    ]
    return {
        "strategies": strategies,
        "resolutions": resolution.descriptors(),
        "defaults": {
            "ner_strategy": _DEFAULT_NER,
            "resolution_strategy": resolution.DEFAULT_RESOLUTION,
        },
    }


__all__ = [
    "ProposalOutcome",
    "StrategyUnavailable",
    "StudioExtractor",
    "catalog",
    "create_extractor",
    "fields_for",
    "ner_ids",
    "normalize_ner_config",
    "normalize_resolution_config",
    "resolution_fields_for",
]
