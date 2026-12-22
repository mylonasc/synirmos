"""Trusted publication of reviewed identity decisions as temporal records.

A merge decision is one audited node record: its payload carries the approved
decision, its ``Visibility`` carries the event interval and the decision clock.
An unmerge retracts exactly that record version. Observed entities, mentions and
supports are never rewritten, so separation is recoverable after reopen.
"""

from dataclasses import dataclass

from ...core.contracts import ArtifactSpec, NonBlank, contract_id, json_fingerprint
from ...core.graph import (
    ApprovalStatus,
    EntityWrite,
    GraphProfile,
    IndexRequirement,
    Properties,
    VersionIntent,
    Visibility,
    WriteContext,
)
from ...core.supports import ReviewedSameAs
from ...core.temporal import RevisionTiming
from ..errors import ReadIntegrityError

_FORMAT = "synirmos-reviewed-equality-v1"
REVIEWED_LABEL = "ReviewedSameAs"
_PROFILE = GraphProfile(
    profile_id="synirmos:reviewed-equality",
    version="1",
    identity_version=_FORMAT,
    mapping=ArtifactSpec(
        implementation="synirmos.storage.mappings.equality:EqualityMapper",
        implementation_version="1",
        config_fingerprint=json_fingerprint(_FORMAT),
    ),
    labels=(REVIEWED_LABEL,),
    required_properties=("decision",),
    indexes=(IndexRequirement(entity_kind="node", property_name="prov_run_id"),),
    required_capabilities=("temporal", "atomic_history_current"),
)


@dataclass(frozen=True)
class EqualityMapper:
    source_instance: NonBlank = "resolution:reviewed-identity"

    @property
    def profile(self) -> GraphProfile:
        return _PROFILE

    @property
    def collection_id(self) -> str:
        return contract_id("collection", self.source_instance, _FORMAT)

    def link_id(self, left_id: NonBlank, right_id: NonBlank) -> str:
        """One decision destination per endpoint pair, independent of argument order."""
        first, second = sorted((left_id, right_id))
        return contract_id("reviewed-equality", self.source_instance, first, second)

    def project(
        self,
        decision: ReviewedSameAs,
        timing: RevisionTiming,
        *,
        intent: VersionIntent | None = None,
    ) -> EntityWrite:
        """Deterministic decision record; the retry key binds the exact decision."""
        decision = ReviewedSameAs.model_validate(decision.model_dump(mode="json"))
        timing = RevisionTiming.model_validate(timing.model_dump(mode="json"))
        payload = decision.model_dump(mode="json")
        identity = self.link_id(*decision.endpoints)
        return EntityWrite(
            entity_id=identity,
            labels=(REVIEWED_LABEL,),
            visibility=Visibility(
                source_instance=self.source_instance,
                collection_ids=(self.collection_id,),
                approval=ApprovalStatus.APPROVED,
                timing=timing,
                reviewed_at=decision.decided_at,
            ),
            properties=Properties({"decision": payload}),
            intent=intent
            or VersionIntent(
                version_key=contract_id("intent", _FORMAT, identity, json_fingerprint(payload))
            ),
        )

    def context(
        self,
        *,
        run_id: str,
        record_id: str | None = None,
        capture_id: str | None = None,
    ) -> WriteContext:
        if (record_id is None) == (capture_id is None):
            raise ValueError("provide exactly one of record_id or capture_id")
        return WriteContext(
            run_id=run_id,
            operation_id=record_id if record_id is not None else capture_id,
            mapping=self.profile.mapping,
            profile_fingerprint=self.profile.fingerprint,
        )


def read_decision(record) -> ReviewedSameAs:
    """Recompute the projection; a payload that does not authenticate itself is refused."""
    try:
        decision = ReviewedSameAs.model_validate(record.properties.to_dict()["decision"])
        projected = EqualityMapper(record.visibility.source_instance).project(
            decision, record.visibility.timing
        )
        if projected.model_dump(exclude={"intent"}) != record.model_dump(exclude={"version_id"}):
            raise ValueError("record does not authenticate its reviewed identity decision")
    except (ValueError, KeyError) as exc:
        raise ReadIntegrityError("invalid reviewed identity decision") from exc
    return decision
