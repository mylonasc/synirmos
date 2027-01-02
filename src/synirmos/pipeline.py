"""Acquisition pipeline configuration connecting parsers, ontologies, prior context, and extractors."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from threading import Event
from time import perf_counter
from typing import Any, Literal

from .core.context import ExposureSet
from .core.contracts import canonical_json, contract_id, json_fingerprint
from .core.documents import SourceSpan
from .core.extraction import ExtractionLimits
from .core.logging import get_logger, log_stage
from .core.ports.extraction import Extractor
from .extraction.ontology_selection import OntologySelector
from .extraction.prior_context import (
    LinkMatch,
    LinkSuggestion,
    MissingIndexPolicy,
    PriorContextBundle,
    build_extractor_context,
    suggest_links,
)
from .extraction.simple import (
    ExtractedEntity,
    ExtractedRelation,
    ExtractionResult,
    PassageInput,
    SchemaErrorPolicy,
    extract,
    semantic_entity_key,
)
from .ontology import Ontology
from .parsing.enrichment import Enricher, Enrichment, NativePassage
from .processing.ontology.vocabulary import OntologySlice
from .sources.text_document import CapturedDocument

ContextStrategy = Literal["none", "structural", "graph", "hybrid"]


@dataclass(frozen=True)
class Pipeline:
    """Describe acquisition, prior-context, and extraction choices without a job queue."""

    extractor: Extractor | Callable[..., Any] | None = None
    context: ContextStrategy = "structural"
    on_schema_error: SchemaErrorPolicy = "report"
    limits: ExtractionLimits = field(default_factory=ExtractionLimits)
    ontology: Ontology | None = None
    ontology_selector: OntologySelector | None = None
    context_filters: Mapping[str, Any] | None = None
    context_top_k: int = 5
    context_hops: int = 1
    context_max_tokens: int = 800
    context_reasoning: bool = False
    on_missing_index: MissingIndexPolicy = "error"

    def __post_init__(self) -> None:
        if self.context not in {"none", "structural", "graph", "hybrid"}:
            raise ValueError("context must be one of 'none', 'structural', 'graph', or 'hybrid'")
        if self.on_schema_error not in {"report", "strict"}:
            raise ValueError("on_schema_error must be 'report' or 'strict'")
        if self.on_missing_index not in {"error", "degrade"}:
            raise ValueError("on_missing_index must be 'error' or 'degrade'")
        if self.ontology is not None and not isinstance(self.ontology, Ontology):
            raise TypeError("Pipeline.ontology must be an Ontology instance")
        if self.ontology_selector is not None and not isinstance(
            self.ontology_selector, OntologySelector
        ):
            raise TypeError(
                "Pipeline.ontology_selector must implement the OntologySelector protocol"
            )
        if self.extractor is not None and not (
            isinstance(self.extractor, Extractor) or callable(self.extractor)
        ):
            raise TypeError("Pipeline.extractor must implement Extractor.propose or be callable")
        if type(self.context_top_k) is not int or self.context_top_k < 1:
            raise ValueError("Pipeline.context_top_k must be a positive integer")
        if type(self.context_hops) is not int or self.context_hops < 0:
            raise ValueError("Pipeline.context_hops must be a non-negative integer")
        if type(self.context_max_tokens) is not int or self.context_max_tokens < 1:
            raise ValueError("Pipeline.context_max_tokens must be a positive integer")


@dataclass(frozen=True)
class PipelineRun:
    """Result of executing a Pipeline over an Enrichment batch."""

    enrichment: Enrichment
    rejected: tuple[str, ...]
    effective_context: str
    exposure_fingerprint: str | None
    link_candidates: tuple[LinkSuggestion, ...]


class IngestCancelledError(RuntimeError):
    """Raised when an in-flight resumable ingestion is cooperatively cancelled."""


def _encode_evidence(evidence: SourceSpan | str) -> dict[str, Any]:
    if isinstance(evidence, SourceSpan):
        return {"kind": "span", "value": evidence.model_dump(mode="json")}
    return {"kind": "locator", "value": str(evidence)}


def _decode_evidence(raw: Mapping[str, Any]) -> SourceSpan | str:
    if raw.get("kind") == "span":
        return SourceSpan.model_validate(raw["value"])
    return str(raw["value"])


@dataclass(frozen=True)
class CachedPassageExtraction:
    """Serializable per-passage extraction output used for durable resume checkpoints."""

    result: ExtractionResult
    reused_keys: tuple[tuple[str, str], ...]
    link_candidates: tuple[LinkSuggestion, ...]
    effective_strategy: str
    exposure_fingerprint: str
    prior_diagnostics: tuple[str, ...] = ()
    vocabulary_fingerprint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "entities": [
                {
                    "local_key": e.local_key,
                    "name": e.name,
                    "class_id": e.class_id,
                    "label": e.label,
                    "evidence": _encode_evidence(e.evidence),
                    "quote": e.quote,
                    "attributes": dict(e.attributes),
                    "reuse_entity_id": e.reuse_entity_id,
                    "source_id": e.source_id,
                }
                for e in self.result.entities
            ],
            "relations": [
                {
                    "local_key": r.local_key,
                    "subject_key": r.subject_key,
                    "predicate_id": r.predicate_id,
                    "predicate": r.predicate,
                    "object_key": r.object_key,
                    "evidence": _encode_evidence(r.evidence),
                    "quote": r.quote,
                    "attributes": dict(r.attributes),
                }
                for r in self.result.relations
            ],
            "diagnostics": list(self.result.diagnostics),
            "rejected": list(self.result.rejected),
            "reused_keys": [[k, v] for k, v in self.reused_keys],
            "link_candidates": [
                {
                    "mention_key": lc.mention_key,
                    "mention_name": lc.mention_name,
                    "mention_class": lc.mention_class,
                    "status": lc.status,
                    "exposure_fingerprint": lc.exposure_fingerprint,
                    "candidates": [
                        {
                            "entity_id": m.entity_id,
                            "name": m.name,
                            "class_id": m.class_id,
                            "score": m.score,
                            "features": list(m.features),
                        }
                        for m in lc.candidates
                    ],
                }
                for lc in self.link_candidates
            ],
            "effective_strategy": self.effective_strategy,
            "exposure_fingerprint": self.exposure_fingerprint,
            "prior_diagnostics": list(self.prior_diagnostics),
        }
        if self.vocabulary_fingerprint is not None:
            payload["vocabulary_fingerprint"] = self.vocabulary_fingerprint
        return payload

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CachedPassageExtraction:
        entities = tuple(
            ExtractedEntity(
                local_key=str(e["local_key"]),
                name=str(e["name"]),
                class_id=str(e["class_id"]),
                label=str(e["label"]),
                evidence=_decode_evidence(e["evidence"]),
                quote=str(e["quote"]),
                attributes=dict(e.get("attributes") or {}),
                reuse_entity_id=e.get("reuse_entity_id"),
                source_id=e.get("source_id"),
            )
            for e in data.get("entities", ())
        )
        relations = tuple(
            ExtractedRelation(
                local_key=str(r["local_key"]),
                subject_key=str(r["subject_key"]),
                predicate_id=str(r["predicate_id"]),
                predicate=str(r["predicate"]),
                object_key=str(r["object_key"]),
                evidence=_decode_evidence(r["evidence"]),
                quote=str(r["quote"]),
                attributes=dict(r.get("attributes") or {}),
            )
            for r in data.get("relations", ())
        )
        links = tuple(
            LinkSuggestion(
                mention_key=str(lc["mention_key"]),
                mention_name=str(lc["mention_name"]),
                mention_class=str(lc["mention_class"]),
                status=lc["status"],
                exposure_fingerprint=str(lc["exposure_fingerprint"]),
                candidates=tuple(
                    LinkMatch(
                        entity_id=str(m["entity_id"]),
                        name=str(m["name"]),
                        class_id=str(m["class_id"]),
                        score=float(m["score"]),
                        features=tuple(str(f) for f in m.get("features", ())),
                    )
                    for m in lc.get("candidates", ())
                ),
            )
            for lc in data.get("link_candidates", ())
        )
        return cls(
            result=ExtractionResult(
                entities=entities,
                relations=relations,
                diagnostics=tuple(str(d) for d in data.get("diagnostics", ())),
                rejected=tuple(str(r) for r in data.get("rejected", ())),
            ),
            reused_keys=tuple((str(k), str(v)) for k, v in data.get("reused_keys", ())),
            link_candidates=links,
            effective_strategy=str(data["effective_strategy"]),
            exposure_fingerprint=str(data["exposure_fingerprint"]),
            prior_diagnostics=tuple(str(d) for d in data.get("prior_diagnostics", ())),
            vocabulary_fingerprint=data.get("vocabulary_fingerprint"),
        )


_LOGGER = get_logger(__name__)


def _replay_structural(batch: Enrichment, capture: CapturedDocument | None) -> Enricher:
    out = (
        Enricher.for_document(capture.revision, capture.data)
        if capture is not None
        else Enricher(batch.source_instance, batch.revision_id)
    )
    if batch.parser_artifact is not None:
        out.describe_parser(batch.parser_artifact)
    for entity in batch.entities:
        out.entity(
            entity.label,
            key=entity.key,
            evidence=entity.evidence,
            metadata=entity.metadata.to_dict(),
        )
    for rel in batch.relations:
        out.relate(
            rel.source,
            rel.predicate,
            rel.target,
            evidence=rel.evidence,
            key=rel.key,
            metadata=rel.metadata.to_dict(),
        )
    for passage in batch.passages:
        if isinstance(passage, NativePassage):
            out.native_passage(
                passage.text,
                owner=passage.owner,
                locator=passage.locator,
                metadata=passage.metadata.to_dict(),
            )
        else:
            out.passage(passage.span, owner=passage.owner, metadata=passage.metadata.to_dict())
    for diag in batch.diagnostics:
        out.note(diag)
    return out


def _passage_input(passage, capture: CapturedDocument | None) -> PassageInput:
    if isinstance(passage, NativePassage):
        return PassageInput(
            text=passage.text,
            owner_id=passage.owner,
            metadata=passage.metadata.to_dict(),
            locator=passage.locator,
        )
    if capture is None:
        raise ValueError("Byte-backed passage extraction requires the original capture")
    quote = passage.span.extract(capture.data).decode(capture.revision.encoding)
    return PassageInput(
        text=quote,
        owner_id=passage.owner,
        metadata=passage.metadata.to_dict(),
        span=passage.span,
        revision=capture.revision,
        original_bytes=capture.data,
    )


def describe_extractor(extractor: Any) -> dict[str, str | None]:
    """Return a JSON-safe summary of an extractor's type, provider, and model."""
    if extractor is None:
        return {"extractor": "none", "provider": None, "model": None, "label": "none"}
    if isinstance(extractor, Extractor):
        kind = type(extractor).__name__
        model_id = getattr(extractor, "model_id", None)
        provider: str | None = None
        model: str | None = None
        settings = getattr(extractor, "settings", None) or getattr(extractor, "_settings", None)
        if settings is not None:
            raw_provider = getattr(settings, "provider", None)
            raw_model = getattr(settings, "model", None)
            if isinstance(raw_provider, str) and raw_provider:
                provider = raw_provider
            if isinstance(raw_model, str) and raw_model:
                model = raw_model
        if isinstance(model_id, str) and model_id:
            if ":" in model_id and provider is None:
                prefix, rest = model_id.split(":", 1)
                if prefix and rest:
                    provider = prefix
                    model = model or rest
            elif model is None:
                model = model_id
        parts = [kind]
        if provider and model:
            parts.append(f"{provider}/{model}")
        elif model:
            parts.append(model)
        elif provider:
            parts.append(provider)
        return {
            "extractor": kind,
            "provider": provider,
            "model": model,
            "label": " · ".join(parts),
        }
    fn_name = getattr(extractor, "__name__", None) or type(extractor).__name__
    return {"extractor": str(fn_name), "provider": "callable", "model": None, "label": str(fn_name)}


