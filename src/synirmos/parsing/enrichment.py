"""Bounded, deterministic contributions from one captured source observation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from ..core.contracts import ArtifactSpec, NonBlank, contract_id, json_fingerprint
from ..core.documents import DocumentRevision, SourceSpan
from ..core.graph import Properties
from ..core.primitives import FrozenModel
from ..sources.text_document import CapturedDocument
from .ontology import native_class_label, native_predicate_label

SourceT = TypeVar("SourceT")


class Entity(FrozenModel):
    id: NonBlank
    label: NonBlank
    key: NonBlank
    evidence: SourceSpan | NonBlank
    metadata: Properties


class Relation(FrozenModel):
    id: NonBlank
    source: NonBlank
    predicate: NonBlank
    target: NonBlank
    evidence: SourceSpan | NonBlank
    metadata: Properties
    key: NonBlank | None = None


class Passage(FrozenModel):
    id: NonBlank
    owner: NonBlank
    span: SourceSpan
    metadata: Properties


class NativePassage(FrozenModel):
    """Parser-rendered text located by a native item, not offsets in a binary file."""

    id: NonBlank
    owner: NonBlank
    locator: NonBlank
    text: NonBlank
    metadata: Properties


@dataclass(frozen=True)
class Enrichment:
    source_instance: str
    revision_id: str
    entities: tuple[Entity, ...]
    relations: tuple[Relation, ...]
    passages: tuple[Passage | NativePassage, ...]
    diagnostics: tuple[str, ...]
    parser_artifact: ArtifactSpec | None = None


class Enricher:
    """Collect one batch. String evidence names a native record in this observation."""

    def __init__(
        self,
        source_instance: str,
        revision_id: str,
        *,
        max_items: int = 4096,
        max_bytes: int = 4 * 1024 * 1024,
    ):
        if any(type(limit) is not int or limit < 1 for limit in (max_items, max_bytes)):
            raise ValueError("Expected positive integer limits")
        self._scope = contract_id("observation", source_instance, revision_id)
        self._source = source_instance
        self._revision = revision_id
        self._remaining = max_items
        self._bytes = max_bytes
        self._entities: dict[str, Entity] = {}
        self._relations: dict[str, Relation] = {}
        self._passages: dict[str, Passage | NativePassage] = {}
        self._diagnostics: list[str] = []
        self._limit: str | None = None
        self._document: DocumentRevision | None = None
        self._data = b""
        self._parser_artifact: ArtifactSpec | None = None

    @classmethod
    def for_document(cls, revision: DocumentRevision, data: bytes, **limits):
        """Verify the input once; all spans refer to its original bytes."""
        if not isinstance(data, bytes):
            raise TypeError("Expected immutable original bytes")
        revision.content.verify(data)
        out = cls(revision.document.key.source_instance, revision.revision_id, **limits)
        out._document, out._data = revision, data
        return out

    def _check(self, evidence: SourceSpan | str) -> None:
        if isinstance(evidence, str):
            if not evidence.strip():
                raise ValueError("Expected a native evidence key")
            return
        if not isinstance(evidence, SourceSpan) or self._document is None:
            raise ValueError("Source spans require a captured document")
        if evidence.revision_id != self._revision or evidence.content != self._document.content:
            raise ValueError("Evidence belongs to another revision")
        if evidence.start == evidence.end:
            raise ValueError("Empty evidence span")
        self._data[evidence.start : evidence.end].decode(self._document.encoding)

    def _add(self, items, item) -> str:
        if item.id in items:
            if items[item.id] != item:
                raise ValueError(f"Conflicting contribution: {item.id}")
            return item.id
        size = len(item.model_dump_json().encode())
        if self._limit is None and (not self._remaining or size > self._bytes):
            self._limit = "item-limit" if not self._remaining else "byte-limit"
        if self._limit is not None:
            raise EnrichmentLimit("Limit reached; finish() returns the bounded prefix")
        items[item.id] = item
        self._remaining -= 1
        self._bytes -= size
        return item.id

    def entity(self, label: str, *, key: str, evidence: SourceSpan | str, metadata=None) -> str:
        self._check(evidence)
        resolved = native_class_label(label) if label.startswith("onto:") else label
        uid = contract_id("entity", self._source, resolved, key)
        return self._add(
            self._entities,
            Entity(
                id=uid,
                label=resolved,
                key=key,
                evidence=evidence,
                metadata=Properties({} if metadata is None else metadata),
            ),
        )

    def relate(
        self,
        source: str,
        predicate: str,
        target: str,
        *,
        evidence: SourceSpan | str,
        key: str | None = None,
        metadata=None,
    ) -> str:
        if source not in self._entities or target not in self._entities:
            raise ValueError("Declare both relation endpoints in this batch")
        self._check(evidence)
        resolved = native_predicate_label(predicate) if predicate.startswith("onto:") else predicate
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise ValueError("Relation key must be a nonblank string when provided")
        support = evidence if isinstance(evidence, str) else evidence.model_dump(mode="json")
        parts = [self._scope, source, resolved, target, json_fingerprint(support)]
        if key is not None:
            parts.append(key)
        uid = contract_id("relation", *parts)
        return self._add(
            self._relations,
            Relation(
                id=uid,
                source=source,
                predicate=resolved,
                target=target,
                evidence=evidence,
                metadata=Properties({} if metadata is None else metadata),
                key=key,
            ),
        )

    def passage(self, span: SourceSpan, *, owner: str, metadata=None) -> str:
        if not isinstance(span, SourceSpan):
            raise TypeError("Expected a source span")
        if owner not in self._entities:
            raise ValueError("Declare the passage owner in this batch")
        self._check(span)
        uid = contract_id("passage", self._scope, owner, str(span.start), str(span.end))
        return self._add(
            self._passages,
            Passage(
                id=uid,
                owner=owner,
                span=span,
                metadata=Properties({} if metadata is None else metadata),
            ),
        )

    def native_passage(self, text: str, *, owner: str, locator: str, metadata=None) -> str:
        """Emit rendered text with an observation-local block, table or cell locator."""
        if owner not in self._entities:
            raise ValueError("Declare the passage owner in this batch")
        uid = contract_id("native-passage", self._scope, owner, locator)
        return self._add(
            self._passages,
            NativePassage(
                id=uid,
                owner=owner,
                locator=locator,
                text=text,
                metadata=Properties({} if metadata is None else metadata),
            ),
        )

    def note(self, code: str) -> None:
        """Report incomplete coverage without treating it as capacity exhaustion."""
        if not isinstance(code, str) or not 0 < len(code) <= 80 or not code.strip():
            raise ValueError("Expected a short diagnostic code")
        if code not in self._diagnostics:
            if len(self._diagnostics) >= 32:
                raise ValueError("Too many diagnostic codes")
            self._diagnostics.append(code)

    def describe_parser(self, artifact: ArtifactSpec) -> None:
        """Record an adapter's default identity, unless its caller described the composition."""
        if self._parser_artifact is None:
            self._parser_artifact = ArtifactSpec.model_validate(artifact.model_dump(mode="json"))

    def finish(self) -> Enrichment:
        return Enrichment(
            self._source,
            self._revision,
            tuple(self._entities.values()),
            tuple(self._relations.values()),
            tuple(self._passages.values()),
            tuple(self._diagnostics) + ((self._limit,) if self._limit else ()),
            self._parser_artifact,
        )


