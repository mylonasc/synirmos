"""GLiNER2 adapter over the library extractor, with availability detection."""

from __future__ import annotations

import dataclasses
import importlib.util
from typing import Any

from synirmos.core.extraction import ExtractionCandidates, ExtractionOperation
from synirmos.extraction.gliner import (
    DEFAULT_MODEL_ID,
    DEVICES,
    WORD_SPLITTERS,
    GlinerExtractor,
)
from synirmos.extraction.schema import ExtractionSchema

from ..models import ClassSpec, PredicateSpec
from .base import ProposalOutcome, descriptor

INSTALL_HINT = "cd apps/kg-studio && uv sync --extra gliner"
_FIELDS = [
    {
        "key": "model_id",
        "label": "Checkpoint",
        "type": "text",
        "default": DEFAULT_MODEL_ID,
        "help": "Hugging Face checkpoint id; the first run downloads it.",
    },
    {
        "key": "threshold",
        "label": "Confidence threshold",
        "type": "slider",
        "default": 0.3,
        "min": 0.0,
        "max": 1.0,
        "step": 0.05,
        "help": "Lower values surface more candidates.",
    },
    {
        "key": "device",
        "label": "Device",
        "type": "select",
        "default": "cpu",
        "options": [{"value": item, "label": item.upper()} for item in DEVICES],
    },
    {
        "key": "word_splitter",
        "label": "Word splitter",
        "type": "select",
        "default": "whitespace",
        "options": [{"value": item, "label": item} for item in WORD_SPLITTERS],
        "advanced": True,
    },
    {
        "key": "quantize",
        "label": "fp16 quantization",
        "type": "boolean",
        "default": False,
        "help": "CUDA only.",
        "advanced": True,
    },
    {
        "key": "compile_model",
        "label": "Compile checkpoint",
        "type": "boolean",
        "default": False,
        "advanced": True,
    },
    {
        "key": "long_above_chars",
        "label": "Long-subject threshold",
        "type": "number",
        "default": 6000,
        "min": 1000,
        "max": 100_000,
        "step": 500,
        "integer": True,
        "advanced": True,
    },
    {
        "key": "long_chunk_words",
        "label": "Long-subject window",
        "type": "number",
        "default": 384,
        "min": 64,
        "max": 2048,
        "step": 32,
        "integer": True,
        "advanced": True,
    },
    {
        "key": "long_chunk_overlap",
        "label": "Long-subject overlap",
        "type": "number",
        "default": 64,
        "min": 0,
        "max": 512,
        "step": 16,
        "integer": True,
        "advanced": True,
    },
]


def available() -> bool:
    return importlib.util.find_spec("gliner2") is not None


def descriptor_for() -> dict[str, Any]:
    installed = available()
    return descriptor(
        strategy_id="gliner",
        name="GLiNER2.5 (local)",
        kind="ner",
        status="ready" if installed else "unavailable",
        summary="Grounded local entities and relations from an open checkpoint.",
        details=[
            "Runs the library's GlinerExtractor through the neutral validation boundary.",
            "Candidate confidence and drop counts are reported per chunk.",
            "Class and predicate descriptions condition the gliner2 schema as soft hints; "
            "they shift score distributions, so retune the threshold when enabling them.",
            "The checkpoint downloads on first use and stays on this machine.",
        ],
        fields=_FIELDS,
        capabilities={"relations": True, "confidence": True, "offline": True, "gpu": True},
        install_hint=None if installed else INSTALL_HINT,
        tag="local model",
    )


class StudioGlinerExtractor:
    name = "gliner"

    def __init__(
        self,
        schema: ExtractionSchema,
        classes: list[ClassSpec],
        predicates: list[PredicateSpec],
        config: dict[str, Any],
    ) -> None:
        self._classes = classes
        self._predicates = predicates
        self._config = config
        self.outcome = ProposalOutcome()
        if not available():
            raise RuntimeError(
                "GLiNER2 is not installed. Install the optional extra: " + INSTALL_HINT
            )
        self._extractor = GlinerExtractor(
            schema,
            model_id=str(config["model_id"]),
            device=str(config["device"]),
            threshold=float(config["threshold"]),
            word_splitter=str(config["word_splitter"]),
            quantize=bool(config["quantize"]),
            compile_model=bool(config["compile_model"]),
            long_above_chars=int(config["long_above_chars"]),
            long_chunk_words=int(config["long_chunk_words"]),
            long_chunk_overlap=int(config["long_chunk_overlap"]),
            class_labels={item.id: item.name or item.id for item in classes},
            predicate_labels={item.id: item.name or item.id for item in predicates},
            label_descriptions={
                item.id: item.description.strip() for item in classes if item.description.strip()
            },
            predicate_descriptions={
                item.id: item.description.strip() for item in predicates if item.description.strip()
            },
        )

    @property
    def task_spec(self):
        return self._extractor.task_spec

    @property
    def model_spec(self):
        return self._extractor.model_spec

    @property
    def prompt_spec(self):
        return self._extractor.prompt_spec

    @property
    def tools_spec(self):
        return self._extractor.tools_spec

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        candidates = self._extractor.propose(operation, run_id=run_id)
        report = dataclasses.asdict(self._extractor.report)
        confidences = report.pop("confidences", None) or {}
        self.outcome = ProposalOutcome(
            diagnostics={"backend": "gliner2", "device": self._config["device"], **report},
            warnings=[report["reason"]] if report.get("reason") else [],
            confidence={
                f"{'relation' if key.startswith('r') else 'entity'}:{key}": float(value)
                for key, value in confidences.items()
            },
        )
        return candidates


def fields_for() -> list[dict[str, Any]]:
    return _FIELDS
