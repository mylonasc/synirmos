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

import json
from datetime import datetime

from pydantic import Field, field_validator

from ...core.contracts import ContractModel, NonBlank, contract_id, json_fingerprint
from ...core.graph import ApprovalStatus, EntityRecord, RelationshipRecord
from ...core.models import ensure_utc


class DiscourseLimits(ContractModel):
    """Hard caps on rolling state; window eviction is deterministic (oldest first)."""

    max_entities: int = Field(default=16, ge=0, le=256)
    max_relationships: int = Field(default=24, ge=0, le=512)
    max_context_bytes: int = Field(default=16_000, ge=512, le=262_144)


def _payload_bytes(item) -> int:
    """Actual serialized size, not a fixed-length digest."""
    return len(json.dumps(item.model_dump(mode="json"), sort_keys=True).encode("utf-8"))


class DiscourseWindow(ContractModel):
    """One immutable bounded snapshot; insertion order (recency) is part of identity."""

    capture_id: NonBlank
    info_horizon: datetime
    entities: tuple[EntityRecord, ...] = ()
    relationships: tuple[RelationshipRecord, ...] = ()
    limits: DiscourseLimits = DiscourseLimits()

    @field_validator("info_horizon")
    @classmethod
    def horizon_utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @property
    def fingerprint(self) -> str:
        return json_fingerprint(
            {
                "capture_id": self.capture_id,
                "info_horizon": self.info_horizon.isoformat(),
                "entities": [item.model_dump(mode="json") for item in self.entities],
                "relationships": [item.model_dump(mode="json") for item in self.relationships],
            }
        )

    @property
    def context_id(self) -> str:
        return contract_id("discourse-window-v1", self.capture_id, self.fingerprint)

    def context_bytes(self) -> int:
        return sum(_payload_bytes(item) for item in (*self.entities, *self.relationships))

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
        self._limits = limits or DiscourseLimits()
        self._entities: list[EntityRecord] = []
        self._relationships: list[RelationshipRecord] = []

    @property
    def capture_id(self) -> str:
        return self._capture_id

    @property
    def info_horizon(self) -> datetime:
        return self._info_horizon

    def add_entity(self, record: EntityRecord) -> None:
        self._admit(
            self._entities, self._relationships, record, self._limits.max_entities, "entity"
        )

    def add_relationship(self, record: RelationshipRecord) -> None:
        self._admit(
            self._relationships,
            self._entities,
            record,
            self._limits.max_relationships,
            "relationship",
        )

    def window(self) -> DiscourseWindow:
        window = DiscourseWindow(
            capture_id=self._capture_id,
            info_horizon=self._info_horizon,
            entities=tuple(self._entities),
            relationships=tuple(self._relationships),
            limits=self._limits,
        )
        window.check_within_limits()
        return window

    def _admit(self, slot: list, other: list, record, cap: int, kind: str) -> None:
        """Admit newest-last; the byte budget is shared across both slots."""
        self._check_horizon(record, kind)
        identity = "entity_id" if kind == "entity" else "relationship_id"
        if any(getattr(existing, identity) == getattr(record, identity) for existing in slot):
            return
        candidate = [*slot, record][-cap:] if cap else []
        if not candidate:
            raise ValueError(f"discourse {kind} cap cannot admit any record")
        reserved = self._bytes_of(other)
        while (
            len(candidate) > 1
            and reserved + self._bytes_of(candidate) > self._limits.max_context_bytes
        ):
            candidate = candidate[1:]
        if reserved + self._bytes_of(candidate) > self._limits.max_context_bytes:
            raise ValueError(f"discourse {kind} does not fit the context byte budget")
        slot[:] = candidate

    def _check_horizon(self, record, kind: str) -> None:
        timing = record.visibility.timing
        if record.visibility.approval is not ApprovalStatus.APPROVED:
            raise ValueError(f"discourse {kind} is not an approved record")
        if timing.info_horizon > self._info_horizon:
            raise ValueError(f"discourse {kind} is knowable only after the window horizon")

    def _bytes_of(self, records: list) -> int:
        return sum(_payload_bytes(item) for item in records)
