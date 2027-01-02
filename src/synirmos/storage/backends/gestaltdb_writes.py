"""Bounded neutral publication using GestaltDB history and one LMDB transaction.

The owner supplies lifetime; this adapter neither opens/closes a handle nor owns
an external journal. Audit payloads (including retractions) live in authenticated
native commit metadata. No parallel temporal engine or idempotence database.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Self

from gestaltdb.graphdb import Edge, GraphDB, Node
from gestaltdb.horizons import resolve_horizons_input
from gestaltdb.versioning import (
    EdgeVersion,
    EdgeVersionWrite,
    NodeVersion,
    NodeVersionWrite,
    VersionOperation,
    normalize_temporal_interval,
)
from pydantic import StrictBool

from ...core.contracts import ContractModel, NonBlank, canonical_json, content_digest
from ...core.graph import (
    EntityWrite,
    GraphProfile,
    GraphWriteBatch,
    RelationshipWrite,
    WriteContext,
    WriteHistoryLimits,
    WriteLimits,
    WriteOperation,
)
from ...core.ports.graph import WriteReceipt
from ..batches import BatchBudget
from ..errors import GraphError, IndexNotReadyError
from ..profiles import require_capabilities, validate_record

if TYPE_CHECKING:
    from .gestaltdb import GestaltGraphStore

FORMAT = "synirmos-neutral-graph-v1"
CAPABILITIES = ("temporal", "transaction", "atomic_history_current", "indexes", "json_properties")
Version = NodeVersion | EdgeVersion


class WriteConflictError(GraphError):
    """A retry key or retained/current payload conflicts with the proposed write."""


class WriteLimitError(GraphError):
    """Application payload/history admission exceeds a caller or writer-owned cap."""


def native_version_id(version_key: str) -> str:
    """Global retry-key UUID: kind, payload and incidental run cannot hide conflicts."""
    return str(
        uuid.uuid5(uuid.NAMESPACE_URL, canonical_json({"format": FORMAT, "key": version_key}))
    )


class StoredWrite(ContractModel):
    """Exact first-publication audit; comparison alone excludes incidental run ID."""

    context: WriteContext
    write: EntityWrite | RelationshipWrite
    # Absent only in pre-horizon audits. New writes always opt in at admission.
    knowledge_stamped: StrictBool = False
    # Derived at publication from the canonical entity projection this audit
    # authorizes; readers compare digests instead of rebuilding and
    # re-serializing both sides. Absent only in pre-digest audits, which keep
    # the rebuild comparison. Excluded from semantic identity: it is a pure
    # function of the write, so it can never split or merge a logical identity.
    entity_digest: NonBlank | None = None

    @classmethod
    def stamped(
        cls,
        *,
        context: WriteContext,
        write: EntityWrite | RelationshipWrite,
        knowledge_stamped: bool,
    ) -> Self:
        """One publication audit with its projection digest computed once, at write time."""

        audit = cls(context=context, write=write, knowledge_stamped=knowledge_stamped)
        return audit.model_copy(update={"entity_digest": _projection_digest(audit)})

    @property
    def semantic_json(self) -> str:
        return canonical_json(
            self.model_dump(
                mode="json",
                exclude={"context": {"run_id"}, "knowledge_stamped": True, "entity_digest": True},
            )
        )

    @property
    def kind(self) -> str:
        return "node" if isinstance(self.write, EntityWrite) else "edge"

    @property
    def logical_id(self) -> str:
        return (
            self.write.entity_id
            if isinstance(self.write, EntityWrite)
            else self.write.relationship_id
        )

    @cached_property
    def version_id(self) -> str:
        return native_version_id(self.write.intent.version_key)

    def entity(self, *, tombstone: bool = False) -> Node | Edge:
        write = self.write
        timing = write.visibility.timing
        properties = {} if tombstone else write.properties.to_dict()
        properties.update(
            prov_format=FORMAT,
            prov_run_id=self.context.run_id,
            prov_operation_id=self.context.operation_id,
            prov_profile_fingerprint=self.context.profile_fingerprint,
            prov_mapping=self.context.mapping.model_dump(mode="json"),
            prov_ontology_release=self.context.ontology_release,
            prov_visibility=write.visibility.model_dump(mode="json"),
            prov_info_horizon=timing.info_horizon.isoformat(),
            prov_evidence_ids=list(write.evidence_ids),
            prov_version_id=self.version_id,
            prov_operation=write.intent.operation.value,
        )
        if isinstance(write, EntityWrite):
            return Node(
                self.logical_id, labels=() if tombstone else write.labels, properties=properties
            )
        return Edge(
            self.logical_id,
            write.source_id,
            write.target_id,
            {**properties, "type": write.predicate_id},
        )

    def native(self) -> NodeVersionWrite | EdgeVersionWrite:
        return self._native(None)

    def _native(self, projection: Node | Edge | None) -> NodeVersionWrite | EdgeVersionWrite:
        write = self.write
        timing = write.visibility.timing
        valid = (timing.valid.start, timing.valid.end)
        knowledge_time = write.visibility.available_at if self.knowledge_stamped else None
        factory = NodeVersionWrite if isinstance(write, EntityWrite) else EdgeVersionWrite
        if write.intent.operation == WriteOperation.RETRACT:
            return factory.retraction(
                self.logical_id,
                valid=valid,
                version_id=self.version_id,
                supersedes_version_id=write.intent.supersedes_version_id,
                reason=None if write.intent.review is None else write.intent.review.rationale,
                knowledge_time=knowledge_time,
            )
        entity = self.entity() if projection is None else projection
        if write.intent.operation == WriteOperation.CORRECT:
            return factory.correction(
                entity,
                supersedes_version_id=write.intent.supersedes_version_id,
                valid=valid,
                version_id=self.version_id,
                knowledge_time=knowledge_time,
            )
        return factory.assertion(
            entity, valid, version_id=self.version_id, knowledge_time=knowledge_time
        )


def _entity_json(entity: Node | Edge | None) -> str:
    if entity is None:
        return "null"
    value = {"id": entity.get_id, "properties": entity.properties}
    if isinstance(entity, Node):
        value["labels"] = list(entity.labels)
    else:
        value.update(source=entity.source, target=entity.target)
    return canonical_json(value)


_NULL_ENTITY_DIGEST = content_digest(b"null")


def _projection_digest(audit: StoredWrite) -> str:
    """Digest of the full current projection this audit authorizes (never a tombstone)."""

    return content_digest(_entity_json(audit.entity()).encode("utf-8"))


def _projection_matches(audit: StoredWrite, actual: Node | Edge | None) -> bool:
    """Whether the stored projection equals what this audit authorizes, failing closed.

    With a publication-time digest the check is the hash of the stored
    projection against the authorized digest — the retraction digest is the
    digest of the null projection. Pre-digest audits rebuild the expected
    entity and compare canonical JSON exactly as before, so old stores keep
    identical evidence.
    """

    if audit.entity_digest is None:
        retract = audit.write.intent.operation == WriteOperation.RETRACT
        return _entity_json(actual) == _entity_json(None if retract else audit.entity())
    retract = audit.write.intent.operation == WriteOperation.RETRACT
    authorized = _NULL_ENTITY_DIGEST if retract else audit.entity_digest
    return content_digest(_entity_json(actual).encode("utf-8")) == authorized


_NATIVE_OPERATION = {
    WriteOperation.ASSERT: VersionOperation.ASSERT,
    WriteOperation.CORRECT: VersionOperation.CORRECT,
    WriteOperation.RETRACT: VersionOperation.RETRACT,
}


def _verify_version(audit: StoredWrite, version: Version) -> None:
    write = audit.write
    op = write.intent.operation
    expected_type = NodeVersion if audit.kind == "node" else EdgeVersion
    actual = version.node if isinstance(version, NodeVersion) else version.edge
    timing = write.visibility.timing
    expected_valid = normalize_temporal_interval((timing.valid.start, timing.valid.end))
    expected_horizons = (
        resolve_horizons_input(horizons=None, knowledge_time=write.visibility.available_at)
        if audit.knowledge_stamped
        else {}
    )
    expected_supersedes = (
        None if op == WriteOperation.ASSERT else write.intent.supersedes_version_id
    )
    expected_reason = (
        None
        if op != WriteOperation.RETRACT or write.intent.review is None
        else write.intent.review.rationale
    )
    if (
        not isinstance(version, expected_type)
        or version.version_id != audit.version_id
        or version.logical_id != audit.logical_id
        or version.operation != _NATIVE_OPERATION[op]
        or version.valid != expected_valid
        or version.horizons != (expected_horizons or {})
        or version.supersedes_version_id != expected_supersedes
        or version.reason != expected_reason
        or not _projection_matches(audit, actual)
    ):
        raise WriteConflictError("Native version and its neutral audit payload disagree")


@dataclass
class _Admission:
    """One transaction's bounded native-history admission and decode reuse."""

    db: GraphDB
    limits: WriteHistoryLimits
    audits: dict[str, StoredWrite] = field(default_factory=dict)
    commits: dict[int, Mapping] = field(default_factory=dict)
    destinations: dict[tuple[str, str], StoredWrite | None] = field(default_factory=dict)
    destination_versions: dict[tuple[str, str], list[Version]] = field(default_factory=dict)
    payload_bytes: int = 0
    horizon: int = field(init=False)

    def __post_init__(self) -> None:
        self.horizon = self.db.temporal.sequence()[0]

    def audit(self, version: Version) -> StoredWrite:
        if version.version_id in self.audits:
            return self.audits[version.version_id]
        if len(self.audits) >= self.limits.max_versions:
            raise WriteLimitError("Write admission exceeds max history versions")
        if version.commit_id not in self.commits:
            metadata = self.db.temporal.get_temporal_commit_metadata(version.commit_id)
            if metadata is None:
                raise WriteConflictError("Missing native commit for retained version")
            self.commits[version.commit_id] = metadata
        section = self.commits[version.commit_id].get("synirmos_graph")
        if not isinstance(section, Mapping) or section.get("format") != FORMAT:
            raise WriteConflictError(
                "Unsupported existing graph format; explicit migration required"
            )
        intents = section.get("intents")
        raw = intents.get(version.version_id) if isinstance(intents, Mapping) else None
        if not isinstance(raw, str):
            raise WriteConflictError("Missing neutral audit payload")
        self.payload_bytes += len(raw.encode("utf-8"))
        if self.payload_bytes > self.limits.max_payload_bytes:
            raise WriteLimitError("Write admission exceeds max history payload bytes")
        try:
            audit = StoredWrite.model_validate_json(raw)
        except ValueError as exc:
            raise WriteConflictError("Invalid neutral audit payload") from exc
        _verify_version(audit, version)
        self.audits[version.version_id] = audit
        return audit

    def _verify_destination_projection(
        self, kind: str, logical_id: str, latest: StoredWrite | None, history: list[Version]
    ) -> StoredWrite | None:
        current = self.db.get_node(logical_id) if kind == "node" else self.db.get_edge(logical_id)
        retract = latest is not None and latest.write.intent.operation == WriteOperation.RETRACT
        if latest is None or (retract and kind == "edge"):
            expected_projection = current is None
        elif not retract and latest.entity_digest is not None:
            expected_projection = (
                content_digest(_entity_json(current).encode("utf-8")) == latest.entity_digest
            )
        else:
            # Tombstoned nodes and pre-digest history keep the rebuild comparison.
            expected_projection = _entity_json(current) == _entity_json(
                latest.entity(tombstone=retract)
            )
        if not expected_projection:
            raise WriteConflictError(
                "Current projection differs from authenticated destination history"
            )
        key = (kind, logical_id)
        self.destinations[key] = latest
        self.destination_versions[key] = history
        return latest

    def prefetch_destinations(
        self, node_ids: Iterable[str] = (), edge_ids: Iterable[str] = ()
    ) -> None:
        """Load and authenticate destination histories in one batch per entity kind."""
        for kind, raw_ids in (("node", node_ids), ("edge", edge_ids)):
            missing = list(
                dict.fromkeys(lid for lid in raw_ids if (kind, lid) not in self.destinations)
            )
            if not missing:
                continue
            latest_by_id: dict[str, StoredWrite | None] = {lid: None for lid in missing}
            history_by_id: dict[str, list[Version]] = {lid: [] for lid in missing}
            if self.horizon > 0:
                stream = (
                    self.db.temporal.iter_node_versions_batch(missing)
                    if kind == "node"
                    else self.db.temporal.iter_edge_versions_batch(missing)
                )
                # Conservative: authority must cover all retained destination versions.
                # Streaming in ascending (commit_id, commit_ordinal) order preserves
                # per-id version order and enforces WriteHistoryLimits incrementally.
                for logical_id, version in stream:
                    latest_by_id[logical_id] = self.audit(version)
                    history_by_id[logical_id].append(version)
            for logical_id in missing:
                self._verify_destination_projection(
                    kind, logical_id, latest_by_id[logical_id], history_by_id[logical_id]
                )

    def destination(self, kind: str, logical_id: str) -> StoredWrite | None:
        key = (kind, logical_id)
        if key not in self.destinations:
            if kind == "node":
                self.prefetch_destinations(node_ids=(logical_id,))
            else:
                self.prefetch_destinations(edge_ids=(logical_id,))
        return self.destinations[key]


