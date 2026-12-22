"""Deterministic profile composition, validation, and migration planning (D1).

Pure functions over :mod:`synirmos.core.graph` descriptors. No storage handles,
no source adapters, no network. Composition rejects conflicting definitions
instead of last-writer-wins overrides; validation is fail-closed against the
declared vocabulary; migration plans never authorize silent drops.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from ..core.contracts import ArtifactSpec, ContractModel, NonBlank, json_fingerprint
from ..core.graph import EntityValue, GraphProfile, IndexRequirement, RelationshipValue


class ProfileConflictError(ValueError):
    """Two profiles cannot be composed without an explicit reviewed decision."""


class ProfileViolationError(ValueError):
    """A record or capability set does not satisfy the composed profile."""


class MigrationError(ValueError):
    """A profile change needs explicit approval; it is not applied silently."""


#: Provenance and driver-managed keys that domain payloads must never set.
RESERVED_PROVENANCE_KEYS: tuple[str, ...] = (
    "prov_run_id",
    "prov_origin",
    "prov_origin_id",
    "prov_event_id",
    "prov_info_horizon",
    "prov_evidence_ids",
    "type",
)


def _reserved(name: str, profile: GraphProfile) -> bool:
    # The entire namespace is adapter-owned, including future provenance keys.
    return (
        name.startswith("prov_")
        or name in RESERVED_PROVENANCE_KEYS
        or name in profile.reserved_properties
    )


def validate_profile(profile: GraphProfile) -> None:
    """Reject unsatisfiable required/reserved declarations, even in one profile.

    v1 requirements apply to every entity and relationship. Declaring a required
    key reserved would make every write fail; composition must reject that
    contradiction instead of silently overriding either profile.
    """
    conflicts = tuple(name for name in profile.required_properties if _reserved(name, profile))
    if conflicts:
        raise ProfileConflictError("profile requires reserved properties: " + ", ".join(conflicts))


def _check_composable(
    profiles: Sequence[GraphProfile],
    identity_version: NonBlank,
    *,
    allow_mixed_identity_versions: bool = False,
) -> None:
    """Reject duplicate, divergent, or scheme-mismatched profile identities."""
    seen: dict[str, GraphProfile] = {}
    for profile in profiles:
        known = seen.get(profile.profile_id)
        if known is None:
            seen[profile.profile_id] = profile
        elif known.version != profile.version:
            raise ProfileConflictError(
                f"profile {profile.profile_id!r} declares versions "
                f"{known.version!r} and {profile.version!r}"
            )
        elif known.fingerprint != profile.fingerprint:
            raise ProfileConflictError(
                f"profile {profile.profile_id!r} version {profile.version!r} "
                "has conflicting definitions"
            )
    if not allow_mixed_identity_versions:
        schemes = {profile.identity_version for profile in profiles}
        if len(schemes) != 1 or identity_version not in schemes:
            raise ProfileConflictError(
                f"composition identity {identity_version!r} does not match inputs {sorted(schemes)}"
            )


def compose_profiles(
    profiles: Sequence[GraphProfile],
    *,
    profile_id: NonBlank,
    version: NonBlank,
    mapping: ArtifactSpec,
    identity_version: NonBlank,
    allow_mixed_identity_versions: bool = False,
) -> GraphProfile:
    """Merge descriptors deterministically; reject conflicting definitions.

    Union semantics apply to labels, predicates, properties, indexes, and
    capabilities. The same ``profile_id`` must always carry identical content;
    by default identity schemes cannot be mixed unless the caller opts in via
    ``allow_mixed_identity_versions=True`` (for composing distinct built-in
    profiles under an explicit composed ``identity_version``). ``mapping`` names
    the composer implementation/config; the returned mapping also fingerprints
    the exact constituent profiles, including their mapping/version lineage.
    """
    if not profiles:
        raise ProfileConflictError("composition requires at least one profile")
    _check_composable(
        profiles,
        identity_version,
        allow_mixed_identity_versions=allow_mixed_identity_versions,
    )
    composed = GraphProfile(
        profile_id=profile_id,
        version=version,
        mapping=ArtifactSpec(
            implementation=mapping.implementation,
            implementation_version=mapping.implementation_version,
            config_fingerprint=json_fingerprint(
                {
                    "composition": "synirmos-profile-composition-v1",
                    "composer": mapping.model_dump(mode="json"),
                    "profiles": sorted({profile.fingerprint for profile in profiles}),
                }
            ),
        ),
        identity_version=identity_version,
        labels=tuple(label for profile in profiles for label in profile.labels),
        predicates=tuple(edge for profile in profiles for edge in profile.predicates),
        required_properties=tuple(
            name for profile in profiles for name in profile.required_properties
        ),
        reserved_properties=tuple(
            name for profile in profiles for name in profile.reserved_properties
        ),
        indexes=tuple(index for profile in profiles for index in profile.indexes),
        required_capabilities=tuple(
            name for profile in profiles for name in profile.required_capabilities
        ),
    )
    validate_profile(composed)
    return composed


def missing_capabilities(profile: GraphProfile, available: Collection[str]) -> tuple[str, ...]:
    """Capabilities the profile requires but the backend does not supply."""
    provided = set(available)
    return tuple(name for name in profile.required_capabilities if name not in provided)


def require_capabilities(profile: GraphProfile, available: Collection[str]) -> None:
    """Fail closed when the backend cannot satisfy the composed profile."""
    validate_profile(profile)
    missing = missing_capabilities(profile, available)
    if missing:
        raise ProfileViolationError(
            f"profile {profile.profile_id!r} requires unavailable capabilities: "
            + ", ".join(missing)
        )


def validate_record(record: EntityValue | RelationshipValue, profile: GraphProfile) -> None:
    """Check stored values or write intents against the profile's constraints.

    Empty declared vocabulary rejects every record: a profile that declares
    nothing authorizes nothing. Reserved keys include the profile's own list
    plus the driver-managed provenance keys.
    """
    validate_profile(profile)
    payload = record.properties.to_dict()
    if isinstance(record, EntityValue):
        if not record.labels:
            raise ProfileViolationError(
                f"entity {record.entity_id!r} requires at least one declared label"
            )
        unknown = [label for label in record.labels if label not in profile.labels]
        if unknown:
            raise ProfileViolationError(
                f"entity {record.entity_id!r} uses undeclared labels: " + ", ".join(unknown)
            )
    elif record.predicate_id not in profile.predicates:
        raise ProfileViolationError(
            f"relationship {record.relationship_id!r} uses undeclared predicate "
            f"{record.predicate_id!r}"
        )
    missing = [name for name in profile.required_properties if name not in payload]
    if missing:
        raise ProfileViolationError("record missing required properties: " + ", ".join(missing))
    collisions = sorted(key for key in payload if _reserved(key, profile))
    if collisions:
        raise ProfileViolationError("record sets reserved properties: " + ", ".join(collisions))


class MigrationPlan(ContractModel):
    """Reviewed diff between two profile fingerprints; descriptive, not applied."""

    from_fingerprint: NonBlank
    to_fingerprint: NonBlank
    added_labels: tuple[str, ...] = ()
    removed_labels: tuple[str, ...] = ()
    added_predicates: tuple[str, ...] = ()
    removed_predicates: tuple[str, ...] = ()
    added_indexes: tuple[IndexRequirement, ...] = ()
    removed_indexes: tuple[IndexRequirement, ...] = ()
    added_required_properties: tuple[str, ...] = ()
    removed_required_properties: tuple[str, ...] = ()
    added_reserved_properties: tuple[str, ...] = ()
    removed_reserved_properties: tuple[str, ...] = ()
    added_required_capabilities: tuple[str, ...] = ()
    removed_required_capabilities: tuple[str, ...] = ()
    mapping_changed: bool = False
    profile_id_changed: bool = False
    version_changed: bool = False
    identity_version_changed: bool = False
    requires_approval: bool = True


def _property_capability_changes(
    old: GraphProfile, new: GraphProfile
) -> dict[str, tuple[str, ...]]:
    changes = {}
    for name in ("required_properties", "reserved_properties", "required_capabilities"):
        before = set(getattr(old, name))
        after = set(getattr(new, name))
        changes[f"added_{name}"] = tuple(sorted(after - before))
        changes[f"removed_{name}"] = tuple(sorted(before - after))
    return changes


def plan_migration(
    old: GraphProfile, new: GraphProfile, *, allow_drops: bool = False
) -> MigrationPlan:
    """Describe a profile change; refuse silent drops, relabels, or rewrites.

    Removed labels, predicates, or indexes, and any identity-scheme change,
    require ``allow_drops=True`` plus a separately recorded approval. This
    function never mutates history, drops indexes, or rewrites identities.
    """
    validate_profile(old)
    validate_profile(new)
    removed_labels = tuple(sorted(set(old.labels) - set(new.labels)))
    removed_predicates = tuple(sorted(set(old.predicates) - set(new.predicates)))
    removed_indexes = tuple(
        sorted(
            set(old.indexes) - set(new.indexes),
            key=lambda item: (item.entity_kind, item.property_name),
        )
    )
    identity_changed = old.identity_version != new.identity_version
    mapping_changed = old.mapping != new.mapping
    profile_id_changed = old.profile_id != new.profile_id
    if (
        removed_labels
        or removed_predicates
        or removed_indexes
        or identity_changed
        or profile_id_changed
    ) and not allow_drops:
        raise MigrationError(
            "profile change drops labels/predicates/indexes or changes identity; "
            "record an explicit approved migration with allow_drops=True"
        )
    return MigrationPlan(
        from_fingerprint=old.fingerprint,
        to_fingerprint=new.fingerprint,
        added_labels=tuple(sorted(set(new.labels) - set(old.labels))),
        removed_labels=removed_labels,
        added_predicates=tuple(sorted(set(new.predicates) - set(old.predicates))),
        removed_predicates=removed_predicates,
        added_indexes=tuple(
            sorted(
                set(new.indexes) - set(old.indexes),
                key=lambda item: (item.entity_kind, item.property_name),
            )
        ),
        removed_indexes=removed_indexes,
        **_property_capability_changes(old, new),
        mapping_changed=mapping_changed,
        profile_id_changed=profile_id_changed,
        version_changed=old.version != new.version,
        identity_version_changed=identity_changed,
    )
