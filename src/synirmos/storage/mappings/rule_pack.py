"""Explicit publication and exact information-clock loading of RulePacks."""

from dataclasses import dataclass

from ...core.context import ContextRequest, KnowledgeQuery, ResultStatus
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
from ...core.reasoning import RulePack
from ...core.temporal import RevisionTiming, ValidInterval
from ..errors import ReadIntegrityError

_FORMAT = "synirmos-horn-rule-pack-v1"
_PROFILE = GraphProfile(
    profile_id="synirmos:rule-pack",
    version="1",
    identity_version=_FORMAT,
    mapping=ArtifactSpec(
        implementation="synirmos.storage.mappings.rule_pack:RulePackMapper",
        implementation_version="1",
        config_fingerprint=json_fingerprint({"format": _FORMAT}),
    ),
    labels=("RulePack",),
    required_properties=("format", "pack", "fingerprint"),
    indexes=(IndexRequirement(entity_kind="node", property_name="prov_run_id"),),
    required_capabilities=("temporal", "atomic_history_current"),
)


@dataclass(frozen=True)
class RulePackMapper:
    source_instance: NonBlank = "reasoning:rule-packs"

    @property
    def profile(self) -> GraphProfile:
        return _PROFILE

    @property
    def collection_id(self) -> str:
        return contract_id("collection", self.source_instance, _FORMAT)

    def identifier(self, pack: RulePack) -> str:
        return contract_id("rule-pack", self.source_instance, pack.fingerprint)

    def visibility(self, pack: RulePack) -> Visibility:
        return Visibility(
            source_instance=self.source_instance,
            collection_ids=(self.collection_id,),
            approval=ApprovalStatus.APPROVED,
            timing=RevisionTiming(
                valid=ValidInterval(start=pack.created_at),
                observed_at=pack.created_at,
                info_horizon=pack.created_at,
            ),
        )

    def project(self, pack: RulePack) -> EntityWrite:
        # Revalidate copies before deriving an identity or publishing a rule.
        pack = RulePack.model_validate(pack.model_dump(mode="json"))
        identity = self.identifier(pack)
        return EntityWrite(
            entity_id=identity,
            labels=("RulePack",),
            visibility=self.visibility(pack),
            properties=Properties(
                {
                    "format": _FORMAT,
                    "pack": pack.model_dump(mode="json"),
                    "fingerprint": pack.fingerprint,
                }
            ),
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


def load_pinned_rule_pack(reader):
    """Return the approved exact artifact and its usage, never fall back to newer rules."""
    snapshot = reader.scope.snapshot
    identity = snapshot.rule_pack_id
    if identity is None:
        return None, None
    request = ContextRequest(
        subject_id="reasoning:exact-rule-pack",
        scope=reader.scope,
        query=KnowledgeQuery(entity_ids=(identity,), relationship_ids=()),
        ontology_policy=True,
    )
    result = reader.read(request)
    if (
        result.request != request
        or result.status != ResultStatus.COMPLETE
        or result.gaps
        or result.relationships
        or result.evidence
        or len(result.entities) != 1
    ):
        raise ReadIntegrityError("the exact approved RulePack is not visible at the pin")
    (record,) = result.entities
    properties = record.properties.to_dict()
    try:
        pack = RulePack.model_validate(properties["pack"])
        mapper = RulePackMapper(source_instance=record.visibility.source_instance)
        if (
            properties != mapper.project(pack).properties.to_dict()
            or identity != record.entity_id
            or identity != mapper.identifier(pack)
            or record.labels != ("RulePack",)
            or record.visibility != mapper.visibility(pack)
            or pack.ontology_activation != snapshot.ontology_release
        ):
            raise ValueError(
                "artifact content, visibility or ontology binding differs from its pin"
            )
    except (ValueError, KeyError) as exc:
        raise ReadIntegrityError("invalid pinned RulePack") from exc
    return pack, result.usage
