"""Idempotent resolved-entity publication; operation-bound intents, never run-bound."""

from __future__ import annotations

from dataclasses import dataclass, field

from ...core.contracts import contract_id, json_fingerprint
from ...core.graph import (
    ApprovalStatus,
    EntityValue,
    EntityWrite,
    GraphProfile,
    Properties,
    RelationshipValue,
    RelationshipWrite,
    VersionIntent,
    Visibility,
    WriteContext,
)

MENTIONS = "MENTIONS"


def _profile():
    from ...core.contracts import ArtifactSpec
    from ...core.graph import GraphProfile, IndexRequirement

    return GraphProfile(
        profile_id="synirmos:resolved",
        version="1",
        mapping=ArtifactSpec(
            implementation="synirmos.storage.mappings.resolved:ResolvedMapper",
            implementation_version="1",
            config_fingerprint=json_fingerprint({"resolved": "entity-mention-v1"}),
        ),
        identity_version="resolved-logical-v1-neutral-intents-v1",
        labels=("Entity", "Chunk"),
        predicates=(MENTIONS,),
        indexes=(IndexRequirement(entity_kind="node", property_name="prov_run_id"),),
        required_capabilities=("temporal", "atomic_history_current", "indexes", "json_properties"),
    )


@dataclass(frozen=True)
class ResolvedMapper:
    source_instance: str = "resolution:canonical"
    approval: ApprovalStatus = ApprovalStatus.APPROVED
    profile: GraphProfile = field(default_factory=_profile)

    @property
    def collection_id(self) -> str:
        return contract_id("collection", self.source_instance, "resolved")

    def context(self, *, run_id: str, capture_id: str) -> WriteContext:
        return WriteContext(
            run_id=run_id,
            operation_id=contract_id(
                "operation", self.source_instance, self.profile.fingerprint, capture_id
            ),
            mapping=self.profile.mapping,
            profile_fingerprint=self.profile.fingerprint,
        )

    def entity(
        self,
        canonical_id: str,
        class_id: str,
        name: str,
        *,
        ontology_version: str,
        operation_id: str,
        visibility: Visibility,
    ) -> EntityWrite:
        return self._write(
            EntityValue(
                entity_id=canonical_id,
                labels=("Entity",),
                properties=Properties(
                    {"class_id": class_id, "name": name, "ontology_version": ontology_version}
                ),
                visibility=visibility,
                evidence_ids=(),
            ),
            contract_id(
                "intent", "resolved-entity-v1", canonical_id, ontology_version, operation_id
            ),
        )

    def chunk_node(self, chunk_id: str, *, visibility: Visibility) -> EntityWrite:
        return self._write(
            EntityValue(
                entity_id=chunk_id,
                labels=("Chunk",),
                properties=Properties({}),
                visibility=visibility,
                evidence_ids=(),
            ),
            contract_id("intent", "resolved-chunk-v1", chunk_id),
        )

    def mention(
        self,
        chunk_id: str,
        canonical_id: str,
        *,
        ontology_version: str,
        operation_id: str,
        visibility: Visibility,
    ) -> RelationshipWrite:
        return self._write(
            RelationshipValue(
                relationship_id=contract_id("edge", chunk_id, MENTIONS, canonical_id),
                predicate_id=MENTIONS,
                source_id=chunk_id,
                target_id=canonical_id,
                properties=Properties({"ontology_version": ontology_version}),
                visibility=visibility,
                evidence_ids=(),
            ),
            contract_id(
                "intent",
                "resolved-mention-v1",
                chunk_id,
                canonical_id,
                ontology_version,
                operation_id,
            ),
        )

    def _write(self, value, version_key: str):
        payload = value.model_dump(mode="json")
        intent = VersionIntent(version_key=version_key)
        model = EntityWrite if isinstance(value, EntityValue) else RelationshipWrite
        return model.model_validate(payload | {"intent": intent})
