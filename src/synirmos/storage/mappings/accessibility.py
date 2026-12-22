"""Trusted publication of explicit temporal world-accessibility links."""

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
from ...core.reasoning import WorldAccessibility
from ...core.temporal import RevisionTiming
from ..errors import ReadIntegrityError

_FORMAT = "synirmos-world-access-v1"
_PROFILE = GraphProfile(
    profile_id="synirmos:world-access",
    version="1",
    identity_version=_FORMAT,
    mapping=ArtifactSpec(
        implementation="synirmos.storage.mappings.accessibility:WorldAccessMapper",
        implementation_version="1",
        config_fingerprint=json_fingerprint(_FORMAT),
    ),
    labels=("WorldAccessibility",),
    required_properties=("link",),
    indexes=(IndexRequirement(entity_kind="node", property_name="prov_run_id"),),
    required_capabilities=("temporal", "atomic_history_current"),
)


@dataclass(frozen=True)
class WorldAccessMapper:
    source_instance: NonBlank = "reasoning:world-access"

    @property
    def profile(self) -> GraphProfile:
        return _PROFILE

    @property
    def collection_id(self) -> str:
        return contract_id("collection", self.source_instance, _FORMAT)

    def project(self, link: WorldAccessibility, timing: RevisionTiming) -> EntityWrite:
        link = WorldAccessibility.model_validate(link.model_dump(mode="json"))
        timing = RevisionTiming.model_validate(timing.model_dump(mode="json"))
        payload = link.model_dump(mode="json")
        identity = contract_id(
            "world-access",
            self.source_instance,
            json_fingerprint(payload),
            json_fingerprint(timing.model_dump(mode="json")),
        )
        return EntityWrite(
            entity_id=identity,
            labels=("WorldAccessibility",),
            visibility=Visibility(
                source_instance=self.source_instance,
                collection_ids=(self.collection_id,),
                approval=ApprovalStatus.APPROVED,
                timing=timing,
            ),
            properties=Properties({"link": payload}),
            intent=VersionIntent(version_key=contract_id("intent", _FORMAT, identity)),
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


def read_accessibility(record) -> WorldAccessibility:
    try:
        link = WorldAccessibility.model_validate(record.properties.to_dict()["link"])
        projected = WorldAccessMapper(record.visibility.source_instance).project(
            link, record.visibility.timing
        )
        if projected.model_dump(exclude={"intent"}) != record.model_dump(exclude={"version_id"}):
            raise ValueError("record does not authenticate its world-access declaration")
    except (ValueError, KeyError) as exc:
        raise ReadIntegrityError("invalid world-access declaration") from exc
    return link
