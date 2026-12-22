"""Controlled snapshot import landing: everything publishes as PROPOSED.

Republication goes through the ordinary bounded writer with fresh
snapshot-scoped retry keys, so replaying the same snapshot is idempotent
and divergent reuse conflicts. Approval is forced to PROPOSED regardless of
the manifest's original values: import never approves. A reviewer promotes
records through the normal review path afterwards.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from ...core.context import EvidenceRecord
from ...core.contracts import ArtifactSpec, contract_id, json_fingerprint
from ...core.graph import (
    ApprovalStatus,
    EntityRecord,
    EntityWrite,
    GraphProfile,
    IndexRequirement,
    RelationshipRecord,
    RelationshipWrite,
    VersionIntent,
    WriteContext,
)
from ..batches import MappingItem
from .evidence import EvidenceMapper

IMPORT_FORMAT = "synirmos-knowledge-import-v1"
_NODE_INDEXES = ("prov_run_id",)


def knowledge_import_profile(
    *, labels: tuple[str, ...] = (), predicates: tuple[str, ...] = ()
) -> GraphProfile:
    """Controlled import landing: imported records publish as PROPOSED only.

    The closed label/predicate vocabulary is derived from the snapshot being
    imported, so the profile covers exactly that snapshot and nothing else.
    """

    return GraphProfile(
        profile_id="synirmos:knowledge-import",
        version="1",
        mapping=ArtifactSpec(
            implementation="synirmos.storage.mappings.knowledge_import:KnowledgeImportMapper",
            implementation_version="1",
            config_fingerprint=json_fingerprint({"knowledge": "snapshot-import-proposed-v1"}),
        ),
        identity_version="knowledge-import-qualified-v1-neutral-intents-v1",
        labels=labels,
        predicates=predicates,
        indexes=tuple(IndexRequirement(entity_kind="node", property_name=p) for p in _NODE_INDEXES),
        required_capabilities=("temporal", "atomic_history_current", "indexes", "json_properties"),
    )


@dataclass(frozen=True)
class KnowledgeImportMapper:
    """Publish imported snapshot records under a snapshot-scoped identity."""

    snapshot_fingerprint: str
    profile: GraphProfile = field(default_factory=knowledge_import_profile)

    @classmethod
    def for_records(
        cls,
        snapshot_fingerprint: str,
        *,
        entities=(),
        relationships=(),
        evidence=(),
    ) -> KnowledgeImportMapper:
        """Cover exactly one snapshot's closed label/predicate vocabulary."""

        labels = sorted({label for record in entities for label in record.labels} | {"Evidence"})
        predicates = sorted({record.predicate_id for record in relationships})
        return cls(
            snapshot_fingerprint=snapshot_fingerprint,
            profile=knowledge_import_profile(labels=tuple(labels), predicates=tuple(predicates)),
        )

    @property
    def collection_id(self) -> str:
        return contract_id("collection", "knowledge:imports", "snapshot")

    def context(self, *, run_id: str, capture_id: str) -> WriteContext:
        return WriteContext(
            run_id=run_id,
            operation_id=contract_id(
                "operation", "knowledge:imports", self.profile.fingerprint, capture_id
            ),
            mapping=self.profile.mapping,
            profile_fingerprint=self.profile.fingerprint,
        )

    def project(
        self, records: Iterable[EntityRecord | RelationshipRecord | EvidenceRecord]
    ) -> Iterator[MappingItem]:
        """Yield PROPOSED writes with idempotent snapshot-scoped retry keys."""

        for record in records:
            if isinstance(record, EvidenceRecord):
                yield self._evidence_write(record)
            elif isinstance(record, EntityRecord):
                yield EntityWrite(
                    entity_id=record.entity_id,
                    labels=record.labels,
                    properties=record.properties,
                    visibility=record.visibility.model_copy(
                        update={"approval": ApprovalStatus.PROPOSED}
                    ),
                    evidence_ids=record.evidence_ids,
                    intent=VersionIntent(version_key=self._version_key("entity", record.entity_id)),
                )
            elif isinstance(record, RelationshipRecord):
                yield RelationshipWrite(
                    relationship_id=record.relationship_id,
                    predicate_id=record.predicate_id,
                    source_id=record.source_id,
                    target_id=record.target_id,
                    properties=record.properties,
                    visibility=record.visibility.model_copy(
                        update={"approval": ApprovalStatus.PROPOSED}
                    ),
                    evidence_ids=record.evidence_ids,
                    intent=VersionIntent(
                        version_key=self._version_key("relationship", record.relationship_id)
                    ),
                )
            else:  # pragma: no cover - import only yields known record kinds
                raise TypeError(f"knowledge import cannot publish {type(record).__name__}")

    def _version_key(self, kind: str, record_id: str) -> str:
        return contract_id("intent", IMPORT_FORMAT, self.snapshot_fingerprint, kind, record_id)

    def _evidence_write(self, record: EvidenceRecord) -> EntityWrite:
        proposed = record.model_copy(
            update={
                "visibility": record.visibility.model_copy(
                    update={"approval": ApprovalStatus.PROPOSED}
                )
            }
        )
        write = EvidenceMapper().project(proposed)
        return write.model_copy(
            update={
                "intent": VersionIntent(
                    version_key=self._version_key("evidence", record.evidence_id)
                )
            }
        )
