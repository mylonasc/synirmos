"""Acquisition pipeline configuration connecting parsers, ontologies and extractors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from .core.contracts import canonical_json
from .core.extraction import ExtractionLimits
from .core.ports.extraction import Extractor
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
_SUPPORTED_S3_CONTEXTS = frozenset({"none", "structural"})


@dataclass(frozen=True)
class Pipeline:
    """Describe acquisition and extraction choices without creating a job queue."""

    extractor: Extractor | Callable[..., Any] | None = None
    context: ContextStrategy = "none"
    on_schema_error: SchemaErrorPolicy = "report"
    limits: ExtractionLimits = field(default_factory=ExtractionLimits)
    ontology: Ontology | None = None

    def __post_init__(self) -> None:
        if self.context not in {"none", "structural", "graph", "hybrid"}:
            raise ValueError("context must be one of 'none', 'structural', 'graph', or 'hybrid'")
        if self.on_schema_error not in {"report", "strict"}:
            raise ValueError("on_schema_error must be 'report' or 'strict'")
        if self.ontology is not None and not isinstance(self.ontology, Ontology):
            raise TypeError("Pipeline.ontology must be an Ontology instance")
        if self.extractor is not None and not (
            isinstance(self.extractor, Extractor) or callable(self.extractor)
        ):
            raise TypeError("Pipeline.extractor must implement Extractor.propose or be callable")


def enrich_with_pipeline(
    batch: Enrichment,
    *,
    capture: CapturedDocument | None,
    ontology: Ontology | None,
    pipeline: Pipeline,
) -> tuple[Enrichment, tuple[str, ...]]:
    """Run ``pipeline.extractor`` over already-emitted passages without re-parsing.

    Returns a combined ``Enrichment`` containing both structural and validated
    semantic entities/relations (with ``MENTIONS`` provenance edges from each
    passage owner) plus any rejected schema-violation messages.
    """
    if pipeline.extractor is None or not batch.passages:
        return batch, ()
    if pipeline.context not in _SUPPORTED_S3_CONTEXTS:
        raise NotImplementedError(
            f"Pipeline context={pipeline.context!r} requires prior-context retrieval (stage S6)"
        )
    active_ontology = pipeline.ontology or ontology
    if active_ontology is None:
        raise ValueError("Semantic extraction requires an Ontology on KnowledgeBase or Pipeline")

    out = (
        Enricher.for_document(capture.revision, capture.data)
        if capture is not None
        else Enricher(batch.source_instance, batch.revision_id)
    )
    if batch.parser_artifact is not None:
        out.describe_parser(batch.parser_artifact)

    # Replay structural items verbatim so no parser runs a second time.
    entities_by_id = {e.id: e for e in batch.entities}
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

    rejected_messages: list[str] = []
    declared_semantic: dict[str, str] = {}
    mention_counter = 0

    for passage in batch.passages:
        if isinstance(passage, NativePassage):
            p_input = PassageInput(
                text=passage.text,
                owner_id=passage.owner,
                metadata=passage.metadata.to_dict(),
                locator=passage.locator,
            )
        else:
            if capture is None:
                raise ValueError("Byte-backed passage extraction requires the original capture")
            quote = passage.span.extract(capture.data).decode(capture.revision.encoding)
            p_input = PassageInput(
                text=quote,
                owner_id=passage.owner,
                metadata=passage.metadata.to_dict(),
                span=passage.span,
                revision=capture.revision,
                original_bytes=capture.data,
            )

        ctx = None
        if pipeline.context == "structural":
            owner_entity = entities_by_id.get(passage.owner)
            ctx = {
                "owner": {
                    "id": passage.owner,
                    "label": owner_entity.label if owner_entity else None,
                    "key": owner_entity.key if owner_entity else None,
                    "metadata": owner_entity.metadata.to_dict() if owner_entity else {},
                },
                "passage_metadata": dict(p_input.metadata),
            }

        result: ExtractionResult = extract(
            p_input,
            active_ontology.schema,
            pipeline.extractor,
            context=ctx,
            on_schema_error=pipeline.on_schema_error,
            limits=pipeline.limits,
            ontology_release=active_ontology._release.version,
        )
        for code in result.diagnostics:
            out.note(code)
        rejected_messages.extend(result.rejected)

        local_to_uid: dict[str, str] = {}
        for item in result.entities:
            skey = semantic_entity_key(item.class_id, item.name)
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

    return out.finish(), tuple(rejected_messages)
