"""Persist one reviewed cross-chunk synthesis as an audited temporal record.

Like the reviewed-identity mapping, the decision is a single node: its payload
carries the claim and its review, its ``Visibility`` carries the event interval
and decision clock, and its ``evidence_ids`` are the cited evidence records of
the individual spans. Observed chunks, mentions and assertions are never
rewritten, so a retraction restores the graph exactly as it was read before.

The mapper is deterministic; it re-derives the write shape on read so a payload
that does not authenticate itself is refused rather than trusted.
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
from ...core.synthesis import SynthesisDecision
from ...core.temporal import RevisionTiming
from ..errors import ReadIntegrityError

_FORMAT = "synirmos-reviewed-synthesis-v1"
REVIEWED_LABEL = "ReviewedSynthesis"
_PROFILE = GraphProfile(
    profile_id="synirmos:reviewed-synthesis",
    version="1",
    identity_version=_FORMAT,
    mapping=ArtifactSpec(
        implementation="synirmos.storage.mappings.synthesis:SynthesisMapper",
        implementation_version="1",
        config_fingerprint=json_fingerprint(_FORMAT),
    ),
    labels=(REVIEWED_LABEL,),
    required_properties=("claim",),
    indexes=(IndexRequirement(entity_kind="node", property_name="prov_run_id"),),
    required_capabilities=("temporal", "atomic_history_current"),
)


@dataclass(frozen=True)
class SynthesisMapper:
    source_instance: NonBlank = "synthesis:reviewed"

    @property
    def profile(self) -> GraphProfile:
        return _PROFILE

    @property
    def collection_id(self) -> str:
        return contract_id("collection", self.source_instance, _FORMAT)

    def synthesis_id(self, claim_id: NonBlank) -> str:
        """One decision destination per exact claim, independent of review arguments."""
        return contract_id("reviewed-synthesis", self.source_instance, claim_id)

    def project(
        self,
        decision: SynthesisDecision,
        timing: RevisionTiming,
        *,
        intent: VersionIntent | None = None,
    ) -> EntityWrite:
        """Deterministic decision record; the retry key binds the exact claim+review."""
        decision = SynthesisDecision.model_validate(decision.model_dump(mode="json"))
        timing = RevisionTiming.model_validate(timing.model_dump(mode="json"))
        payload = decision.model_dump(mode="json")
        identity = self.synthesis_id(decision.claim_id)
        return EntityWrite(
            entity_id=identity,
            labels=(REVIEWED_LABEL,),
            visibility=Visibility(
                source_instance=self.source_instance,
                collection_ids=(self.collection_id,),
                approval=ApprovalStatus.APPROVED,
                timing=timing,
                reviewed_at=decision.review.decided_at,
            ),
            properties=Properties({"claim": payload}),
            evidence_ids=decision.claim.evidence_ids,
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


def read_decision(record) -> SynthesisDecision:
    """Recompute the projection; a payload that does not authenticate itself is refused."""
    try:
        decision = SynthesisDecision.model_validate(record.properties.to_dict()["claim"])
        projected = SynthesisMapper(record.visibility.source_instance).project(
            decision, record.visibility.timing
        )
        if projected.model_dump(exclude={"intent"}) != record.model_dump(exclude={"version_id"}):
            raise ValueError("record does not authenticate its reviewed synthesis")
    except (ValueError, KeyError) as exc:
        raise ReadIntegrityError("invalid reviewed synthesis record") from exc
    return decision
