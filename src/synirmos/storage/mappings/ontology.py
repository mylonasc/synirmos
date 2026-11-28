"""Ontology release projection into the shared neutral write path."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime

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
from ...core.temporal import RevisionTiming, ValidInterval
from ...processing.ontology.models import OntologyRelease
from ..batches import MappingItem
from ..ontology import SUBCLASS_OF, SUBPROPERTY_OF, ontology_profile


@dataclass(frozen=True)
class OntologyMapper:
    source_instance: str = "ontology:releases"
    approval: ApprovalStatus = ApprovalStatus.APPROVED
    profile: GraphProfile = field(default_factory=ontology_profile)

    @property
    def collection_id(self) -> str:
        return contract_id("collection", self.source_instance, "ontology")

    def context(self, *, run_id: str, capture_id: str) -> WriteContext:
        return WriteContext(
            run_id=run_id,
            operation_id=contract_id(
                "operation", self.source_instance, self.profile.fingerprint, capture_id
            ),
            mapping=self.profile.mapping,
            profile_fingerprint=self.profile.fingerprint,
        )

    def project(self, release: OntologyRelease) -> Iterator[MappingItem]:
        timing = RevisionTiming(
            valid=ValidInterval(start=release.created_at),
            observed_at=release.created_at,
            info_horizon=release.created_at,
        )
        visibility = Visibility(
            source_instance=self.source_instance,
            collection_ids=(self.collection_id,),
            approval=self.approval,
            timing=timing,
        )
        yield self._write(
            EntityValue(
                entity_id=f"ontology:release:{release.version}",
                labels=("OntologyRelease",),
                properties=Properties(
                    {
                        "version": release.version,
                        "fingerprint": release.fingerprint,
                        "created_at": release.created_at.isoformat(),
                        "supersedes": release.supersedes,
                    }
                ),
                visibility=visibility,
                evidence_ids=(),
            )
        )
        for cls in release.classes:
            logical = f"ontology:class:{cls.class_id}"
            yield self._write(
                EntityValue(
                    entity_id=logical,
                    labels=("OntologyClass",),
                    properties=Properties(
                        {
                            "class_id": cls.class_id,
                            "name": cls.name,
                            "definition": cls.definition,
                            "parent_ids": list(cls.parent_ids),
                            "aliases": list(cls.aliases),
                            "status": cls.status.value,
                            "release_version": release.version,
                            "release_fingerprint": release.fingerprint,
                        }
                    ),
                    visibility=visibility,
                    evidence_ids=(),
                )
            )
            for parent in cls.parent_ids:
                yield self._edge(logical, SUBCLASS_OF, f"ontology:class:{parent}", visibility)
        for prop in release.properties:
            logical = f"ontology:property:{prop.property_id}"
            yield self._write(
                EntityValue(
                    entity_id=logical,
                    labels=("OntologyProperty",),
                    properties=Properties(
                        {
                            "property_id": prop.property_id,
                            "name": prop.name,
                            "definition": prop.definition,
                            "domains": list(prop.domains),
                            "ranges": list(prop.ranges),
                            "parent_ids": list(prop.parent_ids),
                            "aliases": list(prop.aliases),
                            "contextualizing": prop.contextualizing,
                            "status": prop.status.value,
                            "release_version": release.version,
                            "release_fingerprint": release.fingerprint,
                        }
                    ),
                    visibility=visibility,
                    evidence_ids=(),
                )
            )
            for parent in prop.parent_ids:
                yield self._edge(logical, SUBPROPERTY_OF, f"ontology:property:{parent}", visibility)

    def retract_removed(
        self, previous: OntologyRelease, current: OntologyRelease, *, at: datetime
    ) -> Iterator[MappingItem]:
        """Represent removals as retired supersessions with full timing payload.

        Native payload-free retractions carry no info-horizon payload, forcing
        commit-metadata lookups for horizon enforcement. Retired status keeps
        timing/visibility queryable while the compiler excludes it.
        """
        prev_by_class = {c.class_id: c for c in previous.classes}
        cur_classes = {c.class_id for c in current.classes}
        prev_by_prop = {p.property_id: p for p in previous.properties}
        cur_props = {p.property_id for p in current.properties}
        for removed in sorted(set(prev_by_class) - cur_classes):
            cls = prev_by_class[removed]
            yield self._write(
                EntityValue(
                    entity_id=f"ontology:class:{removed}",
                    labels=("OntologyClass",),
                    properties=Properties(
                        {
                            "class_id": cls.class_id,
                            "name": cls.name,
                            "definition": cls.definition,
                            "parent_ids": list(cls.parent_ids),
                            "aliases": list(cls.aliases),
                            "status": "retired",
                            "release_version": current.version,
                            "release_fingerprint": current.fingerprint,
                        }
                    ),
                    visibility=self._visibility_at(at),
                    evidence_ids=(),
                )
            )
        for removed in sorted(set(prev_by_prop) - cur_props):
            prop = prev_by_prop[removed]
            yield self._write(
                EntityValue(
                    entity_id=f"ontology:property:{removed}",
                    labels=("OntologyProperty",),
                    properties=Properties(
                        {
                            "property_id": prop.property_id,
                            "name": prop.name,
                            "definition": prop.definition,
                            "domains": list(prop.domains),
                            "ranges": list(prop.ranges),
                            "parent_ids": list(prop.parent_ids),
                            "aliases": list(prop.aliases),
                            "contextualizing": prop.contextualizing,
                            "status": "retired",
                            "release_version": current.version,
                            "release_fingerprint": current.fingerprint,
                        }
                    ),
                    visibility=self._visibility_at(at),
                    evidence_ids=(),
                )
            )

    def _visibility_at(self, at: datetime) -> Visibility:
        timing = RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at)
        return Visibility(
            source_instance=self.source_instance,
            collection_ids=(self.collection_id,),
            approval=self.approval,
            timing=timing,
        )

    def _write(self, value) -> EntityWrite | RelationshipWrite:
        payload = value.model_dump(mode="json")
        intent = VersionIntent(
            version_key=contract_id(
                "intent", "ontology-mapper-v1", self.profile.fingerprint, json_fingerprint(payload)
            )
        )
        model = EntityWrite if isinstance(value, EntityValue) else RelationshipWrite
        return model.model_validate(payload | {"intent": intent})

    def _edge(
        self, source: str, predicate: str, target: str, visibility: Visibility
    ) -> RelationshipWrite:
        return self._write(
            RelationshipValue(
                relationship_id=contract_id("edge", source, predicate, target),
                predicate_id=predicate,
                source_id=source,
                target_id=target,
                properties=Properties({}),
                visibility=visibility,
                evidence_ids=(),
            )
        )


def load_active_release(store, scope) -> OntologyRelease:
    from datetime import datetime

    from ...core.context import ContextRequest
    from ...processing.ontology.models import OntologyClass, OntologyProperty, OntologyStatus
    from ..readers import GestaltReadSessionFactory

    with GestaltReadSessionFactory(store).open(scope) as session:
        result = session.reader.read(ContextRequest(subject_id="ontology:releases", scope=scope))
    releases = []
    for record in result.entities:
        if "OntologyRelease" not in record.labels:
            continue
        props = record.properties.to_dict()
        releases.append(
            (props["created_at"], props["version"], props["fingerprint"], props.get("supersedes"))
        )
    if not releases:
        raise ValueError("no ontology release visible in scope")
    _, version, fingerprint, supersedes = max(releases)
    created_at = datetime.fromisoformat(
        max(
            props["created_at"]
            for props in (
                r.properties.to_dict() for r in result.entities if "OntologyRelease" in r.labels
            )
        )
    )
    classes, properties = [], []
    for record in result.entities:
        props = record.properties.to_dict()
        if "OntologyClass" in record.labels:
            classes.append(
                OntologyClass(
                    class_id=props["class_id"],
                    name=props["name"],
                    definition=props.get("definition", ""),
                    parent_ids=tuple(props.get("parent_ids", ())),
                    aliases=tuple(props.get("aliases", ())),
                    status=OntologyStatus(props.get("status", "active")),
                    introduced_in="v1",
                )
            )
        elif "OntologyProperty" in record.labels:
            properties.append(
                OntologyProperty(
                    property_id=props["property_id"],
                    name=props["name"],
                    definition=props.get("definition", ""),
                    domains=tuple(props.get("domains", ())),
                    ranges=tuple(props.get("ranges", ())),
                    parent_ids=tuple(props.get("parent_ids", ())),
                    aliases=tuple(props.get("aliases", ())),
                    contextualizing=bool(props.get("contextualizing", False)),
                    status=OntologyStatus(props.get("status", "active")),
                    introduced_in="v1",
                )
            )
    return OntologyRelease(
        version=version,
        fingerprint=fingerprint,
        classes=tuple(sorted(classes, key=lambda c: c.class_id)),
        properties=tuple(sorted(properties, key=lambda p: p.property_id)),
        created_at=created_at,
        supersedes=supersedes,
    )