@dataclass(frozen=True, slots=True)
class _PreparedWrite:
    """Owned by one writer call. Never cache mutable native entities on an audit."""

    audit: StoredWrite
    projection: Node | Edge
    audit_json: str
    payload_bytes: int

    @classmethod
    def prepare(cls, db: GraphDB, audit: StoredWrite) -> Self:
        retract = audit.write.intent.operation == WriteOperation.RETRACT
        entity = audit.entity(tombstone=retract)
        serialize = db.serialize_node_value if audit.kind == "node" else db.serialize_edge_value
        return cls(
            audit, entity, audit.model_dump_json(), len(serialize(entity)) * (1 if retract else 2)
        )

    def encoded_bytes(self) -> int:
        return (
            self.payload_bytes
            + len(canonical_json(self.audit.version_id).encode())
            + 1
            + len(canonical_json(self.audit_json).encode())
        )


class GestaltGraphWriter:
    """Borrow a store; publish only supported, policy-admitted LMDB batches.

    Limits apply to serialized application payloads and audited history. Native
    index/authentication work and on-disk index amplification are not hard-capped
    RSS/I/O/time guarantees. Database-dependent admission/publication shares one
    native scope; pure input/profile checks precede it.

    A reused retry key with changed endpoints raises WriteConflictError.
    Resolved v3 publication keys domain edges by reviewed source support,
    so this check applies independently of document and MENTIONS writes.
    """

    def __init__(
        self,
        owner: GestaltGraphStore,
        *,
        profile: GraphProfile,
        limits: WriteLimits | None = None,
        history_limits: WriteHistoryLimits | None = None,
    ) -> None:
        owner._ensure_open("borrow the neutral writer")
        db = owner._db
        if (
            db.manifest.get("backend", {}).get("name") != "lmdb"
            or not db.store.supports_transactions
        ):
            raise GraphError(
                "Atomic neutral publication is supported only on verified LMDB backends"
            )
        self._owner = owner
        self.profile = GraphProfile.model_validate(profile.model_dump(mode="json"))
        self.limits = WriteLimits.model_validate((limits or WriteLimits()).model_dump(mode="json"))
        self.history_limits = WriteHistoryLimits.model_validate(
            (history_limits or WriteHistoryLimits()).model_dump(mode="json")
        )
        require_capabilities(self.profile, CAPABILITIES)

    def _validate(self, batch: GraphWriteBatch) -> tuple[StoredWrite, ...]:
        self._owner._ensure_open("publish a neutral batch")
        self._owner._check_run(batch.context.run_id)
        if batch.context.profile_fingerprint != self.profile.fingerprint:
            raise WriteConflictError(
                "Write context profile fingerprint differs from writer profile"
            )
        if batch.context.mapping != self.profile.mapping:
            raise WriteConflictError("Write context mapping differs from writer profile")
        writes = tuple(
            StoredWrite.stamped(context=batch.context, write=w, knowledge_stamped=True)
            for w in (*batch.entities, *batch.relationships)
        )
        if len(writes) > self.limits.max_records:
            raise WriteLimitError("Write batch exceeds writer max_records")
        if len(batch.model_dump_json().encode("utf-8")) > self.limits.max_payload_bytes:
            raise WriteLimitError("Write batch exceeds writer max_payload_bytes")
        destinations = [(w.kind, w.logical_id) for w in writes]
        if len(set(destinations)) != len(destinations):
            raise WriteConflictError("One batch cannot write the same logical destination twice")
        for audit in writes:
            validate_record(audit.write, self.profile)
        return writes

    def _fresh(self, writes: tuple[StoredWrite, ...], admission: _Admission) -> list[StoredWrite]:
        horizon = admission.db.temporal.sequence()[0]
        existing = (
            admission.db.temporal.get_versions_through_batch(
                [audit.version_id for audit in writes], horizon
            )
            if horizon
            else {}
        )
        admission.prefetch_destinations(
            node_ids=(audit.logical_id for audit in writes if audit.kind == "node"),
            edge_ids=(audit.logical_id for audit in writes if audit.kind == "edge"),
        )
        fresh = []
        for audit in writes:
            previous = admission.destination(audit.kind, audit.logical_id)
            found = existing.get(audit.version_id)
            if found is not None:
                if not isinstance(found, (NodeVersion, EdgeVersion)):
                    raise WriteConflictError(
                        "Retry key is occupied by a different native entity kind"
                    )
                if admission.audit(found).semantic_json != audit.semantic_json:
                    raise WriteConflictError("Retry key has conflicting payload or provenance")
                continue  # Never replay an old mutable projection over newer data.
            if audit.write.intent.operation == WriteOperation.RETRACT:
                if previous is None or self._domain(previous) != self._domain(audit):
                    raise WriteConflictError("Retraction must retain the last destination payload")
            if audit.write.intent.review is not None:
                self._check_reviewed_change(audit, previous, admission)
            fresh.append(audit)
        return fresh

    @staticmethod
    def _domain(audit: StoredWrite) -> str:
        return canonical_json(
            audit.write.model_dump(mode="json", exclude={"intent", "visibility", "evidence_ids"})
        )

    @staticmethod
    def _check_reviewed_change(
        audit: StoredWrite, previous: StoredWrite | None, admission: _Admission
    ) -> None:
        write = audit.write
        review = write.intent.review
        assert review is not None
        if (
            previous is None
            or previous.version_id != write.intent.supersedes_version_id
            or previous.write.intent.operation == WriteOperation.RETRACT
        ):
            raise WriteConflictError(
                "reviewed change target is no longer the latest active version"
            )
        old = previous.write
        valid = write.visibility.timing.valid
        expected = old.visibility.model_copy(
            update={
                "reviewed_at": review.decided_at,
                "timing": old.visibility.timing.model_copy(update={"valid": valid}),
            }
        )
        if (
            write.visibility != expected
            or review.decided_at < old.visibility.available_at
            or not old.visibility.timing.valid.covers(valid)
            or write.evidence_ids != old.evidence_ids
        ):
            raise WriteConflictError(
                "reviewed change cannot widen timing, rewind review, or replace evidence/visibility"
            )
        history = admission.destination_versions[audit.kind, audit.logical_id]

        def key(version):
            timing = admission.audit(version).write.visibility.timing
            return (
                timing.valid.start,
                timing.info_horizon,
                timing.observed_at,
                version.commit_id,
                version.commit_ordinal,
            )

        target_key = key(history[-1])
        for version in history[:-1]:
            other = admission.audit(version).write.visibility
            if (
                other.available_at <= review.decided_at
                and other.timing.valid.overlaps(valid)
                and key(version) > target_key
            ):
                raise WriteConflictError(
                    "reviewed target does not win across the whole change interval"
                )
        if (
            isinstance(old, RelationshipWrite)
            and isinstance(write, RelationshipWrite)
            and (old.source_id, old.predicate_id, old.target_id)
            != (write.source_id, write.predicate_id, write.target_id)
        ):
            raise WriteConflictError(
                "reviewed support changes cannot change assertion endpoints or predicate"
            )
        if write.intent.operation == WriteOperation.CORRECT and isinstance(old, RelationshipWrite):
            mutable = {"polarity", "attributes", "statement_id"}

            def retained(row):
                return {k: v for k, v in row.properties.to_dict().items() if k not in mutable}

            if retained(old) != retained(write):
                raise WriteConflictError("reviewed corrections cannot rewrite support provenance")

    @staticmethod
    def _endpoints(fresh: list[StoredWrite], admission: _Admission) -> None:
        proposed = {audit.logical_id: audit for audit in fresh if audit.kind == "node"}
        endpoint_nodes: list[str] = []
        for audit in fresh:
            if not isinstance(audit.write, RelationshipWrite):
                continue
            previous = admission.destination("edge", audit.logical_id)
            if previous is not None:
                endpoint_nodes.extend((previous.write.source_id, previous.write.target_id))
            if audit.write.intent.operation != WriteOperation.RETRACT:
                for endpoint in (audit.write.source_id, audit.write.target_id):
                    if endpoint not in proposed:
                        endpoint_nodes.append(endpoint)
        admission.prefetch_destinations(node_ids=endpoint_nodes)
        for audit in fresh:
            if not isinstance(audit.write, RelationshipWrite):
                continue
            previous = admission.destination("edge", audit.logical_id)
            if previous is not None:
                for endpoint in (previous.write.source_id, previous.write.target_id):
                    admission.destination("node", endpoint)
            if audit.write.intent.operation == WriteOperation.RETRACT:
                continue
            for endpoint in (audit.write.source_id, audit.write.target_id):
                node = proposed.get(endpoint) or admission.destination("node", endpoint)
                if node is None or node.write.intent.operation == WriteOperation.RETRACT:
                    raise WriteConflictError("Relationship endpoint is missing or retracted")

    @staticmethod
    def _metadata(writes: Iterable[_PreparedWrite], context: WriteContext) -> dict:
        return {
            "synirmos_graph": {
                "format": FORMAT,
                "intents": {row.audit.version_id: row.audit_json for row in writes},
            },
            "run_id": context.run_id,
        }

    def _incremental_encoded_sizer(self, context: WriteContext):
        """Return ``(base_bytes, record_bytes)`` matching ``encoded_payload_bytes`` exactly."""
        self._owner._ensure_open("size a neutral batch")
        base_meta = self._metadata((), context)
        base_bytes = len(canonical_json(base_meta).encode("utf-8"))

        def record_bytes(write: EntityWrite | RelationshipWrite) -> int:
            self._owner._ensure_open("size a neutral batch")
            db = self._owner._db
            audit = StoredWrite.stamped(context=context, write=write, knowledge_stamped=True)
            return _PreparedWrite.prepare(db, audit).encoded_bytes()

        return base_bytes, record_bytes

    def encoded_payload_bytes(self, batch: GraphWriteBatch) -> int:
        """Exact conservative application-byte admission used by the packer.

        Assume every intent is fresh; no database reads, writes or index repair.
        Native envelope/index amplification remains outside this serialization cap.
        """
        self._owner._ensure_open("size a neutral batch")
        base, size = self._incremental_encoded_sizer(batch.context)
        rows = (*batch.entities, *batch.relationships)
        return base + sum(map(size, rows)) + max(0, len(rows) - 1)

    @staticmethod
    def _publish(db: GraphDB, fresh: list[_PreparedWrite], metadata: dict, byte_limit: int) -> None:
        if (
            len(canonical_json(metadata).encode()) + sum(row.payload_bytes for row in fresh)
            > byte_limit
        ):
            raise WriteLimitError("Encoded native payload/metadata exceeds max_payload_bytes")
        db.temporal.commit_versions(
            [row.audit._native(row.projection) for row in fresh], metadata=metadata
        )
        for row in fresh:
            audit = row.audit
            retract = audit.write.intent.operation == WriteOperation.RETRACT
            if audit.kind == "node":
                # Native node deletion cascades to incident edges. A label-free
                # tombstone avoids modifying unrelated/out-of-grant assertions.
                db.put_node(row.projection)
            elif retract:
                db.delete_edge(audit.logical_id)
            else:
                db.put_edge(row.projection)

    def _check_indexes(self, db: GraphDB) -> None:
        if db.stale_indexes():
            raise IndexNotReadyError(
                "Neutral publication requires the explicit prepare_reads() barrier"
            )
        statistics = db.index_statistics()
        for index in self.profile.indexes:
            names = statistics.get(f"indexed_{index.entity_kind}_properties", ())
            if index.property_name not in names:
                raise IndexNotReadyError(
                    f"Required profile index is not declared: {index.property_name}"
                )

    def write(self, batch: GraphWriteBatch) -> WriteReceipt:
        return self._write(batch, pack=False)

    def write_packed(
        self, batch: GraphWriteBatch, *, batch_limits: WriteLimits | None = None
    ) -> WriteReceipt:
        """Publish bounded temporal commits in one all-or-nothing LMDB transaction."""
        return self._write(batch, pack=True, batch_limits=batch_limits)

    def _write(
        self, batch: GraphWriteBatch, *, pack: bool, batch_limits: WriteLimits | None = None
    ) -> WriteReceipt:
        # Revalidate copies too: model_copy()/construct() are not trusted admission.
        batch = GraphWriteBatch.model_validate(batch.model_dump(mode="json"))
        writes = self._validate(batch)
        cap = min(self.limits.max_payload_bytes, batch.limits.max_payload_bytes)
        budget = None
        if pack:
            requested = (
                batch.limits
                if batch_limits is None
                else WriteLimits.model_validate(batch_limits.model_dump())
            )
            cap = min(cap, requested.max_payload_bytes)
            physical = WriteLimits(
                max_records=min(requested.max_records, batch.limits.max_records),
                max_payload_bytes=cap,
            )
            base = len(canonical_json(self._metadata((), batch.context)).encode())
            budget = BatchBudget(
                batch.context, physical, base, neutral_checked=cap == batch.limits.max_payload_bytes
            )
        if writes:
            groups = self._groups(writes, budget)
            first = next(groups)  # Prepare the common single group outside the transaction.
            with self._owner._db.transaction() as db:
                self._check_indexes(db)
                self._commit(db, first, batch.context, cap)
                del first
                for group in groups:
                    self._commit(db, group, batch.context, cap)
        return WriteReceipt(
            operation_id=batch.context.operation_id,
            version_keys=tuple(a.write.intent.version_key for a in writes),
        )

    def _groups(
        self, writes: tuple[StoredWrite, ...], budget: BatchBudget | None
    ) -> Iterator[list[_PreparedWrite]]:
        group = []
        for audit in writes:
            row = _PreparedWrite.prepare(self._owner._db, audit)
            if budget is not None and budget.append(audit.write, row.encoded_bytes()):
                yield group
                group = []
            group.append(row)
        if group:
            yield group

    def _commit(
        self, db: GraphDB, rows: list[_PreparedWrite], context: WriteContext, cap: int
    ) -> None:
        admission = _Admission(db, self.history_limits)
        fresh = self._fresh(tuple(row.audit for row in rows), admission)
        self._endpoints(fresh, admission)
        if fresh:
            ids = {audit.version_id for audit in fresh}
            selected = [row for row in rows if row.audit.version_id in ids]
            self._publish(db, selected, self._metadata(selected, context), cap)
