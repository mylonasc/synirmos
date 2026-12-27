"""Simple ``extract(passage, schema, extractor, ...)`` adapter over existing proposers.

Generates ``ExtractionSubject``, ``ExtractionProfile``, ``ExposureSet`` and
``ExtractionLimits`` internally so callers can run either an existing
:class:`Extractor` port implementer (``CapitalizedMentionFake``,
``GlinerExtractor``, ``GlinerRelexExtractor``, ``JereExtractor``) or a plain
callable ``fn(passage, schema, context=None)`` without manual host ceremony.

Structural integrity and original-byte grounding are mandatory and always fail
closed. Schema violations follow ``on_schema_error`` (``"report"`` drops invalid
candidates into explicit diagnostics; ``"strict"`` raises before persistence).
Native-rendered passages are never passed into a byte-grounding check as
verified original bytes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from ..core.context import ExposureSet
from ..core.contracts import ArtifactSpec, SourceKey, canonical_json, json_fingerprint
from ..core.documents import ContentMismatchError, DocumentRevision, SourceSpan, TextDocument
from ..core.extraction import (
    ExtractionLimits,
    ExtractionOperation,
)
from ..core.graph import ApprovalStatus, ScopeGrant, ScopeRequest, SnapshotPin, Visibility
from ..core.ports.extraction import Extractor
from ..core.temporal import ReadPoint, RevisionTiming, ValidInterval
from ..parsing.ontology import (
    class_id_for_native,
    native_class_label,
    native_predicate_label,
    predicate_id_for_native,
)
from ..processing.ontology.vocabulary import OntologySlice
from ..sources.text_document import capture_text
from .profiles import profile_for_schema, propose_and_validate
from .schema import ExtractionSchema
from .subjects import subject_for_span

SchemaErrorPolicy = Literal["report", "strict"]
_DEFAULT_TIME = datetime(2026, 1, 1, tzinfo=UTC)


class ExtractionValidationError(ValueError):
    """Raised under ``on_schema_error='strict'`` when schema validation rejects items."""

    def __init__(self, message: str, *, rejected: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.rejected = rejected


@dataclass(frozen=True)
class PassageInput:
    """One passage handed to an extractor, byte-backed or parser-rendered."""

    text: str
    owner_id: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    span: SourceSpan | None = None
    locator: str | None = None
    revision: DocumentRevision | None = None
    original_bytes: bytes | None = None

    @property
    def byte_backed(self) -> bool:
        return (
            self.span is not None and self.revision is not None and self.original_bytes is not None
        )


@dataclass(frozen=True)
class ExtractedEntity:
    local_key: str
    name: str
    class_id: str
    label: str
    evidence: SourceSpan | str
    quote: str
    attributes: Mapping[str, Any] = field(default_factory=dict)
    reuse_entity_id: str | None = None
    source_id: str | None = None


@dataclass(frozen=True)
class ExtractedRelation:
    local_key: str
    subject_key: str
    predicate_id: str
    predicate: str
    object_key: str
    evidence: SourceSpan | str
    quote: str
    attributes: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExtractionResult:
    entities: tuple[ExtractedEntity, ...]
    relations: tuple[ExtractedRelation, ...]
    diagnostics: tuple[str, ...] = ()
    rejected: tuple[str, ...] = ()


def _default_spec(kind: str, extractor: object) -> ArtifactSpec:
    attr = f"{kind}_spec"
    found = getattr(extractor, attr, None)
    if isinstance(found, ArtifactSpec):
        return found
    impl = f"{type(extractor).__module__}:{type(extractor).__qualname__}"
    return ArtifactSpec(
        implementation=f"{impl}/{kind}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({"kind": kind, "implementation": impl}),
    )


def _normalize_passage(passage: PassageInput | str) -> PassageInput:
    if isinstance(passage, PassageInput):
        return passage
    if isinstance(passage, str):
        return PassageInput(text=passage, locator="inline:0")
    raise TypeError("extract expects a PassageInput or str")


def _build_operation(
    passage: PassageInput,
    schema: ExtractionSchema,
    extractor: Extractor,
    *,
    limits: ExtractionLimits,
    ontology_release: str,
    exposure: ExposureSet | None = None,
) -> tuple[ExtractionOperation, bytes, bool]:
    """Construct a pinned neutral ExtractionOperation without host boilerplate."""
    if passage.byte_backed:
        revision = passage.revision
        span = passage.span
        original = passage.original_bytes
        assert revision is not None and span is not None and original is not None
        source = revision.document.key.source_instance
        timing = revision.timing
        is_native = False
    else:
        # Native-rendered text (e.g. PDF section/table cell): synthesize a local render buffer
        # strictly for running the proposer; never persist its offsets as original bytes.
        # When prior-context exposure is pinned, align the synthetic buffer's source_instance
        # and timing with the exposure scope so ExtractionOperation validation admits it.
        if exposure is not None and exposure.scope.source_instances:
            native_source = exposure.scope.source_instances[0]
            pt = exposure.scope.snapshot.point
            native_at = min(pt.valid_time, pt.info_horizon)
        else:
            native_source = "local:native-render"
            native_at = _DEFAULT_TIME
        captured = capture_text(
            passage.text,
            document=TextDocument(
                key=SourceKey(
                    source_instance=native_source,
                    native_key=passage.locator or "rendered:0",
                )
            ),
            timing=RevisionTiming(
                valid=ValidInterval(start=native_at),
                observed_at=native_at,
                info_horizon=native_at,
            ),
        )
        revision = captured.revision
        span = SourceSpan(
            revision_id=revision.revision_id,
            content=revision.content,
            start=0,
            end=len(captured.data),
        )
        original = captured.data
        source = revision.document.key.source_instance
        timing = revision.timing
        is_native = True

    if exposure is not None:
        visibility = Visibility(
            source_instance=source,
            collection_ids=exposure.scope.collection_ids,
            approval=exposure.scope.approvals[0],
            timing=timing,
        )
        subject = subject_for_span(revision, span, passage.text, visibility)
        active_exposure = exposure
    else:
        collection = f"{source}:local"
        visibility = Visibility(
            source_instance=source,
            collection_ids=(collection,),
            approval=ApprovalStatus.PROPOSED,
            timing=timing,
        )
        subject = subject_for_span(revision, span, passage.text, visibility)
        point = ReadPoint(valid_time=timing.observed_at, info_horizon=timing.info_horizon)
        pin = SnapshotPin(
            database_id="local:extract",
            snapshot_id="s:local",
            provenance_fingerprint=json_fingerprint(
                {"source": source, "rev": revision.revision_id}
            ),
            graph_profile_fingerprint=json_fingerprint("local-extract-v1"),
            point=point,
            ontology_release=ontology_release,
        )
        scope = ScopeGrant(
            principal_id="local",
            authorization_fingerprint=json_fingerprint([source, "local-extract"]),
            snapshot=pin,
            collection_ids=(collection,),
            source_instances=(source,),
            approvals=(ApprovalStatus.PROPOSED,),
        ).restrict(ScopeRequest(point=point, approvals=(ApprovalStatus.PROPOSED,)))
        active_exposure = ExposureSet(scope=scope, contexts=())
    profile = profile_for_schema(
        schema,
        ontology_release=ontology_release,
        task=_default_spec("task", extractor),
        model=_default_spec("model", extractor),
        prompt=_default_spec("prompt", extractor),
        tools=_default_spec("tools", extractor),
        limits=limits,
        vocabulary_fingerprint=getattr(extractor, "vocabulary_fingerprint", None),
    )
    return (
        ExtractionOperation(
            subject=subject,
            profile=profile,
            exposure=active_exposure,
        ),
        original,
        is_native,
    )


def _locate_quote_span(passage: PassageInput, quote: str, raw_span: Any) -> SourceSpan | str:
    """Resolve and verify evidence for a callable extractor output."""
    if not passage.byte_backed:
        if quote and quote not in passage.text:
            raise ContentMismatchError(f"evidence quote not found in rendered passage: {quote!r}")
        return passage.locator or "rendered:0"

    assert (
        passage.span is not None
        and passage.revision is not None
        and passage.original_bytes is not None
    )
    encoding = passage.revision.encoding
    if raw_span is not None:
        if isinstance(raw_span, SourceSpan):
            span = raw_span
        elif (
            isinstance(raw_span, (tuple, list))
            and len(raw_span) == 2
            and all(type(x) is int for x in raw_span)
        ):
            start, end = raw_span
            span = SourceSpan(
                revision_id=passage.span.revision_id,
                content=passage.span.content,
                start=start,
                end=end,
            )
        else:
            raise ValueError("Expected SourceSpan or (start, end) integer byte pair")
        if span.start < passage.span.start or span.end > passage.span.end or span.start >= span.end:
            raise ContentMismatchError("evidence span falls outside the passage bytes")
        actual = span.extract(passage.original_bytes).decode(encoding)
        if quote and actual != quote:
            raise ContentMismatchError(
                f"evidence quote {quote!r} differs from original bytes {actual!r}"
            )
        return span

    if not quote:
        return passage.span
    index = passage.text.find(quote)
    if index < 0:
        raise ContentMismatchError(f"evidence quote not found in original passage: {quote!r}")
    byte_encoding = "utf-8" if encoding.lower() == "utf-8-sig" else encoding
    bom = (
        3
        if encoding.lower() == "utf-8-sig"
        and (passage.span.end - passage.span.start) == len(passage.text.encode("utf-8")) + 3
        else 0
    )
    start = passage.span.start + bom + len(passage.text[:index].encode(byte_encoding))
    end = start + len(quote.encode(byte_encoding))
    span = SourceSpan(
        revision_id=passage.span.revision_id,
        content=passage.span.content,
        start=start,
        end=end,
    )
    if span.extract(passage.original_bytes).decode(encoding) != quote:
        raise ContentMismatchError("resolved evidence quote differs from original bytes")
    return span


def _extract_via_port(
    passage: PassageInput,
    schema: ExtractionSchema,
    extractor: Extractor,
    *,
    on_schema_error: SchemaErrorPolicy,
    limits: ExtractionLimits,
    ontology_release: str,
    run_id: str,
    exposure: ExposureSet | None = None,
    vocabulary_slice: OntologySlice | None = None,
) -> ExtractionResult:
    active_extractor = extractor
    if vocabulary_slice is not None and callable(getattr(extractor, "with_vocabulary", None)):
        active_extractor = extractor.with_vocabulary(vocabulary_slice)  # type: ignore[attr-defined]
    operation, original, is_native = _build_operation(
        passage,
        schema,
        active_extractor,
        limits=limits,
        ontology_release=ontology_release,
        exposure=exposure,
    )
    valid, gaps = propose_and_validate(operation, active_extractor, schema, original, run_id=run_id)
    rejected = tuple(gap.message for gap in gaps)
    diagnostics = tuple(dict.fromkeys(gap.code for gap in gaps))
    if rejected and on_schema_error == "strict":
        raise ExtractionValidationError(
            f"Extraction rejected {len(rejected)} schema violation(s): {rejected[0]}",
            rejected=rejected,
        )

    native_locator = passage.locator or "rendered:0"
    entities: list[ExtractedEntity] = []
    for item in valid.entities:
        ev = item.evidence[0]
        entities.append(
            ExtractedEntity(
                local_key=item.local_key,
                name=item.name,
                class_id=item.class_id,
                label=native_class_label(item.class_id),
                evidence=native_locator if is_native else ev.span,
                quote=ev.quote,
                attributes=item.attributes.to_dict(),
                reuse_entity_id=item.reuse_entity_id,
            )
        )
    relations: list[ExtractedRelation] = []
    for rel in valid.relations:
        ev = rel.evidence[0]
        relations.append(
            ExtractedRelation(
                local_key=rel.local_key,
                subject_key=rel.subject_key,
                predicate_id=rel.predicate_id,
                predicate=native_predicate_label(rel.predicate_id),
                object_key=rel.object_key,
                evidence=native_locator if is_native else ev.span,
                quote=ev.quote,
                attributes=rel.attributes.to_dict(),
            )
        )
    return ExtractionResult(
        entities=tuple(entities),
        relations=tuple(relations),
        diagnostics=diagnostics,
        rejected=rejected,
    )


def _validate_callable_entities(
    raw_entities: tuple[Any, ...],
    passage: PassageInput,
    schema: ExtractionSchema,
) -> tuple[
    list[ExtractedEntity], dict[str, ExtractedEntity], dict[str, list[str]], set[str], list[str]
]:
    kept: list[ExtractedEntity] = []
    by_key: dict[str, ExtractedEntity] = {}
    by_name: dict[str, list[str]] = {}
    dropped: set[str] = set()
    rejected: list[str] = []

    for idx, item in enumerate(raw_entities):
        if not isinstance(item, Mapping):
            raise TypeError("Each extracted entity must be a mapping")
        name = str(item["name"]).strip()
        if not name:
            raise ValueError("Extracted entity name must be nonblank")
        local_key = str(item.get("local_key") or item.get("key") or f"e{idx}")
        if local_key in by_key or local_key in dropped:
            raise ValueError(f"Duplicate extracted entity key: {local_key!r}")
        raw_class = item.get("class_id") or item.get("label") or item.get("type")
        if not isinstance(raw_class, str) or not raw_class.strip():
            raise ValueError(f"Extracted entity {local_key!r} is missing class_id/label")
        quote = str(item.get("quote", name))
        # Mandatory byte grounding runs BEFORE schema checks and always fails closed.
        evidence = _locate_quote_span(passage, quote, item.get("span"))
        attrs = dict(item.get("attributes") or {})
        try:
            class_id = class_id_for_native(raw_class)
            schema.check_class(class_id)
            if attrs:
                from ..core.graph import Properties

                schema.check_attributes(Properties(attrs), owner=class_id)
        except ValueError as exc:
            dropped.add(local_key)
            by_name.setdefault(name, []).append(local_key)
            rejected.append(f"entity {local_key} excluded: {exc}")
            continue
        raw_reuse = item.get("reuse_entity_id")
        raw_source_id = item.get("source_id")
        entity = ExtractedEntity(
            local_key=local_key,
            name=name,
            class_id=class_id,
            label=native_class_label(class_id),
            evidence=evidence,
            quote=quote,
            attributes=attrs,
            reuse_entity_id=raw_reuse if isinstance(raw_reuse, str) and raw_reuse.strip() else None,
            source_id=raw_source_id
            if isinstance(raw_source_id, str) and raw_source_id.strip()
            else None,
        )
        kept.append(entity)
        by_key[local_key] = entity
        by_name.setdefault(name, []).append(local_key)
    return kept, by_key, by_name, dropped, rejected


def _resolve_callable_endpoint(
    ref: str,
    role: str,
    by_key: dict[str, ExtractedEntity],
    by_name: dict[str, list[str]],
    dropped: set[str],
) -> tuple[str | None, bool]:
    if ref in by_key:
        return ref, False
    if ref in dropped:
        return None, True
    matches = by_name.get(ref, ())
    if len(matches) == 1:
        target = matches[0]
        return (None, True) if target in dropped else (target, False)
    if len(matches) > 1:
        raise ValueError(f"Ambiguous relation {role} reference: {ref!r}")
    raise ValueError(f"Missing relation {role} endpoint: {ref!r}")


def _validate_callable_relations(
    raw_relations: tuple[Any, ...],
    passage: PassageInput,
    schema: ExtractionSchema,
    by_key: dict[str, ExtractedEntity],
    by_name: dict[str, list[str]],
    dropped: set[str],
) -> tuple[list[ExtractedRelation], list[str]]:
    kept: list[ExtractedRelation] = []
    rejected: list[str] = []
    for idx, item in enumerate(raw_relations):
        if not isinstance(item, Mapping):
            raise TypeError("Each extracted relation must be a mapping")
        local_key = str(item.get("local_key") or item.get("key") or f"r{idx}")
        subj_ref = str(item.get("subject_key") or item.get("subject") or "")
        obj_ref = str(item.get("object_key") or item.get("object") or "")
        raw_pred = item.get("predicate_id") or item.get("predicate")
        if not isinstance(raw_pred, str) or not raw_pred.strip():
            raise ValueError(f"Extracted relation {local_key!r} is missing predicate")
        subj_key, subj_dropped = _resolve_callable_endpoint(
            subj_ref, "subject", by_key, by_name, dropped
        )
        obj_key, obj_dropped = _resolve_callable_endpoint(
            obj_ref, "object", by_key, by_name, dropped
        )
        quote = str(item.get("quote", ""))
        evidence = _locate_quote_span(passage, quote, item.get("span"))
        if subj_dropped or obj_dropped:
            rejected.append(f"relation {local_key} excluded with its endpoint")
            continue
        assert subj_key is not None and obj_key is not None
        attrs = dict(item.get("attributes") or {})
        try:
            predicate_id = predicate_id_for_native(raw_pred)
            schema.check_predicate(
                predicate_id, by_key[subj_key].class_id, by_key[obj_key].class_id
            )
            if attrs:
                from ..core.graph import Properties

                schema.check_attributes(Properties(attrs), owner=predicate_id, relation=True)
        except ValueError as exc:
            rejected.append(f"relation {local_key} excluded: {exc}")
            continue
        kept.append(
            ExtractedRelation(
                local_key=local_key,
                subject_key=subj_key,
                predicate_id=predicate_id,
                predicate=native_predicate_label(predicate_id),
                object_key=obj_key,
                evidence=evidence,
                quote=quote or passage.text,
                attributes=attrs,
            )
        )
    return kept, rejected


def _extract_via_callable(
    passage: PassageInput,
    schema: ExtractionSchema,
    extractor: Callable[..., Any],
    *,
    context: Mapping[str, Any] | None,
    on_schema_error: SchemaErrorPolicy,
    limits: ExtractionLimits,
    vocabulary_slice: OntologySlice | None = None,
) -> ExtractionResult:
    proposer_schema = vocabulary_slice.sub_schema if vocabulary_slice is not None else schema
    raw = extractor(passage, proposer_schema, context)
    if not isinstance(raw, Mapping):
        raise TypeError("Callable extractor must return a mapping with 'entities'/'relations'")
    raw_entities = tuple(raw.get("entities", ()))
    raw_relations = tuple(raw.get("relations", ()))
    if len(raw_entities) > limits.max_entities:
        raise ValueError("Extractor output exceeds max_entities")
    if len(raw_relations) > limits.max_relations:
        raise ValueError("Extractor output exceeds max_relations")

    kept_entities, by_key, by_name, dropped, ent_rejected = _validate_callable_entities(
        raw_entities, passage, schema
    )
    kept_relations, rel_rejected = _validate_callable_relations(
        raw_relations, passage, schema, by_key, by_name, dropped
    )
    rejected = (*ent_rejected, *rel_rejected)
    diagnostics = ("extraction-schema-violation",) if rejected else ()
    if rejected and on_schema_error == "strict":
        raise ExtractionValidationError(
            f"Extraction rejected {len(rejected)} schema violation(s): {rejected[0]}",
            rejected=rejected,
        )
    return ExtractionResult(
        entities=tuple(kept_entities),
        relations=tuple(kept_relations),
        diagnostics=diagnostics,
        rejected=rejected,
    )


def extract(
    passage: PassageInput | str,
    schema: ExtractionSchema,
    extractor: Extractor | Callable[..., Any],
    *,
    context: Mapping[str, Any] | None = None,
    exposure: ExposureSet | None = None,
    on_schema_error: SchemaErrorPolicy = "report",
    limits: ExtractionLimits | None = None,
    ontology_release: str = "local-v1",
    run_id: str = "local",
    vocabulary_slice: OntologySlice | None = None,
) -> ExtractionResult:
    """Run an ``Extractor`` port or simple callable against one passage and schema."""
    if on_schema_error not in {"report", "strict"}:
        raise ValueError("on_schema_error must be 'report' or 'strict'")
    normalized = _normalize_passage(passage)
    active_limits = limits if limits is not None else ExtractionLimits()
    if isinstance(extractor, Extractor):
        return _extract_via_port(
            normalized,
            schema,
            extractor,
            on_schema_error=on_schema_error,
            limits=active_limits,
            ontology_release=ontology_release,
            run_id=run_id,
            exposure=exposure,
            vocabulary_slice=vocabulary_slice,
        )
    if callable(extractor):
        return _extract_via_callable(
            normalized,
            schema,
            extractor,
            context=context,
            on_schema_error=on_schema_error,
            limits=active_limits,
            vocabulary_slice=vocabulary_slice,
        )
    raise TypeError("extractor must implement Extractor.propose or be callable")


def semantic_entity_key(class_id: str, name: str) -> str:
    """Stable local key for an extracted candidate within one source instance."""
    return canonical_json(["extracted", class_id, name])