def _merge_agent_link_suggestions(
    suggestions: list[LinkSuggestion],
    extractor: Any,
) -> None:
    """Merge tool-discovered LinkSuggestions from an agentic extractor into pipeline suggestions."""
    agent_report = getattr(extractor, "last_report", None)
    agent_links = getattr(agent_report, "link_suggestions", ())
    if not agent_links:
        return
    existing_by_key = {s.mention_key: i for i, s in enumerate(suggestions)}
    for alink in agent_links:
        if not isinstance(alink, LinkSuggestion):
            continue
        prev_idx = existing_by_key.get(alink.mention_key)
        if prev_idx is None:
            existing_by_key[alink.mention_key] = len(suggestions)
            suggestions.append(alink)
        elif (
            suggestions[prev_idx].status == "new"
            and alink.status in ("candidate", "ambiguous")
            and alink.candidates
        ):
            suggestions[prev_idx] = alink


def corpus_mention_key(revision_id: str, passage_id: str, local_key: str) -> str:
    """Return a deterministic, revision- and passage-scoped entity key for corpus mode."""
    return contract_id("corpus-mention", revision_id, passage_id, local_key)


def enrich_with_pipeline(
    batch: Enrichment,
    *,
    capture: CapturedDocument | None,
    ontology: Ontology | None,
    pipeline: Pipeline,
    prior_provider: Callable[[str], PriorContextBundle] | None = None,
    observation_metadata: Mapping[str, Any] | None = None,
    load_passage: Callable[[int, str], CachedPassageExtraction | None] | None = None,
    save_passage: Callable[[int, str, CachedPassageExtraction], None] | None = None,
    cancel_event: Event | None = None,
    on_passage_done: Callable[[int, int, bool], None] | None = None,
    scope_mentions_by_revision: bool = False,
) -> PipelineRun:
    """Run ``pipeline.extractor`` over already-emitted passages without re-parsing."""
    if pipeline.extractor is None or not batch.passages:
        return PipelineRun(
            enrichment=batch,
            rejected=(),
            effective_context="none",
            exposure_fingerprint=None,
            link_candidates=(),
        )
    active_ontology = pipeline.ontology or ontology
    if active_ontology is None:
        raise ValueError("Semantic extraction requires an Ontology on KnowledgeBase or Pipeline")
    if pipeline.context in {"graph", "hybrid"} and prior_provider is None:
        raise ValueError(
            f"Pipeline context={pipeline.context!r} requires a KnowledgeBase prior context provider"
        )

    t_start = perf_counter()
    extractor_desc = describe_extractor(pipeline.extractor)
    extractor_name = extractor_desc["label"] or type(pipeline.extractor).__name__
    with log_stage(
        "kb.pipeline",
        extractor=extractor_name,
        context=pipeline.context,
        passages=len(batch.passages),
    ):
        out = _replay_structural(batch, capture)
        entities_by_id = {e.id: e for e in batch.entities}
        rejected_messages: list[str] = []
        declared_semantic: dict[str, str] = {}
        all_links: list[LinkSuggestion] = []
        exposure_fps: list[str] = []
        effective_strategies: list[str] = []
        mention_counter = 0
        extracted_entities = 0
        extracted_relations = 0
        cached_count = 0
        prior_total_ms = 0.0
        extract_total_ms = 0.0

        for idx, passage in enumerate(batch.passages):
            if cancel_event is not None and cancel_event.is_set():
                raise IngestCancelledError(
                    f"Ingestion cancelled before passage {idx + 1}/{len(batch.passages)}"
                )
            p_input = _passage_input(passage, capture)
            owner_entity = entities_by_id.get(passage.owner)
            owner_info = {
                "id": passage.owner,
                "label": owner_entity.label if owner_entity else None,
                "key": owner_entity.key if owner_entity else None,
                "metadata": owner_entity.metadata.to_dict() if owner_entity else {},
            }
            merged_p_meta = {
                **(dict(observation_metadata) if observation_metadata else {}),
                **dict(p_input.metadata),
            }
            selector_fp = (
                pipeline.ontology_selector.selector_spec.fingerprint
                if pipeline.ontology_selector is not None
                else None
            )
            vocab_fp = getattr(pipeline.extractor, "vocabulary_fingerprint", None)
            passage_fp = json_fingerprint(
                {
                    "passage_id": passage.id,
                    "text": p_input.text,
                    "ontology": active_ontology.fingerprint,
                    "extractor": extractor_desc,
                    "context": pipeline.context,
                    "on_schema_error": pipeline.on_schema_error,
                    **({"vocabulary": vocab_fp} if vocab_fp is not None else {}),
                    **({"ontology_selector": selector_fp} if selector_fp is not None else {}),
                }
            )
            cached = load_passage(idx, passage_fp) if load_passage is not None else None
            from_cache = cached is not None
            if cached is not None:
                cached_count += 1
                result = cached.result
                reused_keys = dict(cached.reused_keys)
                suggestions = list(cached.link_candidates)
                effective_strategies.append(cached.effective_strategy)
                exposure_fps.append(cached.exposure_fingerprint)
                for diag in cached.prior_diagnostics:
                    out.note(diag)
            else:
                prior_bundle: PriorContextBundle | None = None
                exposure_set: ExposureSet | None = None
                ctx: dict[str, Any] | None = None
                prior_diags: list[str] = []
                if pipeline.context == "none":
                    eff_strategy = "none"
                    exp_fp = json_fingerprint(["none", passage.id])
                elif pipeline.context == "structural":
                    ctx = build_extractor_context(
                        owner_info=owner_info,
                        passage_metadata=merged_p_meta,
                        prior=None,
                        ontology_release=active_ontology._release,
                    )
                    eff_strategy = "structural"
                    exp_fp = ctx["exposure_fingerprint"]
                else:
                    assert prior_provider is not None
                    t_prior = perf_counter()
                    prior_bundle = prior_provider(p_input.text)
                    prior_total_ms += (perf_counter() - t_prior) * 1000.0
                    prior_diags = list(prior_bundle.diagnostics)
                    for diag in prior_diags:
                        out.note(diag)
                    ctx = build_extractor_context(
                        owner_info=owner_info,
                        passage_metadata=merged_p_meta,
                        prior=prior_bundle,
                        ontology_release=active_ontology._release,
                    )
                    eff_strategy = prior_bundle.effective_strategy
                    exp_fp = prior_bundle.exposure_fingerprint
                    if prior_bundle.scope is not None and prior_bundle.exposure_result is not None:
                        exposure_set = ExposureSet(
                            scope=prior_bundle.scope,
                            contexts=(prior_bundle.exposure_result.exposure(),),
                        )

                active_slice: OntologySlice | None = None
                if pipeline.ontology_selector is not None:
                    prior_class_ids: list[str] = []
                    if prior_bundle is not None:
                        for ent in prior_bundle.entities:
                            props = ent.properties.to_dict()
                            raw_cid = props.get("ontology_class") or props.get("class_id")
                            if isinstance(raw_cid, str) and raw_cid.strip():
                                prior_class_ids.append(raw_cid.strip())
                            elif ent.labels:
                                prior_class_ids.append(ent.labels[0])
                    active_slice = pipeline.ontology_selector.select(
                        p_input.text,
                        active_ontology,
                        metadata=merged_p_meta,
                        prior_class_ids=prior_class_ids,
                    )

                effective_strategies.append(eff_strategy)
                exposure_fps.append(exp_fp)

                t_ext = perf_counter()
                result = extract(
                    p_input,
                    active_ontology.schema,
                    pipeline.extractor,
                    context=ctx,
                    exposure=exposure_set,
                    on_schema_error=pipeline.on_schema_error,
                    limits=pipeline.limits,
                    ontology_release=active_ontology._release.version,
                    vocabulary_slice=active_slice,
                )
                extract_total_ms += (perf_counter() - t_ext) * 1000.0

                reused_keys = {}
                suggestions = []
                if prior_bundle is not None and result.entities:
                    suggestions = list(
                        suggest_links(
                            result.entities,
                            prior_bundle,
                            ontology_release=active_ontology._release,
                            passage_text=p_input.text,
                            passage_metadata=merged_p_meta,
                        )
                    )
                    prior_by_id = {e.entity_id: e for e in prior_bundle.entities}
                    for sug in suggestions:
                        if sug.status == "reused_exact_id" and sug.candidates:
                            target_rec = prior_by_id.get(sug.candidates[0].entity_id)
                            sk = (
                                None
                                if target_rec is None
                                else target_rec.properties.to_dict().get("source_key")
                            )
                            if isinstance(sk, str) and sk:
                                reused_keys[sug.mention_key] = sk
                _merge_agent_link_suggestions(suggestions, pipeline.extractor)

                if save_passage is not None:
                    save_passage(
                        idx,
                        passage_fp,
                        CachedPassageExtraction(
                            result=result,
                            reused_keys=tuple(reused_keys.items()),
                            link_candidates=tuple(suggestions),
                            effective_strategy=eff_strategy,
                            exposure_fingerprint=exp_fp,
                            prior_diagnostics=tuple(prior_diags),
                            vocabulary_fingerprint=(
                                active_slice.slice_fingerprint
                                if active_slice is not None
                                else vocab_fp
                            ),
                        ),
                    )

            for code in result.diagnostics:
                out.note(code)
            rejected_messages.extend(result.rejected)
            all_links.extend(suggestions)
            extracted_entities += len(result.entities)
            extracted_relations += len(result.relations)
            if result.rejected:
                _LOGGER.debug(
                    "Passage %d/%d rejected %d candidate(s): %s",
                    idx + 1,
                    len(batch.passages),
                    len(result.rejected),
                    result.rejected[:3],
                )

            local_to_uid: dict[str, str] = {}
            for item in result.entities:
                mention_scoped = (
                    scope_mentions_by_revision
                    and item.local_key not in reused_keys
                    and not item.source_id
                )
                skey = reused_keys.get(item.local_key) or (
                    item.source_id
                    if item.source_id
                    else (
                        corpus_mention_key(batch.revision_id, passage.id, item.local_key)
                        if mention_scoped
                        else semantic_entity_key(item.class_id, item.name)
                    )
                )
                uid = declared_semantic.get(skey)
                if uid is None:
                    extra_meta: dict[str, Any] = {}
                    if scope_mentions_by_revision:
                        extra_meta = {
                            "mention_scope": "corpus",
                            "mention_revision_id": batch.revision_id,
                            "mention_source_instance": batch.source_instance,
                            "mention_passage_id": passage.id,
                            "mention_local_key": item.local_key,
                        }
                    uid = out.entity(
                        item.label,
                        key=skey,
                        evidence=item.evidence,
                        metadata={
                            "name": item.name,
                            "ontology_class": item.class_id,
                            "origin": "extracted",
                            **extra_meta,
                            **dict(item.attributes),
                        },
                    )
                    declared_semantic[skey] = uid
                local_to_uid[item.local_key] = uid
                mention_counter += 1
                out.relate(
                    passage.owner,
                    "MENTIONS",
                    uid,
                    evidence=item.evidence,
                    key=canonical_json(["mention", passage.owner, mention_counter]),
                )

            for rel in result.relations:
                out.relate(
                    local_to_uid[rel.subject_key],
                    rel.predicate,
                    local_to_uid[rel.object_key],
                    evidence=rel.evidence,
                    metadata={
                        "ontology_predicate": rel.predicate_id,
                        "origin": "extracted",
                        **dict(rel.attributes),
                    },
                )

            if on_passage_done is not None:
                on_passage_done(idx + 1, len(batch.passages), from_cache)

        effective = effective_strategies[-1] if effective_strategies else pipeline.context
        combined_fp = json_fingerprint(exposure_fps) if exposure_fps else None
        elapsed_ms = (perf_counter() - t_start) * 1000.0
        _LOGGER.info(
            "Pipeline finished %d passage(s) in %.1fms "
            "(prior=%.1fms extract=%.1fms cached=%d effective_context=%s): "
            "entities=%d unique=%d relations=%d links=%d rejected=%d",
            len(batch.passages),
            elapsed_ms,
            prior_total_ms,
            extract_total_ms,
            cached_count,
            effective,
            extracted_entities,
            len(declared_semantic),
            extracted_relations,
            len(all_links),
            len(rejected_messages),
        )
        return PipelineRun(
            enrichment=out.finish(),
            rejected=tuple(rejected_messages),
            effective_context=effective,
            exposure_fingerprint=combined_fp,
            link_candidates=tuple(all_links),
        )
