"""Acquisition pipeline configuration connecting parsers, ontologies, prior context, and extractors."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, Literal

from .core.context import ExposureSet
from .core.contracts import canonical_json, json_fingerprint
from .core.extraction import ExtractionLimits
from .core.logging import get_logger, log_stage
from .core.ports.extraction import Extractor
from .extraction.prior_context import (
    LinkSuggestion,
    MissingIndexPolicy,
    PriorContextBundle,
    build_extractor_context,
    suggest_links,
)
from .extraction.simple import (
    ExtractionResult,
    PassageInput,
    SchemaErrorPolicy,
    extract,
    semantic_entity_key,
)
from .ontology import Ontology
from .parsing.enrichment import Enricher, Enrichment, NativePassage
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


def enrich_with_pipeline(
    batch: Enrichment,
    *,
    capture: CapturedDocument | None,
    ontology: Ontology | None,
    pipeline: Pipeline,
    prior_provider: Callable[[str], PriorContextBundle] | None = None,
    observation_metadata: Mapping[str, Any] | None = None,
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
    extractor_name = type(pipeline.extractor).__name__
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

        for idx, passage in enumerate(batch.passages):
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

            prior_bundle: PriorContextBundle | None = None
            exposure_set: ExposureSet | None = None
            ctx: dict[str, Any] | None = None
            if pipeline.context == "none":
                effective_strategies.append("none")
                exposure_fps.append(json_fingerprint(["none", passage.id]))
            elif pipeline.context == "structural":
                ctx = build_extractor_context(
                    owner_info=owner_info,
                    passage_metadata=merged_p_meta,
                    prior=None,
                    ontology_release=active_ontology._release,
                )
                effective_strategies.append("structural")
                exposure_fps.append(ctx["exposure_fingerprint"])
            else:
                assert prior_provider is not None
                prior_bundle = prior_provider(p_input.text)
                for diag in prior_bundle.diagnostics:
                    out.note(diag)
                ctx = build_extractor_context(
                    owner_info=owner_info,
                    passage_metadata=merged_p_meta,
                    prior=prior_bundle,
                    ontology_release=active_ontology._release,
                )
                effective_strategies.append(prior_bundle.effective_strategy)
                exposure_fps.append(prior_bundle.exposure_fingerprint)
                if prior_bundle.scope is not None and prior_bundle.exposure_result is not None:
                    exposure_set = ExposureSet(
                        scope=prior_bundle.scope,
                        contexts=(prior_bundle.exposure_result.exposure(),),
                    )

            result: ExtractionResult = extract(
                p_input,
                active_ontology.schema,
                pipeline.extractor,
                context=ctx,
                exposure=exposure_set,
                on_schema_error=pipeline.on_schema_error,
                limits=pipeline.limits,
                ontology_release=active_ontology._release.version,
            )
            for code in result.diagnostics:
                out.note(code)
            rejected_messages.extend(result.rejected)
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

            reused_keys: dict[str, str] = {}
            if prior_bundle is not None and result.entities:
                suggestions = suggest_links(
                    result.entities,
                    prior_bundle,
                    ontology_release=active_ontology._release,
                    passage_text=p_input.text,
                    passage_metadata=merged_p_meta,
                )
                all_links.extend(suggestions)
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

            local_to_uid: dict[str, str] = {}
            for item in result.entities:
                skey = reused_keys.get(item.local_key) or (
                    item.source_id
                    if item.source_id
                    else semantic_entity_key(item.class_id, item.name)
                )
                uid = declared_semantic.get(skey)
                if uid is None:
                    uid = out.entity(
                        item.label,
                        key=skey,
                        evidence=item.evidence,
                        metadata={
                            "name": item.name,
                            "ontology_class": item.class_id,
                            "origin": "extracted",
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

        effective = effective_strategies[-1] if effective_strategies else pipeline.context
        combined_fp = json_fingerprint(exposure_fps) if exposure_fps else None
        elapsed_ms = (perf_counter() - t_start) * 1000.0
        _LOGGER.info(
            "Pipeline finished %d passage(s) in %.1fms (effective_context=%s): "
            "entities=%d unique=%d relations=%d links=%d rejected=%d",
            len(batch.passages),
            elapsed_ms,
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
