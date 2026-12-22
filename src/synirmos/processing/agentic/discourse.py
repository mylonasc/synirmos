"""Bounded rolling discourse context for one capture at one information horizon.

Chunk-level extraction stays single-subject: one ``ExtractionOperation`` per
chunk. A *rolling discourse window* is the only way earlier results may
influence a later proposal: the host selects already-published entity and
relationship records from the same capture, and the window is fixed by
(capture ID, information horizon, explicit bounds). It never grows past its
caps, refuses records whose capture clock is later than the window horizon,
and its identity is part of the extractor cache key, so changing the rolling
state changes the attempt — stale cross-capture or post-horizon state can
never leak into a proposal. The window holds read records only; it mints no
IDs and approves nothing.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
from typing import Self

from pydantic import Field, field_validator, model_validator

from ...core.context import EvidenceRecord
from ...core.contracts import ContractModel, NonBlank, canonical_json, contract_id, json_fingerprint
from ...core.extraction import ExtractionOperation
from ...core.graph import ApprovalStatus, EntityRecord, RelationshipRecord
from ...core.models import ensure_utc


class DiscourseLimits(ContractModel, revalidate_instances="always"):
    """Hard caps on rolling state; window eviction is deterministic (oldest first)."""

    max_entities: int = Field(default=16, ge=0, le=256)
    max_relationships: int = Field(default=24, ge=0, le=512)
    max_context_bytes: int = Field(default=16_000, ge=512, le=262_144)


def _payload_bytes(item) -> int:
    """Actual canonical serialized size, not a fixed-length digest."""
    return len(canonical_json(item.model_dump(mode="json")))


def _check_record(record, kind: str, horizon: datetime) -> None:
    if record.visibility.approval is not ApprovalStatus.APPROVED:
        raise ValueError(f"discourse {kind} is not an approved record")
    if record.visibility.available_at > horizon:
        raise ValueError(f"discourse {kind} is knowable only after the window horizon")


class DiscourseWindow(ContractModel, revalidate_instances="always"):
    """One immutable bounded snapshot; insertion order (recency) is part of identity."""

    capture_id: NonBlank
    info_horizon: datetime
    entities: tuple[EntityRecord, ...] = ()
    relationships: tuple[RelationshipRecord, ...] = ()
    evidence: tuple[EvidenceRecord, ...] = ()
    limits: DiscourseLimits = DiscourseLimits()

    @field_validator("info_horizon")
    @classmethod
    def horizon_utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @model_validator(mode="after")
    def validate_snapshot(self) -> Self:
        self.check_within_limits()
        for kind, records in (
            ("entity", self.entities),
            ("relationship", self.relationships),
            ("evidence", self.evidence),
        ):
            seen = set()
            for record in records:
                _check_record(record, kind, self.info_horizon)
                key = getattr(record, f"{kind}_id")
                if key in seen:
                    raise ValueError(f"duplicate discourse {kind} ID")
                seen.add(key)
        return self

    def verify_for(self, operation: ExtractionOperation) -> None:
        """Bind a selected window to this subject and trusted delivery receipts."""
        subject = operation.subject
        if self.capture_id != subject.revision.revision_id:
            raise ValueError("discourse capture differs from subject revision")
        exposure = operation.exposure
        if self.info_horizon > exposure.scope.snapshot.point.info_horizon:
            raise ValueError("discourse horizon exceeds operation scope")
        delivered = {
            ref.record_id: ref for ctx in exposure.contexts for ref in ctx.evidence_versions
        }
        required = set()
        for record in (*self.entities, *self.relationships):
            if not record.evidence_ids:
                raise ValueError("discourse records require capture evidence")
            required.update(record.evidence_ids)
        if required != {item.evidence_id for item in self.evidence}:
            raise ValueError("discourse requires exactly the cited capture evidence")
        for item in self.evidence:
            ref = delivered.get(item.evidence_id)
            if (
                ref is None
                or ref.version_id != item.version_id
                or ref.payload_fingerprint != json_fingerprint(item.model_dump(mode="json"))
            ):
                raise ValueError("discourse evidence does not match exposure")
            span = item.span
            if (
                span is None
                or span.revision_id != self.capture_id
                or span.content != subject.revision.content
                or span.end > subject.span.start
                or span.start == span.end
                or item.visibility.source_instance != subject.visibility.source_instance
            ):
                raise ValueError("discourse evidence must precede the subject in the same capture")

    @property
    def fingerprint(self) -> str:
        return json_fingerprint(
            {
                "capture_id": self.capture_id,
                "info_horizon": self.info_horizon.isoformat(),
                "entities": [item.model_dump(mode="json") for item in self.entities],
                "relationships": [item.model_dump(mode="json") for item in self.relationships],
                "evidence": [item.model_dump(mode="json") for item in self.evidence],
            }
        )

    @property
    def context_id(self) -> str:
        return contract_id("discourse-window-v2", self.capture_id, self.fingerprint)

    def context_bytes(self) -> int:
        return sum(
            _payload_bytes(item) for item in (*self.entities, *self.relationships, *self.evidence)
        )

    def check_within_limits(self) -> None:
        if len(self.entities) > self.limits.max_entities:
            raise ValueError("discourse window exceeds its entity cap")
        if len(self.relationships) > self.limits.max_relationships:
            raise ValueError("discourse window exceeds its relationship cap")
        if self.context_bytes() > self.limits.max_context_bytes:
            raise ValueError("discourse window exceeds its context byte budget")


class RollingDiscourse:
    """Host-side rolling selector: admits same-capture records up to the window horizon."""

    def __init__(
        self,
        *,
        capture_id: str,
        info_horizon: datetime,
        limits: DiscourseLimits | None = None,
    ) -> None:
        if not capture_id.strip():
            raise ValueError("discourse requires a nonblank capture ID")
        self._capture_id = capture_id
        self._info_horizon = ensure_utc(info_horizon)
        self._limits = DiscourseLimits.model_validate(limits or {})
        self._entities: OrderedDict[str, tuple[EntityRecord, int]] = OrderedDict()
        self._relationships: OrderedDict[str, tuple[RelationshipRecord, int]] = OrderedDict()
        self._entity_bytes = self._relationship_bytes = 0

    @property
    def capture_id(self) -> str:
        return self._capture_id

    @property
    def info_horizon(self) -> datetime:
        return self._info_horizon

    def add_entity(self, record: EntityRecord) -> None:
        self._entity_bytes, evicted = self._admit(
            self._entities,
            self._entity_bytes,
            self._relationship_bytes,
            record,
            self._limits.max_entities,
            "entity",
        )
        if evicted:
            evicted_ids = set(evicted)
            orphans = [
                rel_id
                for rel_id, (rel, _) in self._relationships.items()
                if rel.source_id in evicted_ids or rel.target_id in evicted_ids
            ]
            for rel_id in orphans:
                _, removed_size = self._relationships.pop(rel_id)
                self._relationship_bytes -= removed_size

    def add_relationship(self, record: RelationshipRecord) -> None:
        self._relationship_bytes, _ = self._admit(
            self._relationships,
            self._relationship_bytes,
            self._entity_bytes,
            record,
            self._limits.max_relationships,
            "relationship",
        )

    def window(self, *, evidence: tuple[EvidenceRecord, ...] = ()) -> DiscourseWindow:
        entities = OrderedDict(self._entities)
        relationships = OrderedDict(self._relationships)
        entity_bytes = self._entity_bytes
        relationship_bytes = self._relationship_bytes
        ev_items: list[tuple[EvidenceRecord, int]] = []
        seen_ev: set[str] = set()
        for item in evidence:
            _check_record(item, "evidence", self._info_horizon)
            if item.evidence_id in seen_ev:
                raise ValueError("duplicate discourse evidence ID")
            seen_ev.add(item.evidence_id)
            ev_items.append((item, _payload_bytes(item)))
        evidence_bytes = sum(size for _, size in ev_items)
        dropped_cited: set[str] = set()
        while (
            entity_bytes + relationship_bytes + evidence_bytes > self._limits.max_context_bytes
            and (relationships or entities)
        ):
            if relationships:
                _, (rel, rel_size) = relationships.popitem(last=False)
                relationship_bytes -= rel_size
                dropped_cited.update(rel.evidence_ids)
            else:
                evicted_id, (ent, ent_size) = entities.popitem(last=False)
                entity_bytes -= ent_size
                dropped_cited.update(ent.evidence_ids)
                orphans = [
                    rel_id
                    for rel_id, (rel, _) in relationships.items()
                    if rel.source_id == evicted_id or rel.target_id == evicted_id
                ]
                for rel_id in orphans:
                    rel, rel_size = relationships.pop(rel_id)
                    relationship_bytes -= rel_size
                    dropped_cited.update(rel.evidence_ids)
            if dropped_cited and ev_items:
                still_cited = {
                    ev_id
                    for rec, _ in (*entities.values(), *relationships.values())
                    for ev_id in rec.evidence_ids
                }
                prunable = dropped_cited - still_cited
                if prunable:
                    ev_items = [(it, sz) for it, sz in ev_items if it.evidence_id not in prunable]
                    evidence_bytes = sum(sz for _, sz in ev_items)
        return DiscourseWindow(
            capture_id=self._capture_id,
            info_horizon=self._info_horizon,
            entities=tuple(item for item, _ in entities.values()),
            relationships=tuple(item for item, _ in relationships.values()),
            limits=self._limits,
            evidence=tuple(item for item, _ in ev_items),
        )

    def _admit(
        self, slot: OrderedDict, used: int, reserved: int, record, cap: int, kind: str
    ) -> tuple[int, list[str]]:
        """Evict only within the incoming slot, after ruling out failed admission."""
        _check_record(record, kind, self._info_horizon)
        key = getattr(record, f"{kind}_id")
        if key in slot:
            return used, []
        if not cap:
            raise ValueError(f"discourse {kind} cap cannot admit any record")
        size = _payload_bytes(record)
        available = self._limits.max_context_bytes - reserved
        if size > available:
            raise ValueError(f"discourse {kind} does not fit the context byte budget")
        evicted: list[str] = []
        while len(slot) >= cap or used + size > available:
            evicted_key, (_, removed) = slot.popitem(last=False)
            used -= removed
            evicted.append(evicted_key)
        slot[key] = record, size
        return used + size, evicted
