"""GLiNER-relex adapter over the library extractor, with availability detection.

Knowledgator GLiNER-relex checkpoints score relations jointly with entities,
so the schema's predicates shape the model itself, not just a post-hoc
heading pass. They run on the *original* ``gliner`` (v1) package, hence the
separate availability check and install hint.
"""

from __future__ import annotations

import dataclasses
import importlib.util
from typing import Any

from synirmos.core.extraction import ExtractionCandidates, ExtractionOperation
from synirmos.extraction.gliner import DEVICES
from synirmos.extraction.gliner_relex import DEFAULT_RELEX_MODEL_ID, GlinerRelexExtractor
from synirmos.extraction.schema import ExtractionSchema

from ..models import ClassSpec, PredicateSpec
from .base import ProposalOutcome, descriptor

INSTALL_HINT = "cd apps/kg-studio && uv sync --extra gliner-relex"
_FIELDS = [
    {
        "key": "model_id",
        "label": "Checkpoint",
        "type": "text",
        "default": DEFAULT_RELEX_MODEL_ID,
        "help": "Knowledgator GLiNER-relex checkpoint id; the first run downloads it.",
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
        "key": "relation_threshold",
        "label": "Relation threshold",
        "type": "slider",
        "default": 0.3,
        "min": 0.0,
        "max": 1.0,
        "step": 0.05,
        "help": "Separate gate for the joint relation stage.",
        "advanced": True,
    },
    {
        "key": "adjacency_threshold",
        "label": "Adjacency threshold",
        "type": "slider",
        "default": 0.3,
        "min": 0.0,
        "max": 1.0,
        "step": 0.05,
        "help": "Gate for the entity-pair adjacency predictor.",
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
        "max": 1024,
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
    return importlib.util.find_spec("gliner") is not None


def descriptor_for() -> dict[str, Any]:
    installed = available()
    return descriptor(
        strategy_id="gliner-relex",
        name="GLiNER-Relex (local)",
        kind="ner",
        status="ready" if installed else "unavailable",
        summary="Joint entity-and-relation checkpoint; relations are first-class.",
        details=[
            "Knowledgator gliner-relex checkpoints score entity pairs natively, "
            "so schema predicates condition the model.",
            "Class descriptions condition entity labels; predicate descriptions are recorded "
            "in the task fingerprint only (v1 has no relation-description conditioning).",
            "Runs through the same neutral validation boundary as GLiNER2.5.",
            "Requires the original gliner (v1) package; word splitter is fixed by the checkpoint.",
        ],
        fields=_FIELDS,
        capabilities={"relations": True, "confidence": True, "offline": True, "gpu": True},
        install_hint=None if installed else INSTALL_HINT,
        tag="relation-first",
    )


class StudioGlinerRelexExtractor:
    name = "gliner-relex"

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
                "GLiNER (v1) is not installed. Install the optional extra: " + INSTALL_HINT
            )
        self._extractor = GlinerRelexExtractor(
            schema,
            model_id=str(config["model_id"]),
            device=str(config["device"]),
            threshold=float(config["threshold"]),
            relation_threshold=float(config["relation_threshold"]),
            adjacency_threshold=float(config["adjacency_threshold"]),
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
            diagnostics={"backend": "gliner-relex", "device": self._config["device"], **report},
            warnings=[report["reason"]] if report.get("reason") else [],
            confidence={
                f"{'relation' if key.startswith('r') else 'entity'}:{key}": float(value)
                for key, value in confidences.items()
            },
        )
        return candidates


def fields_for() -> list[dict[str, Any]]:
    return _FIELDS
