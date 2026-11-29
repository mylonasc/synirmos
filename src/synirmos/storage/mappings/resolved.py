"""Support-preserving resolved publication; operation/assertion-bound intents.

Breaking v2: entity, mention and domain-relationship records carry caller
evidence IDs, review provenance and distinct assertion IDs instead of hardcoded
empty evidence. Relationship identity derives from the assertion, so distinct
supports remain distinct records; exact retries stay idempotent. Chunk nodes
remain structural and carry no claim.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...core.contracts import NonBlank, contract_id, json_fingerprint
from ...core.extraction import ClaimPolarity, ReviewDecision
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


def _profile(domain_predicates: tuple[str, ...] = ()):
    from ...core.contracts import ArtifactSpec
    from ...core.graph import GraphProfile, IndexRequirement

    predicates = tuple(sorted({MENTIONS, *domain_predicates}))
    return GraphProfile(
        profile_id="synirmos:resolved",
        version="2",
        mapping=ArtifactSpec(
            implementation="synirmos.storage.mappings.resolved:ResolvedMapper",
            implementation_version="2",
            config_fingerprint=json_fingerprint(
                {"resolved": "support-preserving-v2", "predicates": list(predicates)}
            ),
        ),
        identity_version="resolved-logical-v2-neutral-intents-v1",
        labels=("Entity", "Chunk"),
        predicates=predicates,
        indexes=(IndexRequirement(entity_kind="node", property_name="prov_run_id"),),
        required_capabilities=("temporal", "atomic_history_current", "indexes", "json_properties"),
    )


def _review_properties(review: ReviewDecision | None) -> dict:
    if review is None:
        return {}
    if not isinstance(review, ReviewDecision):
        raise ValueError("review provenance must be a ReviewDecision")
    return {
        "review_decision_id": review.decision_id,
        "review_actor_id": review.actor_id,
        "review_status": review.status.value,
        "review_rationale": review.rationale,
    }


@dataclass(frozen=True)
class ResolvedMapper:
    source_instance: str = "resolution:canonical"
    approval: ApprovalStatus = ApprovalStatus.APPROVED
    domain_predicates: tuple[NonBlank, ...] = ()

    @property
    def profile(self) -> GraphProfile:
        return _profile(tuple(sorted(set(self.domain_predicates))))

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
        assertion_id: str,
        evidence_ids: tuple[NonBlank, ...] = (),
        review: ReviewDecision | None = None,
    ) -> EntityWrite:
        if not isinstance(assertion_id, str) or not assertion_id.strip():
            raise ValueError("published entities require a nonblank assertion ID")
        return self._write(
            EntityValue(
                entity_id=canonical_id,
                labels=("Entity",),
                properties=Properties(
                    {
                        "class_id": class_id,
                        "name": name,
                        "ontology_version": ontology_version,
                        "operation_id": operation_id,
                        "assertion_id": assertion_id,
                        **_review_properties(review),
                    }
                ),
                visibility=visibility,
                evidence_ids=evidence_ids,
            ),
            contract_id("intent", "resolved-entity-v2", canonical_id, assertion_id),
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
        assertion_id: str,
        evidence_ids: tuple[NonBlank, ...] = (),
        review: ReviewDecision | None = None,
    ) -> RelationshipWrite:
        if not isinstance(assertion_id, str) or not assertion_id.strip():
            raise ValueError("published mentions require a nonblank assertion ID")
        return self._write(
            RelationshipValue(
                relationship_id=contract_id("edge", assertion_id),
                predicate_id=MENTIONS,
                source_id=chunk_id,
                target_id=canonical_id,
                properties=Properties(
                    {
                        "ontology_version": ontology_version,
                        "operation_id": operation_id,
                        "assertion_id": assertion_id,
                        **_review_properties(review),
                    }
                ),
                visibility=visibility,
                evidence_ids=evidence_ids,
            ),
            contract_id("intent", "resolved-mention-v2", assertion_id),
        )

    def domain_relationship(
        self,
        subject_id: str,
        predicate_id: str,
        object_id: str,
        *,
        polarity: ClaimPolarity = ClaimPolarity.POSITIVE,
        ontology_version: str,
        operation_id: str,
        visibility: Visibility,
        assertion_id: str,
        statement_id: str,
        evidence_ids: tuple[NonBlank, ...] = (),
        review: ReviewDecision | None = None,
    ) -> RelationshipWrite:
        if predicate_id not in self.domain_predicates or predicate_id == MENTIONS:
            raise ValueError(f"predicate {predicate_id!r} is not a configured domain predicate")
        if not isinstance(polarity, ClaimPolarity):
            raise ValueError("domain relationships require a ClaimPolarity")
        for label, value in (("assertion ID", assertion_id), ("statement ID", statement_id)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"published domain relations require a nonblank {label}")
        return self._write(
            RelationshipValue(
                relationship_id=contract_id("edge", assertion_id),
                predicate_id=predicate_id,
                source_id=subject_id,
                target_id=object_id,
                properties=Properties(
                    {
                        "polarity": polarity.value,
                        "ontology_version": ontology_version,
                        "operation_id": operation_id,
                        "assertion_id": assertion_id,
                        "statement_id": statement_id,
                        **_review_properties(review),
                    }
                ),
                visibility=visibility,
                evidence_ids=evidence_ids,
            ),
            contract_id("intent", "resolved-domain-v2", assertion_id),
        )

    def _write(self, value, version_key: str):
        payload = value.model_dump(mode="json")
        intent = VersionIntent(version_key=version_key)
        model = EntityWrite if isinstance(value, EntityValue) else RelationshipWrite
        return model.model_validate(payload | {"intent": intent})
