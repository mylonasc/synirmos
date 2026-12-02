"""Read-only parsing handle for agentic extraction.

A ``ParsingContext`` is the only way an extraction agent observes already
known state: the subject under analysis and previously exposed entities and
relations. It is read-only on purpose: agents propose entities and relations
through their returned proposals, never by mutating shared state.

``InMemoryParsingContext`` serves offline handles over caller-supplied views.
``ExposureParsingContext`` adapts one trusted
:class:`~synirmos.core.extraction.ExtractionSubject` plus caller-supplied
neutral records: every record must match a receipt in the operation's
exposure set (identity, version, and payload fingerprint), otherwise the
handle refuses to expose it. Views are display projections for prompts only;
grounding uses exact exposed IDs, never view text.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

from ...core.contracts import json_fingerprint
from ...core.extraction import ExtractionOperation
from ...core.graph import EntityRecord, RelationshipRecord
from ...core.models import FrozenModel, ensure_utc

__all__ = [
    "EntityView",
    "ExposureParsingContext",
    "InMemoryParsingContext",
    "ParsingContext",
    "RelationView",
    "TextMatch",
]


class EntityView(FrozenModel):
    entity_id: str
    kind: str
    name: str
    description: str = ""


class RelationView(FrozenModel):
    source_id: str
    target_id: str
    relation: str
    confidence: float = 1.0
    rationale: str = ""


class TextMatch(FrozenModel):
    """One case-insensitive subject match with exact offsets and adjacent text."""

    start: int
    end: int
    quote: str
    window: str


def _search_text(text: str, query: str, *, context_chars: int, limit: int) -> tuple[TextMatch, ...]:
    needle = query.strip()
    if not needle:
        return ()
    lowered = text.lower()
    needle_lower = needle.lower()
    matches: list[TextMatch] = []
    cursor = 0
    pad = max(0, context_chars)
    while len(matches) < max(0, limit):
        start = lowered.find(needle_lower, cursor)
        if start < 0:
            break
        end = start + len(needle)
        matches.append(
            TextMatch(
                start=start,
                end=end,
                quote=text[start:end],
                window=text[max(0, start - pad) : min(len(text), end + pad)],
            )
        )
        cursor = end
    return tuple(matches)


def _subject_excerpt(text: str, start: int, length: int) -> str:
    begin = max(0, min(start, len(text)))
    end = min(len(text), begin + max(0, length))
    return text[begin:end]


def _filter_relations(
    relations: Sequence[RelationView],
    *,
    source_id: str | None,
    target_id: str | None,
    predicate: str | None,
    limit: int,
) -> tuple[RelationView, ...]:
    matched = [
        relation
        for relation in relations
        if (source_id is None or relation.source_id == source_id)
        and (target_id is None or relation.target_id == target_id)
        and (predicate is None or relation.relation == predicate)
    ]
    return tuple(matched[: max(0, limit)])


@runtime_checkable
class ParsingContext(Protocol):
    """Bounded, horizon-filtered, read-only view over known state."""

    @property
    def subject_id(self) -> str: ...

    @property
    def subject_text(self) -> str: ...

    @property
    def info_horizon(self) -> datetime: ...

    def list_entities(self, *, limit: int = 50) -> tuple[EntityView, ...]: ...

    def search_entities(self, query: str, *, limit: int = 20) -> tuple[EntityView, ...]: ...

    def get_entity(self, entity_id: str) -> EntityView | None: ...

    def list_relations(
        self, entity_id: str | None = None, *, limit: int = 50
    ) -> tuple[RelationView, ...]: ...

    def find_relations(
        self,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        predicate: str | None = None,
        limit: int = 50,
    ) -> tuple[RelationView, ...]: ...

    def search_text(
        self, query: str, *, context_chars: int = 80, limit: int = 10
    ) -> tuple[TextMatch, ...]: ...

    def subject_excerpt(self, start: int, length: int) -> str: ...

    def neighbors(self, entity_id: str, relation: str | None = None) -> tuple[str, ...]: ...

    def snapshot_digest(self) -> str:
        """Hash the visible entity/relation identity set for cache keys."""
        ...


class InMemoryParsingContext:
    """Offline handle over fixed entity/relation tuples.

    The caller is responsible for horizon filtering: only pass entities
    and relations the decision at ``info_horizon`` is allowed to see.
    """

    def __init__(
        self,
        *,
        subject_id: str,
        subject_text: str = "",
        info_horizon: datetime,
        entities: Sequence[EntityView] = (),
        relations: Sequence[RelationView] = (),
    ) -> None:
        self._subject_id = subject_id
        self._subject_text = subject_text
        self._horizon = ensure_utc(info_horizon)
        self._entities = tuple(entities)
        self._relations = tuple(relations)
        self._by_id = {entity.entity_id: entity for entity in self._entities}

    @property
    def subject_id(self) -> str:
        return self._subject_id

    @property
    def subject_text(self) -> str:
        return self._subject_text

    @property
    def info_horizon(self) -> datetime:
        return self._horizon

    def list_entities(self, *, limit: int = 50) -> tuple[EntityView, ...]:
        return self._entities[: max(0, limit)]

    def search_entities(self, query: str, *, limit: int = 20) -> tuple[EntityView, ...]:
        needle = query.strip().lower()
        if not needle:
            return ()
        matched = [
            entity
            for entity in self._entities
            if needle in entity.name.lower()
            or needle in entity.description.lower()
            or needle in entity.entity_id.lower()
        ]
        return tuple(matched[: max(0, limit)])

    def get_entity(self, entity_id: str) -> EntityView | None:
        return self._by_id.get(entity_id)

    def list_relations(
        self, entity_id: str | None = None, *, limit: int = 50
    ) -> tuple[RelationView, ...]:
        if entity_id is None:
            return self._relations[: max(0, limit)]
        matched = [
            relation
            for relation in self._relations
            if relation.source_id == entity_id or relation.target_id == entity_id
        ]
        return tuple(matched[: max(0, limit)])

    def find_relations(
        self,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        predicate: str | None = None,
        limit: int = 50,
    ) -> tuple[RelationView, ...]:
        return _filter_relations(
            self._relations,
            source_id=source_id,
            target_id=target_id,
            predicate=predicate,
            limit=limit,
        )

    def search_text(
        self, query: str, *, context_chars: int = 80, limit: int = 10
    ) -> tuple[TextMatch, ...]:
        return _search_text(self._subject_text, query, context_chars=context_chars, limit=limit)

    def subject_excerpt(self, start: int, length: int) -> str:
        return _subject_excerpt(self._subject_text, start, length)

    def neighbors(self, entity_id: str, relation: str | None = None) -> tuple[str, ...]:
        found: list[str] = []
        for item in self._relations:
            if relation is not None and item.relation != relation:
                continue
            if item.source_id == entity_id and item.target_id not in found:
                found.append(item.target_id)
            elif item.target_id == entity_id and item.source_id not in found:
                found.append(item.source_id)
        return tuple(sorted(found)[:50])

    def snapshot_digest(self) -> str:
        material = "|".join(
            [
                self._subject_id,
                *[entity.entity_id for entity in sorted(self._entities, key=lambda e: e.entity_id)],
                *sorted(
                    f"{item.source_id}>{item.target_id}:{item.relation}" for item in self._relations
                ),
            ]
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _display_name(properties: object, fallback: str) -> str:
    values = properties.to_dict() if hasattr(properties, "to_dict") else {}
    name = values.get("name", fallback)
    return name if isinstance(name, str) and name else fallback


def _display_description(properties: object) -> str:
    values = properties.to_dict() if hasattr(properties, "to_dict") else {}
    description = values.get("description", "")
    return description if isinstance(description, str) else ""


class ExposureParsingContext:
    """Tool handle over one trusted subject plus exposure-validated records.

    The caller supplies the neutral records its runtime delivered; every record
    must match a receipt in ``subject``'s operation exposure (identity, version,
    and payload fingerprint) or construction fails. Records outside the exposure
    set are never visible to tools, and grounding decisions must use exact
    exposed IDs. Views project display text only (first label, ``name`` and
    ``description`` properties); neutral records carry no confidence scores.
    """

    def __init__(
        self,
        subject,
        exposure,
        entities: Sequence[EntityRecord] = (),
        relationships: Sequence[RelationshipRecord] = (),
    ) -> None:
        if isinstance(subject, ExtractionOperation):
            subject = subject.subject
        self._subject = subject
        self._exposure = exposure
        entity_receipts = {
            ref.record_id: ref for item in exposure.contexts for ref in item.entity_versions
        }
        relationship_receipts = {
            ref.record_id: ref for item in exposure.contexts for ref in item.relationship_versions
        }
        seen: set[str] = set()
        for record in entities:
            if record.entity_id in seen:
                raise ValueError(f"duplicate entity {record.entity_id!r} in handle")
            seen.add(record.entity_id)
            receipt = entity_receipts.get(record.entity_id)
            if receipt is None:
                raise ValueError(f"entity {record.entity_id!r} is not in the exposure set")
            self._check_receipt(record, receipt)
        seen.clear()
        for record in relationships:
            if record.relationship_id in seen:
                raise ValueError(f"duplicate relationship {record.relationship_id!r} in handle")
            seen.add(record.relationship_id)
            receipt = relationship_receipts.get(record.relationship_id)
            if receipt is None:
                raise ValueError(
                    f"relationship {record.relationship_id!r} is not in the exposure set"
                )
            self._check_receipt(record, receipt)
        self._entities = tuple(entities)
        self._relationships = tuple(relationships)
        self._by_id = {entity.entity_id: entity for entity in self._entities}

    @staticmethod
    def _check_receipt(record, receipt) -> None:
        if record.version_id != receipt.version_id:
            raise ValueError(
                f"exposed version mismatch for {receipt.record_id!r}: "
                f"handle holds {record.version_id!r}, exposure admits {receipt.version_id!r}"
            )
        actual = json_fingerprint(record.model_dump(mode="json"))
        if actual != receipt.payload_fingerprint:
            raise ValueError(f"exposed payload mismatch for {receipt.record_id!r}")

    @property
    def subject_id(self) -> str:
        return self._subject.subject_id

    @property
    def subject_text(self) -> str:
        return self._subject.text

    @property
    def info_horizon(self) -> datetime:
        return ensure_utc(self._exposure.scope.snapshot.point.info_horizon)

    def _views(self) -> tuple[EntityView, ...]:
        return tuple(
            EntityView(
                entity_id=entity.entity_id,
                kind=entity.labels[0] if entity.labels else "",
                name=_display_name(entity.properties, entity.entity_id),
                description=_display_description(entity.properties),
            )
            for entity in self._entities
        )

    def list_entities(self, *, limit: int = 50) -> tuple[EntityView, ...]:
        return self._views()[: max(0, limit)]

    def search_entities(self, query: str, *, limit: int = 20) -> tuple[EntityView, ...]:
        needle = query.strip().lower()
        if not needle:
            return ()
        matched = [
            entity
            for entity in self._views()
            if needle in entity.name.lower()
            or needle in entity.description.lower()
            or needle in entity.entity_id.lower()
        ]
        return tuple(matched[: max(0, limit)])

    def get_entity(self, entity_id: str) -> EntityView | None:
        entity = self._by_id.get(entity_id)
        if entity is None:
            return None
        return EntityView(
            entity_id=entity.entity_id,
            kind=entity.labels[0] if entity.labels else "",
            name=_display_name(entity.properties, entity.entity_id),
            description=_display_description(entity.properties),
        )

    def list_relations(
        self, entity_id: str | None = None, *, limit: int = 50
    ) -> tuple[RelationView, ...]:
        matched = [
            relation
            for relation in self._relation_views()
            if entity_id is None
            or relation.source_id == entity_id
            or relation.target_id == entity_id
        ]
        return tuple(matched[: max(0, limit)])

    def _relation_views(self) -> tuple[RelationView, ...]:
        return tuple(
            RelationView(
                source_id=item.source_id, target_id=item.target_id, relation=item.predicate_id
            )
            for item in self._relationships
        )

    def find_relations(
        self,
        *,
        source_id: str | None = None,
        target_id: str | None = None,
        predicate: str | None = None,
        limit: int = 50,
    ) -> tuple[RelationView, ...]:
        return _filter_relations(
            self._relation_views(),
            source_id=source_id,
            target_id=target_id,
            predicate=predicate,
            limit=limit,
        )

    def search_text(
        self, query: str, *, context_chars: int = 80, limit: int = 10
    ) -> tuple[TextMatch, ...]:
        return _search_text(self._subject.text, query, context_chars=context_chars, limit=limit)

    def subject_excerpt(self, start: int, length: int) -> str:
        return _subject_excerpt(self._subject.text, start, length)

    def neighbors(self, entity_id: str, relation: str | None = None) -> tuple[str, ...]:
        found: list[str] = []
        for item in self._relationships:
            if relation is not None and item.predicate_id != relation:
                continue
            if item.source_id == entity_id and item.target_id not in found:
                found.append(item.target_id)
            elif item.target_id == entity_id and item.source_id not in found:
                found.append(item.source_id)
        return tuple(sorted(found)[:50])

    def snapshot_digest(self) -> str:
        material = "|".join(
            [
                self._subject.fingerprint,
                self._exposure.fingerprint,
                *[entity.entity_id for entity in sorted(self._entities, key=lambda e: e.entity_id)],
                *sorted(
                    f"{item.source_id}>{item.target_id}:{item.predicate_id}"
                    for item in self._relationships
                ),
            ]
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()
