"""Knowledgator GLiNER-relex checkpoints as a relation-first ``Extractor`` port.

This is the joint entity-and-relation sibling of
:mod:`synirmos.extraction.gliner`. Where GLiNER2.5 bolts relation headings
onto a span typer, GLiNER-Relex (Stepanov et al., "GLiNER-Relex: A Unified
Framework for Joint Named Entity Recognition and Relation Extraction",
https://arxiv.org/abs/2605.10108) trains relation scoring as a first-class
objective: one shared transformer encoder jointly represents text, entity
type labels and relation type labels, builds entity-pair representations
from the recognized spans and scores them against relation embeddings in a
single forward pass. It is evaluated on CoNLL04, DocRED, FewRel and CrossRE,
i.e. exactly the relation shapes (``protects``, ``sibling_of``, ``deceives``
...) that entity-only checkpoints under-fire.

The checkpoints are Knowledgator's Apache-2.0 ``knowledgator/gliner-relex-*``
family (collection: https://huggingface.co/collections/knowledgator/gliner-relex;
docs: https://docs.knowledgator.com/docs/frameworks/gliner/pretrained-models):

* ``knowledgator/gliner-relex-base-v1.0`` — the default pin. Verified locally:
  loads as ``UniEncoderTokenRelexGLiNER`` (token-level entity spans, so no
  12-token span cap), DeBERTa-v3-base encoder, 225,086,211 parameters,
  ``max_len=1024`` words per window, whitespace splitter fixed by the
  checkpoint config.
* ``knowledgator/gliner-relex-large-v1.0`` and
  ``knowledgator/gliner-relex-multi-v1.0`` are the larger and multilingual
  siblings; same task shape, slower on CPU.

These checkpoints run on the *original* ``gliner`` package (v1 API), not
``gliner2``. The import stays lazy: loading requires the bounded
``gliner-relex`` extra (``uv sync --extra gliner-relex``) and importing this
module never imports torch. ``device="cpu"`` is honored through
``map_location`` exactly like the gliner2 adapter.

The neutral contracts are identical to the parent adapter: the published
:class:`~synirmos.extraction.schema.ExtractionSchema` is the closed
vocabulary, proposals must byte-ground, limits cause abstention, and
admissibility/resolution/approval stay downstream. ``GlinerRelexExtractor``
subclasses :class:`~synirmos.extraction.gliner.GlinerExtractor` and only
replaces model loading, the two identity specs and the payload translation:
:class:`_RelexBackend` presents the v1 flat ``inference()`` output in the
gliner2 ``entities``/``relation_extraction`` shape the shared translator
consumes. Like every span model here, it can only emit surfaces present in
the text; discourse-level nodes still need resolution/synthesis elsewhere.

**Label sensitivity and calibration (measured on Drammar + Baskerville,
2026-12, Refs #119/#149).** Relation scores are a function of the *label
text*, not only of the relation's presence in the text:

* the checkpoint was trained on natural-phrase relation names (CoNLL04 /
  DocRED / FewRel style, e.g. ``works for``). CamelCase compounds fed as
  relation labels (``holdsAsset``, ``controlsInstrument``) are
  out-of-distribution: observed scores sit around 0.2-0.7 and, at gates
  like relation 0.65, the call returns **zero raw relations**. The report
  then shows ``relations_seen=0`` with *every* drop counter at 0 — that
  signature means the model abstained per-label, so sentence-distance,
  domain/range and evidence tuning cannot help; only label shape or the
  relation/adjacency gates can.
* relations require two entity mentions that survive the entity
  ``threshold``, because endpoints are matched to already-grouped spans.
  Abstract class labels (``Belief``, ``Plan``) under-fire on narrative
  prose, so a high entity threshold silently starves relations too; lower
  the entity threshold before blaming relation gates.
* lowering relation/adjacency gates *without* fixing label shape trades
  silence for noise (junk endpoint pairs at 0.2). Change labels first
  (``synirmos.processing.ontology.gliner.natural_phrase_label`` is applied
  by ``relex_for_release`` by default), then re-tune gates together.
* entity label *descriptions* condition v1 (``labels`` maps label ->
  description); relation labels are bare — ``predicate_descriptions`` are
  only soft guidance recorded in the task fingerprint here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from importlib import metadata
from typing import Any

from .gliner import (
    GlinerExtractor,
    GlinerProposalReport,
    _resolve_device,
)
from .schema import ExtractionSchema

RELEX_IMPLEMENTATION = "synirmos:extraction/gliner-relex"
RELEX_TASK_VERSION = "1"
RELEX_IMPLEMENTATION_VERSION = "1"

#: Verified default pin: joint NER+RE, token-level spans, ~225M parameters,
#: CPU-realistic. Model card: https://huggingface.co/knowledgator/gliner-relex-base-v1.0
DEFAULT_RELEX_MODEL_ID = "knowledgator/gliner-relex-base-v1.0"

#: Word window fixed by the checkpoint config (``max_len``); the v1 processor
#: truncates beyond it with a warning, so longer subjects must be windowed.
RELEX_WINDOW_WORDS = 1024


def _relex_distribution_version() -> str:
    try:
        return metadata.version("gliner")
    except metadata.PackageNotFoundError:
        return "not-installed"


def _default_relex_loader(
    model_id: str,
    *,
    device: str,
    quantize: bool,
    compile_model: bool,
    word_splitter: str,
) -> Any:
    """Lazily load a gliner v1 checkpoint; returns the raw model, not the seam.

    ``word_splitter`` is accepted for the parent loader contract but ignored:
    the relex checkpoint fixes ``words_splitter_type`` in its config. The
    parent's boolean ``quantize`` (fp16 on CUDA for gliner2) maps to v1's
    dynamic int8 quantization.
    """

    try:
        from gliner import GLiNER
    except ImportError as exc:  # pragma: no cover - only without the optional extra
        raise RuntimeError(
            "GLiNER-relex checkpoint loading requires the optional 'gliner-relex' "
            "extra (uv sync --extra gliner-relex); install it or pass "
            "backend/loader explicitly"
        ) from exc
    return GLiNER.from_pretrained(
        model_id,
        map_location=device,
        quantize="int8" if quantize else None,
        compile_torch_model=compile_model,
    )


class _RelexSchema:
    """gliner2-shaped schema recorder over the v1 label lists.

    ``entities()`` captures ``label -> description`` (v1 conditions on entity
    label descriptions); ``relations()`` captures bare relation labels because
    v1 has no relation-description conditioning — description values are
    intentionally dropped and never round-trip into output.
    """

    def __init__(self) -> None:
        self.entity_labels: dict[str, str] = {}
        self.relation_labels: list[str] = []

    def entities(self, labels: Mapping[str, str]) -> _RelexSchema:
        for label, description in labels.items():
            self.entity_labels[str(label)] = str(description or label)
        return self

    def relations(self, labels: Mapping[str, str]) -> _RelexSchema:
        for label in labels:
            if str(label) not in self.relation_labels:
                self.relation_labels.append(str(label))
        return self


class _RelexBackend:
    """Presents a gliner v1 relex model through the gliner2 backend seam.

    The v1 ``inference()`` call returns one flat entity list (``label`` /
    ``score`` keys) and one flat relation list (``relation`` / ``score`` with
    nested ``head``/``tail`` endpoints) per text; this wrapper groups them by
    label into the ``entities`` / ``relation_extraction`` payload shape the
    shared parent translator consumes, renaming ``score`` to ``confidence``.

    ``relation_threshold`` and ``adjacency_threshold`` are per-stage v1
    decoding gates (entity-pair adjacency and relation classification);
    ``None`` follows v1's default of reusing the entity ``threshold``. The
    parent re-applies its own ``threshold`` afterwards, so a lower stage gate
    only surfaces extra raw candidates for reporting, never weaker output.
    """

    def __init__(
        self,
        model: Any,
        *,
        relation_threshold: float | None = None,
        adjacency_threshold: float | None = None,
        flat_ner: bool = True,
    ) -> None:
        if not hasattr(model, "inference"):
            raise TypeError("GLiNER v1 backend must expose inference()")
        self._model = model
        self._relation_threshold = relation_threshold
        self._adjacency_threshold = adjacency_threshold
        self._flat_ner = flat_ner

    def create_schema(self) -> _RelexSchema:
        return _RelexSchema()

    def extract(
        self,
        text: str,
        schema: _RelexSchema,
        *,
        threshold: float,
        include_spans: bool = True,
        include_confidence: bool = True,
    ) -> dict[str, Any]:
        """One joint inference call; spans and confidences are always returned."""

        entities, relations = self._run(text, schema, threshold)
        return self._payload(entities, relations)

    def extract_long(
        self,
        text: str,
        schema: _RelexSchema,
        *,
        threshold: float,
        chunk_size: int,
        chunk_overlap: int,
        include_spans: bool = True,
        include_confidence: bool = True,
    ) -> dict[str, Any]:
        """Window long subjects at word boundaries and remap spans globally.

        Windows are contiguous slices of the original text split on
        whitespace (the splitter the checkpoint fixes), so every returned
        character offset shifts exactly by the window start and the parent's
        grounding re-check stays exact. Overlapping windows may emit duplicate
        mentions; the parent translator dedupes by (class, mention, span).
        """

        if chunk_overlap >= chunk_size or chunk_size < 1:
            raise ValueError("windowed chunking parameters are inconsistent")
        word_spans = [match.span() for match in re.finditer(r"\S+", text)]
        if not word_spans:
            return self._payload([], [])
        entities: list[dict[str, Any]] = []
        relations: list[dict[str, Any]] = []
        step = chunk_size - chunk_overlap
        left = 0
        while left < len(word_spans):
            window_words = word_spans[left : left + chunk_size]
            lo, hi = window_words[0][0], window_words[-1][1]
            window_entities, window_relations = self._run(text[lo:hi], schema, threshold)
            entities.extend(self._shift(entity, lo) for entity in window_entities)
            relations.extend(self._shift_relation(relation, lo) for relation in window_relations)
            if left + chunk_size >= len(word_spans):
                break
            left += step
        return self._payload(entities, relations)

    def _run(self, text: str, schema: _RelexSchema, threshold: float) -> tuple[list, list]:
        result = self._model.inference(
            [text],
            labels=dict(schema.entity_labels),
            relations=list(schema.relation_labels),
            flat_ner=self._flat_ner,
            threshold=threshold,
            adjacency_threshold=self._adjacency_threshold,
            relation_threshold=self._relation_threshold,
            return_relations=True,
        )
        if isinstance(result, tuple):
            entities, relations = result
        else:  # pragma: no cover - defensive: relations always requested
            entities, relations = result, []
        return (entities[0] if entities else []), (relations[0] if relations else [])

    @staticmethod
    def _shift(item: dict[str, Any], offset: int) -> dict[str, Any]:
        return {**item, "start": item["start"] + offset, "end": item["end"] + offset}

    @classmethod
    def _shift_relation(cls, item: dict[str, Any], offset: int) -> dict[str, Any]:
        return {
            **item,
            "head": cls._shift(item["head"], offset),
            "tail": cls._shift(item["tail"], offset),
        }

    @staticmethod
    def _payload(entities: list, relations: list) -> dict[str, Any]:
        grouped_entities: dict[str, list[dict[str, Any]]] = {}
        seen_entities: set[tuple[str, int, int]] = set()
        for item in entities or ():
            key = (str(item.get("label")), item["start"], item["end"])
            if key in seen_entities:  # v1 token mode can emit identical spans twice
                continue
            seen_entities.add(key)
            grouped_entities.setdefault(str(item.get("label")), []).append(
                {
                    "start": item["start"],
                    "end": item["end"],
                    "text": item["text"],
                    "confidence": item.get("score"),
                }
            )
        grouped_relations: dict[str, list[dict[str, Any]]] = {}
        seen_relations: set[tuple[str, int, int, int, int]] = set()
        for item in relations or ():
            head, tail = item.get("head") or {}, item.get("tail") or {}
            key = (
                str(item.get("relation")),
                head["start"],
                head["end"],
                tail["start"],
                tail["end"],
            )
            if key in seen_relations:
                continue
            seen_relations.add(key)
            grouped_relations.setdefault(str(item.get("relation")), []).append(
                {
                    "head": {"start": head["start"], "end": head["end"], "text": head["text"]},
                    "tail": {"start": tail["start"], "end": tail["end"], "text": tail["text"]},
                    "confidence": item.get("score"),
                }
            )
        return {"entities": grouped_entities, "relation_extraction": grouped_relations}


class GlinerRelexExtractor(GlinerExtractor):
    """Grounded local GLiNER-relex proposals for one neutral operation.

    Inherits every guarantee from :class:`~synirmos.extraction.gliner.GlinerExtractor`
    (closed-vocabulary projection with a collision-checked round trip, byte
    grounding, one backend call per non-abstained ``propose``, deterministic
    abstention under limits, ``device="cpu"`` pinning through ``map_location``)
    and adds relation-first decoding:

    * the checkpoint predicts entity spans, entity-pair adjacency and relation
      types jointly, so the schema's predicates condition the model just like
      its classes do — with bare relation labels (v1 has no relation-label
      descriptions; ``predicate_descriptions`` stay soft guidance and are
      recorded in the task fingerprint);
    * ``relation_threshold`` / ``adjacency_threshold`` tune the relation stage
      separately from entity typing; ``None`` follows v1's default of reusing
      ``threshold`` for every stage;
    * a raw gliner v1 model may be passed as ``backend`` directly — it is
      wrapped in :class:`_RelexBackend` automatically;
    * subjects longer than ``long_above_chars`` are windowed by the adapter
      itself (v1 truncates silently beyond the checkpoint's 1024-word
      window otherwise), with globally remapped spans.

    Profile identity is kept honest: the task spec is a distinct
    ``synirmos:extraction/gliner-relex`` implementation whose fingerprint
    includes the relation-stage thresholds, and the model spec is qualified by
    the ``gliner`` (v1) distribution version.

    The defaults are calibrated for *natural-phrase* labels. If reports show
    ``relations_seen=0`` with all drop counters at zero, suspect label shape
    (camelCase compounds) or entity starvation before tuning gates — see the
    module docstring and Refs #119/#149.
    """

    name = "gliner-relex"
    version = RELEX_IMPLEMENTATION_VERSION

    _task_implementation = RELEX_IMPLEMENTATION
    _task_version = RELEX_TASK_VERSION
    _model_prefix = "gliner"
    _distribution_name = "gliner"

    def __init__(
        self,
        schema: ExtractionSchema,
        *,
        model_id: str = DEFAULT_RELEX_MODEL_ID,
        device: str = "auto",
        threshold: float = 0.3,
        relation_threshold: float | None = None,
        adjacency_threshold: float | None = None,
        max_sentence_distance: int | None = None,
        enforce_schema_endpoints: bool = False,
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
        _backend_holder: Any | None = None,
    ) -> None:
        for gate, value in (
            ("relation_threshold", relation_threshold),
            ("adjacency_threshold", adjacency_threshold),
        ):
            if value is not None and not 0.0 <= value <= 1.0:
                raise ValueError(f"{gate} must be within [0, 1]")
        # word_splitter is intentionally not exposed: the checkpoint fixes it.
        super().__init__(
            schema,
            model_id=model_id,
            device=device,
            threshold=threshold,
            relation_threshold=relation_threshold,
            max_sentence_distance=max_sentence_distance,
            enforce_schema_endpoints=enforce_schema_endpoints,
            word_splitter="whitespace",
            quantize=quantize,
            compile_model=compile_model,
            long_above_chars=long_above_chars,
            long_chunk_words=long_chunk_words,
            long_chunk_overlap=long_chunk_overlap,
            max_relation_evidence_chars=max_relation_evidence_chars,
            class_labels=class_labels,
            predicate_labels=predicate_labels,
            label_descriptions=label_descriptions,
            predicate_descriptions=predicate_descriptions,
            backend=None,
            loader=loader or _default_relex_loader,
            authoritative_schema_fingerprint=authoritative_schema_fingerprint,
            vocabulary_fingerprint=vocabulary_fingerprint,
            _backend_holder=_backend_holder,
        )
        self.adjacency_threshold = adjacency_threshold
        if backend is not None and _backend_holder is None:
            self._backend = self._as_backend(backend)

    def _clone_base_kwargs(self) -> dict[str, Any]:
        kwargs = super()._clone_base_kwargs()
        kwargs.pop("word_splitter", None)
        kwargs["adjacency_threshold"] = self.adjacency_threshold
        return kwargs

    def _backend_threshold(self) -> float:
        """Relex receives ``relation_threshold`` separately, so entity threshold stays exact."""
        return self.threshold

    def _task_config(self) -> dict[str, Any]:
        config = super()._task_config()
        config["relation_threshold"] = self.relation_threshold
        config["adjacency_threshold"] = self.adjacency_threshold
        return config

    def _model_config(self) -> dict[str, Any]:
        config = super()._model_config()
        config["relex_window_words"] = RELEX_WINDOW_WORDS
        return config

    def _as_backend(self, backend: Any) -> Any:
        if hasattr(backend, "create_schema") and hasattr(backend, "extract"):
            return backend
        if hasattr(backend, "inference"):
            return _RelexBackend(
                backend,
                relation_threshold=self.relation_threshold,
                adjacency_threshold=self.adjacency_threshold,
            )
        raise TypeError(
            "GLiNER-relex backend must expose v1 inference() or the "
            "gliner2-shaped create_schema()/extract() seam"
        )

    def _ensure_backend(self) -> Any:
        if self._backend is None:
            device = _resolve_device(self.device)
            loaded = self._loader(
                self.model_id,
                device=device,
                quantize=self.quantize,
                compile_model=self.compile_model,
                word_splitter=self.word_splitter,
            )
            self._backend = self._as_backend(loaded)
        return self._backend


__all__ = [
    "DEFAULT_RELEX_MODEL_ID",
    "RELEX_IMPLEMENTATION",
    "GlinerRelexExtractor",
    "GlinerProposalReport",
]