class EnrichmentLimit(ValueError):
    """Stop producing items and report the incomplete batch."""


def parse_enriched(
    source: SourceT,
    parser: Callable[[SourceT, Enricher], None],
    *,
    source_instance: str | None = None,
    revision_id: str | None = None,
    parser_artifact: ArtifactSpec | None = None,
    **limits: int,
) -> Enrichment:
    """Call ``parser(source, out)`` once, without inspecting or buffering the input stream.

    Pass a stable source instance and observation ID for native inputs such as
    a Git comparison or an iterator over a bounded database snapshot. The caller
    owns acquisition, input limits and cleanup. Captured documents supply both
    identifiers and support checked original-byte spans. Output limits return a
    partial batch; parser errors propagate without retrying the input. Supply
    ``parser_artifact`` to describe a custom parser or a wrapped composition.
    """
    if isinstance(source, CapturedDocument):
        if source_instance is not None or revision_id is not None:
            raise ValueError("Captured documents already supply source and revision identity")
        out = Enricher.for_document(source.revision, source.data, **limits)
    else:
        if source_instance is None or revision_id is None:
            raise ValueError("Native sources require source_instance and revision_id")
        out = Enricher(source_instance, revision_id, **limits)
    if parser_artifact is not None:
        out.describe_parser(parser_artifact)
    try:
        if parser(source, out) is not None:
            raise TypeError("A joint parser must emit to out and return None")
    except EnrichmentLimit:
        if out._limit is None:
            raise
    return out.finish()
