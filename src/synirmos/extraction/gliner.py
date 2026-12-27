"""GLiNER2.5 as a model-free local implementation of the ``Extractor`` port.

This is the production-track alternative to the test fake and the LLM agent:
open-weight GLiNER2.5 boundary checkpoints (``fastino/gliner2.5-*``, model
cards at https://huggingface.co/fastino) propose entities and relations
locally, with no external API and no per-turn model loop. The torch backend
is optional; importing this module never imports it. Loading a checkpoint
needs the ``gliner`` extra, and the neutral contracts are unchanged:
proposals stay unapproved, schema-closed, and byte-grounded, and
admissibility, resolution and approval remain downstream.

The caller's :class:`~synirmos.extraction.schema.ExtractionSchema` is the
vocabulary. Ontology IDs such as ``onto:works_for`` are projected to natural
GLiNER labels (``works_for``) through an explicit, collision-checked round
trip; unknown backend labels are dropped, never mapped into the graph.
Character offsets are mapped to original-byte spans through the subject's
decoded text, so evidence verification is exact for Unicode input.

Device policy is explicit: ``device="cpu"`` stays on CPU, ``"auto"`` selects
CUDA/MPS when torch reports them available. fp16 ``quantize`` is CUDA-only
(accepted for the eventual GPU deployment path), and long subjects use the
checkpoint's overlapping-chunk helpers with globally remapped spans.

The sibling :mod:`synirmos.extraction.gliner_relex` module runs Knowledgator
GLiNER-relex checkpoints (joint entity + relation extraction, relation
scoring as a first-class training objective) through the ``gliner`` v1
package; it subclasses this adapter and reuses the label projection,
grounding, abstention and budget machinery unchanged.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib import metadata
from typing import Any, Self

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.documents import SourceSpan
from ..core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    RelationCandidate,
)
from .schema import ExtractionSchema

GLINER_IMPLEMENTATION = "synirmos:extraction/gliner2"
GLINER_TASK_VERSION = "1"
GLINER_IMPLEMENTATION_VERSION = "1"

#: Default production checkpoint (multilingual, 287M parameters, mDeBERTa-v3-base).
DEFAULT_MODEL_ID = "fastino/gliner2.5-multi-v1"
#: Smallest family checkpoint (74M, DeBERTa-v3-xsmall, English): the CPU test target.
CPU_TEST_MODEL_ID = "fastino/gliner2.5-small-v1"

DEVICES = ("auto", "cpu", "cuda", "mps")
WORD_SPLITTERS = ("whitespace", "char")

#: Rough characters-per-token proxy; estimates are budgets, never hard limits.
_CHARS_PER_TOKEN = 4
#: Strips namespace prefixes/paths: "onto:person" -> "person".
_NAMESPACE_PREFIX = re.compile(r"^(?:[\w.\-]+://)?(?:[\w.\-]+[:/])+")
#: Deterministic sentence boundary splitter (punctuation + whitespace or blank/newline).
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|\n+")


def _sentence_intervals(text: str) -> tuple[tuple[int, int], ...]:
    """Split ``text`` into deterministic half-open character intervals per sentence."""
    intervals: list[tuple[int, int]] = []
    pos = 0
    for match in _SENTENCE_BREAK.finditer(text):
        end = match.start()
        if end > pos:
            intervals.append((pos, end))
        pos = match.end()
    if pos < len(text):
        intervals.append((pos, len(text)))
    return tuple(intervals) or ((0, len(text)),)


def _sentence_index(intervals: tuple[tuple[int, int], ...], span: tuple[int, int]) -> int:
    start = span[0]
    for idx, (lo, hi) in enumerate(intervals):
        if lo <= start <= hi:
            return idx
    return len(intervals) - 1


def _closest_sentence_pair(
    intervals: tuple[tuple[int, int], ...],
    head_spans: tuple[tuple[int, int], ...],
    tail_spans: tuple[tuple[int, int], ...],
) -> tuple[int, tuple[int, int], tuple[int, int]]:
    """Return ``(min_sentence_distance, head_span, tail_span)`` across all mentions."""
    best: tuple[int, int, tuple[int, int], tuple[int, int]] | None = None
    for h_span in head_spans:
        h_sent = _sentence_index(intervals, h_span)
        for t_span in tail_spans:
            dist = abs(h_sent - _sentence_index(intervals, t_span))
            char_gap = abs(h_span[0] - t_span[0])
            cand = (dist, char_gap, h_span, t_span)
            if best is None or cand < best:
                best = cand
    assert best is not None
    return best[0], best[2], best[3]


def _normalize_endpoint_text(value: str) -> str:
    cleaned = " ".join(value.strip().split()).casefold()
    for article in ("the ", "a ", "an "):
        if cleaned.startswith(article):
            return cleaned[len(article) :]
    return cleaned


def _distribution_version(distribution: str = "gliner2") -> str:
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return "not-installed"


def _default_loader(
    model_id: str,
    *,
    device: str,
    quantize: bool,
    compile_model: bool,
    word_splitter: str,
) -> Any:
    try:
        from gliner2 import AutoExtractor
    except ImportError as exc:  # pragma: no cover - only without the optional extra
        raise RuntimeError(
            "GLiNER checkpoint loading requires the optional 'gliner' extra "
            "(uv sync --extra gliner); install it or pass backend/loader explicitly"
        ) from exc
    return AutoExtractor.from_pretrained(
        model_id,
        map_location=device,
        quantize=quantize,
        compile=compile_model,
        word_splitter=word_splitter,
    )


def _resolve_device(device: str) -> str:
    if device != "auto":
        return device
    try:
        import torch
    except ImportError as exc:  # pragma: no cover - only without the optional extra
        raise RuntimeError(
            "device='auto' requires the optional 'gliner' extra to probe accelerators; "
            "pass device='cpu' or install it"
        ) from exc
    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(getattr(torch, "backends", None), "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


def derive_label(entity_id: str) -> str:
    """Project a namespaced ontology ID to a natural GLiNER label.

    Deterministic and local-name preserving (``onto:person`` -> ``person``,
    ``http://x.org/ns/person`` -> ``person``). The extractor verifies the round
    trip is collision-free and raises instead of guessing when it is not.
    """

    label = _NAMESPACE_PREFIX.sub("", entity_id).strip()
    return label or entity_id.strip()


def _build_labels(
    ids: tuple[str, ...], overrides: Mapping[str, str] | None, kind: str
) -> tuple[dict[str, str], dict[str, str]]:
    forward: dict[str, str] = {}
    reverse: dict[str, str] = {}
    for entity_id in ids:
        override = (overrides or {}).get(entity_id)
        label = derive_label(entity_id) if override is None else override.strip()
        if not label:
            raise ValueError(f"{kind} {entity_id!r} cannot project to a nonblank GLiNER label")
        if label.casefold() in reverse:
            other = reverse[label.casefold()]
            raise ValueError(
                f"GLiNER label {label!r} collides between {kind}s {other!r} and {entity_id!r}"
            )
        forward[entity_id] = label
        reverse[label.casefold()] = entity_id
    return forward, reverse


def _confidence_value(item: Any) -> float | None:
    """Numeric backend confidence for display, or None when unreported."""

    value = item.get("confidence") if isinstance(item, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


@dataclass
class GlinerProposalReport:
    """Diagnostics for the last proposal; candidates stay the only authority."""

    abstained: bool = False
    reason: str | None = None
    backend_calls: int = 0
    long_document: bool = False
    entities_seen: int = 0
    relations_seen: int = 0
    dropped_off_schema: int = 0
    dropped_ungrounded: int = 0
    dropped_low_confidence: int = 0
    dropped_dangling: int = 0
    dropped_distant_sentence: int = 0
    dropped_schema_mismatch: int = 0
    truncated: int = 0
    #: Model-reported confidence for emitted candidates, keyed by the neutral
    #: local key (``e0``, ``r1``). Present only when the backend reported a
    #: numeric score; entities carry the maximum across their mentions. This is
    #: display/diagnostic metadata — candidates stay the only authority.
    confidences: dict[str, float] = field(default_factory=dict)


class _SharedBackendHolder:
    """Mutable cell shared across weight-sharing ``.with_vocabulary()`` extractor views."""

    __slots__ = ("backend",)

    def __init__(self, backend: Any | None = None) -> None:
        self.backend = backend


class GlinerExtractor:
    """Grounded local GLiNER2.5 proposals for one neutral operation.

    Wraps a gliner2 runtime checkpoint behind the neutral
    :class:`~synirmos.core.ports.extraction.Extractor` port: the published
    :class:`~synirmos.extraction.schema.ExtractionSchema` is the closed
    vocabulary, every proposal must byte-ground against the subject text,
    and nothing here approves, resolves or writes.

    Mechanics that stay true for every subclass:

    * exactly one backend call per non-abstained ``propose``; token, call
      and candidate limits cause deterministic abstention, never partial
      guesses;
    * ontology IDs project to backend labels via :func:`derive_label` (or
      the explicit ``class_labels`` / ``predicate_labels`` overrides) with a
      collision-checked round trip; unknown backend labels are dropped;
    * label *text* is inference conditioning, not cosmetics: checkpoints
      were trained on natural words and phrases, so identifier-style
      compounds systematically under-fire (``works for`` >> ``holdsAsset``).
      A ``relations_seen=0`` report with all drop counters at zero means the
      model abstained per-label — retune label shape/gates, not the
      pipeline gates (Refs #119/#149);
    * ``label_descriptions`` / ``predicate_descriptions`` are soft inference
      conditioning only — domain/range adjudication stays in closed-world
      validation;
    * backend character offsets are re-verified against the decoded subject
      and remapped to exact original-byte evidence spans.

    Device policy is explicit: ``device="cpu"`` never touches an accelerator;
    ``quantize`` is the fp16 CUDA path. See :mod:`synirmos.extraction.gliner_relex`
    for the relation-first sibling implementation.
    """

    name = "gliner2"
    version = GLINER_IMPLEMENTATION_VERSION

    #: Identity hooks; sibling implementations (``gliner_relex``) override these
    #: and extend :meth:`_task_config` so profile identity stays honest.
    _task_implementation = GLINER_IMPLEMENTATION
    _task_version = GLINER_TASK_VERSION
    _model_prefix = "gliner2"
    _distribution_name = "gliner2"

    def __init__(
        self,
        schema: ExtractionSchema,
        *,
        model_id: str = DEFAULT_MODEL_ID,
        device: str = "auto",
        threshold: float = 0.3,
        relation_threshold: float | None = None,
        max_sentence_distance: int | None = None,
        enforce_schema_endpoints: bool = False,
        word_splitter: str = "whitespace",
        quantize: bool = False,
        compile_model: bool = False,
        long_above_chars: int = 6000,
        long_chunk_words: int = 384,
        long_chunk_overlap: int = 64,
        max_relation_evidence_chars: int = 400,
        class_labels: Mapping[str, str] | None = None,
        predicate_labels: Mapping[str, str] | None = None,
        label_descriptions: Mapping[str, str] | None = None,
        predicate_descriptions: Mapping[str, str] | None = None,
        backend: Any | None = None,
        loader: Callable[..., Any] | None = None,
        authoritative_schema_fingerprint: str | None = None,
        vocabulary_fingerprint: str | None = None,
        _backend_holder: _SharedBackendHolder | None = None,
    ) -> None:
        if not isinstance(schema, ExtractionSchema):
            raise TypeError("GlinerExtractor requires an ExtractionSchema")
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("GlinerExtractor requires a nonblank model_id")
        if device not in DEVICES:
            raise ValueError(f"device must be one of {DEVICES}")
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("threshold must be within [0, 1]")
        if relation_threshold is not None and not 0.0 <= relation_threshold <= 1.0:
            raise ValueError("relation_threshold must be within [0, 1]")
        if max_sentence_distance is not None and (
            isinstance(max_sentence_distance, bool) or max_sentence_distance < 0
        ):
            raise ValueError("max_sentence_distance must be a non-negative integer")
        if word_splitter not in WORD_SPLITTERS:
            raise ValueError(f"word_splitter must be one of {WORD_SPLITTERS}")
        if quantize and device not in ("cuda", "auto"):
            raise ValueError("fp16 quantization is only supported on CUDA devices")
        if long_above_chars < 1 or long_chunk_words < 1:
            raise ValueError("long-document chunking parameters are inconsistent")
        if not 0 <= long_chunk_overlap < long_chunk_words:
            raise ValueError("chunk overlap must fit inside the chunk window")
        if max_relation_evidence_chars < 1:
            raise ValueError("max_relation_evidence_chars must be positive")
        self._schema = schema
        self.model_id = model_id.strip()
        self.device = device
        self.threshold = threshold
        self.relation_threshold = relation_threshold
        self.max_sentence_distance = max_sentence_distance
        self.enforce_schema_endpoints = bool(enforce_schema_endpoints)
        self.word_splitter = word_splitter
        self.quantize = quantize
        self.compile_model = compile_model
        self._long_above_chars = long_above_chars
        self._long_chunk_words = long_chunk_words
        self._long_chunk_overlap = long_chunk_overlap
        self._max_relation_evidence_chars = max_relation_evidence_chars
        self._class_to_label, self._label_to_class = _build_labels(
            schema.allowed_classes, class_labels, "class"
        )
        self._pred_to_label, self._label_to_pred = _build_labels(
            schema.allowed_predicates, predicate_labels, "predicate"
        )
        descriptions = dict(label_descriptions or {})
        unknown = sorted(set(descriptions) - set(self._class_to_label))
        if unknown:
            raise ValueError(f"label_descriptions for classes outside the schema: {unknown}")
        self._descriptions = descriptions
        predicate_descriptions = dict(predicate_descriptions or {})
        unknown = sorted(set(predicate_descriptions) - set(self._pred_to_label))
        if unknown:
            raise ValueError(f"predicate_descriptions for predicates outside the schema: {unknown}")
        self._predicate_descriptions = predicate_descriptions
        self._authoritative_schema_fingerprint = authoritative_schema_fingerprint
        self._vocabulary_fingerprint = vocabulary_fingerprint
        if _backend_holder is not None:
            self._backend_holder = _backend_holder
        else:
            self._backend_holder = _SharedBackendHolder(backend)
        self._loader = loader or _default_loader
        self._report = GlinerProposalReport()
        if backend is not None and _backend_holder is None:
            self._check_backend(backend)

    @property
    def _backend(self) -> Any | None:
        return self._backend_holder.backend

    @_backend.setter
    def _backend(self, value: Any | None) -> None:
        self._backend_holder.backend = value

    # -- profile identity ------------------------------------------------------

    @property
    def schema(self) -> ExtractionSchema:
        return self._schema

    @property
    def authoritative_schema_fingerprint(self) -> str:
        return self._authoritative_schema_fingerprint or self._schema.fingerprint

    @property
    def vocabulary_fingerprint(self) -> str | None:
        return self._vocabulary_fingerprint

    @property
    def report(self) -> GlinerProposalReport:
        return self._report

    def _clone_base_kwargs(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "device": self.device,
            "threshold": self.threshold,
            "relation_threshold": self.relation_threshold,
            "max_sentence_distance": self.max_sentence_distance,
            "enforce_schema_endpoints": self.enforce_schema_endpoints,
            "word_splitter": self.word_splitter,
            "quantize": self.quantize,
            "compile_model": self.compile_model,
            "long_above_chars": self._long_above_chars,
            "long_chunk_words": self._long_chunk_words,
            "long_chunk_overlap": self._long_chunk_overlap,
            "max_relation_evidence_chars": self._max_relation_evidence_chars,
            "loader": self._loader,
            "_backend_holder": self._backend_holder,
        }

    def with_vocabulary(
        self,
        slice_or_schema: Any,
        *,
        projected: bool = True,
        descriptions: bool = True,
        class_labels: Mapping[str, str] | None = None,
        predicate_labels: Mapping[str, str] | None = None,
        label_descriptions: Mapping[str, str] | None = None,
        predicate_descriptions: Mapping[str, str] | None = None,
        authoritative_schema_fingerprint: str | None = None,
        vocabulary_fingerprint: str | None = None,
    ) -> Self:
        """Return a lightweight scoped view sharing loaded model weights (zero reload)."""
        from ..processing.ontology.vocabulary import OntologySlice

        if isinstance(slice_or_schema, OntologySlice):
            sub_schema = slice_or_schema.sub_schema
            opts = slice_or_schema.extractor_options(projected=projected, descriptions=descriptions)
            if class_labels is not None:
                opts["class_labels"] = class_labels
            if predicate_labels is not None:
                opts["predicate_labels"] = predicate_labels
            if label_descriptions is not None:
                opts["label_descriptions"] = label_descriptions
            if predicate_descriptions is not None:
                opts["predicate_descriptions"] = predicate_descriptions
            auth_fp = authoritative_schema_fingerprint or slice_or_schema.parent_schema_fingerprint
            vocab_fp = vocabulary_fingerprint or slice_or_schema.slice_fingerprint
        elif isinstance(slice_or_schema, ExtractionSchema):
            sub_schema = slice_or_schema
            opts = {
                "class_labels": class_labels,
                "predicate_labels": predicate_labels,
                "label_descriptions": label_descriptions,
                "predicate_descriptions": predicate_descriptions,
            }
            auth_fp = authoritative_schema_fingerprint or self.authoritative_schema_fingerprint
            vocab_fp = vocabulary_fingerprint or sub_schema.fingerprint
        else:
            raise TypeError("with_vocabulary expects an OntologySlice or ExtractionSchema")

        kwargs = self._clone_base_kwargs()
        kwargs.update(opts)
        kwargs["authoritative_schema_fingerprint"] = auth_fp
        kwargs["vocabulary_fingerprint"] = vocab_fp
        return type(self)(sub_schema, **kwargs)

    @property
    def task_spec(self) -> ArtifactSpec:
        """Decoding identity: vocabulary projection, threshold and chunking."""

        return ArtifactSpec(
            implementation=self._task_implementation,
            implementation_version=self._task_version,
            config_fingerprint=json_fingerprint(self._task_config()),
        )

    def _task_config(self) -> dict[str, Any]:
        """Task fingerprint payload; subclasses extend it via ``super()``."""

        config: dict[str, Any] = {
            "threshold": self.threshold,
            "class_labels": [[k, v] for k, v in sorted(self._class_to_label.items())],
            "predicate_labels": [[k, v] for k, v in sorted(self._pred_to_label.items())],
            "label_descriptions": [[k, v] for k, v in sorted(self._descriptions.items())],
            "predicate_descriptions": [
                [k, v] for k, v in sorted(self._predicate_descriptions.items())
            ],
            "long_above_chars": self._long_above_chars,
            "long_chunk_words": self._long_chunk_words,
            "long_chunk_overlap": self._long_chunk_overlap,
            "max_relation_evidence_chars": self._max_relation_evidence_chars,
        }
        if self.relation_threshold is not None:
            config["relation_threshold"] = self.relation_threshold
        if self.max_sentence_distance is not None:
            config["max_sentence_distance"] = self.max_sentence_distance
        if self.enforce_schema_endpoints:
            config["enforce_schema_endpoints"] = True
        if self._vocabulary_fingerprint is not None:
            config["vocabulary_fingerprint"] = self._vocabulary_fingerprint
        return config

    @property
    def model_spec(self) -> ArtifactSpec:
        """Checkpoint and runtime placement identity."""

        return ArtifactSpec(
            implementation=f"{self._model_prefix}:{self.model_id}",
            implementation_version=_distribution_version(self._distribution_name),
            config_fingerprint=json_fingerprint(self._model_config()),
        )

    def _model_config(self) -> dict[str, Any]:
        """Model fingerprint payload; subclasses extend it via ``super()``."""

        return {
            "device": self.device,
            "quantize": self.quantize,
            "compile": self.compile_model,
            "word_splitter": self.word_splitter,
        }

    @property
    def prompt_spec(self) -> ArtifactSpec:
        """GLiNER has no prompt; declaring it null keeps profile identity honest."""

        return self._null_spec("no-prompt")

    @property
    def tools_spec(self) -> ArtifactSpec:
        """GLiNER has no tool loop; declaring it null keeps profile identity honest."""

        return self._null_spec("no-tools")

    def _null_spec(self, name: str) -> ArtifactSpec:
        return ArtifactSpec(
            implementation=f"{self._task_implementation}/{name}",
            implementation_version="0",
            config_fingerprint=json_fingerprint({}),
        )

    # -- neutral entry point ---------------------------------------------------

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        """Propose grounded candidates via one backend call; empty means abstained.

        Budget breaches (empty text, empty vocabulary, zero call or entity
        allowance, over-long input) abstain cleanly and are recorded on
        ``report``; they never produce partial guesses. A schema fingerprint
        mismatch against the operation profile is rejected loudly instead of
        silently re-schematizing.
        """

        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("propose requires a nonblank run_id")
        if operation.profile.schema_fingerprint != self.authoritative_schema_fingerprint:
            raise ValueError("Extraction schema fingerprint mismatch; rebuild the operation")
        if (
            self._vocabulary_fingerprint is not None
            and operation.profile.vocabulary_fingerprint not in (None, self._vocabulary_fingerprint)
        ):
            raise ValueError("Extraction vocabulary fingerprint mismatch; rebuild the operation")
        report = GlinerProposalReport()
        self._report = report
        subject = operation.subject
        limits = operation.profile.limits
        text = subject.text
        if not text.strip():
            report.abstained, report.reason = True, "empty subject text"
            return ExtractionCandidates(operation=operation, run_id=run_id)
        if not self._class_to_label and not self._pred_to_label:
            report.abstained, report.reason = True, "schema vocabulary is empty"
            return ExtractionCandidates(operation=operation, run_id=run_id)
        if limits.max_model_calls < 1:
            report.abstained, report.reason = True, "no model calls allowed"
            return ExtractionCandidates(operation=operation, run_id=run_id)
        if limits.max_entities == 0:
            report.abstained, report.reason = True, "candidate limits are zero"
            return ExtractionCandidates(operation=operation, run_id=run_id)
        encoding = subject.revision.encoding
        estimated_tokens = (len(text.encode(encoding)) + _CHARS_PER_TOKEN - 1) // _CHARS_PER_TOKEN
        if estimated_tokens > limits.max_input_tokens:
            report.abstained, report.reason = True, "subject exceeds input-token budget"
            return ExtractionCandidates(operation=operation, run_id=run_id)
        backend = self._ensure_backend()
        result = self._run_backend(backend, text, report)
        entities, relations = self._translate(result, operation, report)
        return ExtractionCandidates(
            operation=operation, run_id=run_id, entities=entities, relations=relations
        )

    # -- backend plumbing ------------------------------------------------------

    def _check_backend(self, backend: Any) -> None:
        if not hasattr(backend, "extract") or not hasattr(backend, "create_schema"):
            raise TypeError("GLiNER backend must expose create_schema() and extract()")

    def _ensure_backend(self) -> Any:
        if self._backend is None:
            device = _resolve_device(self.device)
            self._backend = self._loader(
                self.model_id,
                device=device,
                quantize=self.quantize,
                compile_model=self.compile_model,
                word_splitter=self.word_splitter,
            )
            self._check_backend(self._backend)
        return self._backend

    def _gliner_schema(self, backend: Any) -> Any:
        gliner_schema = backend.create_schema()
        if self._class_to_label:
            labels = sorted(set(self._class_to_label.values()))
            described = {
                label: self._descriptions.get(self._label_to_class[label.casefold()], label)
                for label in labels
            }
            gliner_schema = gliner_schema.entities(described)
        if self._pred_to_label:
            labels = sorted(set(self._pred_to_label.values()))
            described = {
                label: self._predicate_descriptions.get(self._label_to_pred[label.casefold()], "")
                for label in labels
            }
            gliner_schema = gliner_schema.relations(described)
        return gliner_schema

    def _backend_threshold(self) -> float:
        """Threshold passed to the backend; lowered when ``relation_threshold < threshold``."""
        if self.relation_threshold is None:
            return self.threshold
        return min(self.threshold, self.relation_threshold)

    def _run_backend(
        self, backend: Any, text: str, report: GlinerProposalReport
    ) -> Mapping[str, Any]:
        gliner_schema = self._gliner_schema(backend)
        call = {
            "threshold": self._backend_threshold(),
            "include_spans": True,
            "include_confidence": True,
        }
        if len(text) > self._long_above_chars:
            extract_long = getattr(backend, "extract_long", None)
            if extract_long is None:
                raise RuntimeError(
                    "subject exceeds the single-window limit and this backend "
                    "does not provide extract_long"
                )
            report.long_document = True
            report.backend_calls += 1
            return extract_long(
                text,
                gliner_schema,
                chunk_size=self._long_chunk_words,
                chunk_overlap=self._long_chunk_overlap,
                **call,
            )
        report.backend_calls += 1
        return backend.extract(text, gliner_schema, **call)

    # -- proposal translation (pure, backend-independent) ----------------------

    def _translate(
        self,
        result: Mapping[str, Any],
        operation: ExtractionOperation,
        report: GlinerProposalReport,
    ) -> tuple[tuple[EntityCandidate, ...], tuple[RelationCandidate, ...]]:
        subject = operation.subject
        limits = operation.profile.limits
        raw = result if isinstance(result, dict) else {}
        raw_entities = raw.get("entities") or {}
        raw_relations = raw.get("relation_extraction") or {}

        mentions: list[tuple[str, str, int, int]] = []
        mention_confidence: dict[tuple[str, str], float] = {}
        for label, items in raw_entities.items():
            class_id = self._label_to_class.get(str(label).casefold())
            if class_id is None:
                report.dropped_off_schema += len(items or ())
                continue
            for item in items or ():
                report.entities_seen += 1
                grounded = self._grounded_span(item, subject.text, report)
                if grounded is not None:
                    mentions.append((class_id, str(item["text"]), grounded[0], grounded[1]))
                    confidence = _confidence_value(item)
                    if confidence is not None:
                        key = (class_id, str(item["text"]))
                        mention_confidence[key] = max(
                            mention_confidence.get(key, confidence), confidence
                        )

        mentions.sort(key=lambda row: (row[0], row[2], row[3], row[1]))
        groups: dict[tuple[str, str], list[tuple[int, int]]] = {}
        order: list[tuple[str, str]] = []
        for class_id, mention_text, start, end in mentions:
            key = (class_id, mention_text)
            if key not in groups and len(groups) >= limits.max_entities:
                report.truncated += 1
                continue
            if key not in groups:
                groups[key] = []
                order.append(key)
            if (start, end) not in groups[key]:
                groups[key].append((start, end))

        entities: list[EntityCandidate] = []
        local_key: dict[tuple[str, str], str] = {}
        evidence_budget = limits.max_evidence_spans
        for index, group_key in enumerate(order[: limits.max_entities]):
            spans = sorted(groups[group_key])
            usable = spans[: max(0, evidence_budget)]
            if not usable:
                report.truncated += 1
                continue
            evidence_budget -= len(usable)
            local_key[group_key] = f"e{index}"
            confidence = mention_confidence.get(group_key)
            if confidence is not None:
                report.confidences[f"e{index}"] = confidence
            entities.append(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key=f"e{index}",
                    name=group_key[1],
                    class_id=group_key[0],
                    evidence=tuple(self._evidence(subject, start, end) for start, end in usable),
                )
            )

        key_to_class = {key: group_key[0] for group_key, key in local_key.items()}
        key_to_spans = {
            key: tuple(sorted(groups[group_key])) for group_key, key in local_key.items()
        }
        sentences = (
            _sentence_intervals(subject.text) if self.max_sentence_distance is not None else ()
        )
        relations: list[RelationCandidate] = []
        relation_confidence: dict[str, float] = {}
        relation_index = 0
        for predicate_label, items in raw_relations.items():
            predicate_id = self._label_to_pred.get(str(predicate_label).casefold())
            if predicate_id is None:
                report.dropped_off_schema += len(items or ())
                continue
            for item in items or ():
                report.relations_seen += 1
                relation_key = f"r{relation_index}"
                relation = self._relation(
                    item,
                    predicate_id,
                    relation_key,
                    operation,
                    subject,
                    groups,
                    local_key,
                    key_to_class,
                    key_to_spans,
                    sentences,
                    report,
                )
                relation_index += 1
                if relation is not None:
                    confidence = _confidence_value(item)
                    if confidence is not None:
                        relation_confidence[relation_key] = confidence
                    relations.append(relation)

        relations.sort(
            key=lambda row: (
                row.predicate_id,
                row.subject_key,
                row.object_key,
                row.evidence[0].span.start,
            )
        )
        if len(relations) > limits.max_relations:
            report.truncated += len(relations) - limits.max_relations
        kept: list[RelationCandidate] = []
        for relation in relations[: limits.max_relations]:
            if evidence_budget < 1:
                report.truncated += 1
                continue
            evidence_budget -= 1
            new_key = f"r{len(kept)}"
            confidence = relation_confidence.get(relation.local_key)
            if confidence is not None:
                report.confidences[new_key] = confidence
            kept.append(relation.model_copy(update={"local_key": new_key}))
        return tuple(entities), tuple(kept)

    def _grounded_span(
        self,
        item: Any,
        text: str,
        report: GlinerProposalReport,
        *,
        check_threshold: bool = True,
    ) -> tuple[int, int] | None:
        if not isinstance(item, dict) or "start" not in item or "end" not in item:
            report.dropped_ungrounded += 1
            return None
        if check_threshold and not self._above_threshold(item.get("confidence")):
            report.dropped_low_confidence += 1
            return None
        start, end = item["start"], item["end"]
        claimed = item.get("text")
        if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end > len(text):
            report.dropped_ungrounded += 1
            return None
        slice_text = text[start:end]
        if not slice_text or (isinstance(claimed, str) and claimed != slice_text):
            report.dropped_ungrounded += 1
            return None
        return start, end

    def _above_threshold(self, confidence: Any, *, gate: float | None = None) -> bool:
        limit = self.threshold if gate is None else gate
        return not (isinstance(confidence, (int, float)) and confidence < limit)

    def _relation_gate(self) -> float:
        return self.threshold if self.relation_threshold is None else self.relation_threshold

    def _relation(
        self,
        item: Any,
        predicate_id: str,
        local_key_name: str,
        operation: ExtractionOperation,
        subject: Any,
        groups: dict[tuple[str, str], list[tuple[int, int]]],
        local_key: dict[tuple[str, str], str],
        key_to_class: Mapping[str, str],
        key_to_spans: Mapping[str, tuple[tuple[int, int], ...]],
        sentences: tuple[tuple[int, int], ...],
        report: GlinerProposalReport,
    ) -> RelationCandidate | None:
        if not isinstance(item, dict):
            report.dropped_ungrounded += 1
            return None
        if not self._above_threshold(item.get("confidence"), gate=self._relation_gate()):
            report.dropped_low_confidence += 1
            return None
        head, tail = item.get("head"), item.get("tail")
        head_span = self._grounded_span(head, subject.text, report, check_threshold=False)
        tail_span = self._grounded_span(tail, subject.text, report, check_threshold=False)
        if head_span is None or tail_span is None:
            return None
        head_key = self._endpoint(head, groups, local_key)
        tail_key = self._endpoint(tail, groups, local_key)
        if head_key is None or tail_key is None or head_key == tail_key:
            report.dropped_dangling += 1
            return None
        lo = min(head_span[0], tail_span[0])
        hi = max(head_span[1], tail_span[1])
        if self.max_sentence_distance is not None and sentences:
            h_sent = _sentence_index(sentences, head_span)
            t_sent = _sentence_index(sentences, tail_span)
            if abs(h_sent - t_sent) > self.max_sentence_distance:
                best_dist, best_h, best_t = _closest_sentence_pair(
                    sentences, key_to_spans[head_key], key_to_spans[tail_key]
                )
                if best_dist > self.max_sentence_distance:
                    report.dropped_distant_sentence += 1
                    return None
                lo = min(best_h[0], best_t[0])
                hi = max(best_h[1], best_t[1])
        if hi - lo > self._max_relation_evidence_chars:
            report.dropped_ungrounded += 1
            return None
        if self.enforce_schema_endpoints:
            try:
                self._schema.check_predicate(
                    predicate_id, key_to_class[head_key], key_to_class[tail_key]
                )
            except ValueError:
                report.dropped_schema_mismatch += 1
                return None
        return RelationCandidate(
            operation_id=operation.operation_id,
            local_key=local_key_name,
            subject_key=head_key,
            predicate_id=predicate_id,
            object_key=tail_key,
            evidence=(self._evidence(subject, lo, hi),),
        )

    def _endpoint(
        self,
        endpoint: Mapping[str, Any],
        groups: dict[tuple[str, str], list[tuple[int, int]]],
        local_key: dict[tuple[str, str], str],
    ) -> str | None:
        ep_span = (endpoint["start"], endpoint["end"])
        for group_key, spans in groups.items():
            key = local_key.get(group_key)
            if key and ep_span in spans:
                return key
        ep_text = endpoint.get("text")
        exact_matches = [key for (_, text_value), key in local_key.items() if text_value == ep_text]
        if len(exact_matches) == 1:
            return exact_matches[0]
        # Deterministic containment overlap (e.g. "the Aurora method" covering "Aurora method").
        overlap_keys = {
            key
            for group_key, spans in groups.items()
            if (key := local_key.get(group_key))
            for s_lo, s_hi in spans
            if (ep_span[0] <= s_lo and s_hi <= ep_span[1])
            or (s_lo <= ep_span[0] and ep_span[1] <= s_hi)
        }
        if len(overlap_keys) == 1:
            return next(iter(overlap_keys))
        if isinstance(ep_text, str) and ep_text.strip():
            norm_ep = _normalize_endpoint_text(ep_text)
            norm_matches = [
                key
                for (_, text_value), key in local_key.items()
                if _normalize_endpoint_text(text_value) == norm_ep
            ]
            if len(norm_matches) == 1:
                return norm_matches[0]
        return None

    def _evidence(self, subject: Any, start_char: int, end_char: int) -> EvidenceSpan:
        encoding = subject.revision.encoding
        prefix = len(subject.text[:start_char].encode(encoding))
        length = len(subject.text[start_char:end_char].encode(encoding))
        span = SourceSpan(
            revision_id=subject.span.revision_id,
            content=subject.span.content,
            start=subject.span.start + prefix,
            end=subject.span.start + prefix + length,
        )
        return EvidenceSpan(
            span=span,
            quote=subject.text[start_char:end_char],
            encoding=encoding,
        )
