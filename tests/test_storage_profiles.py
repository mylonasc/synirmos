"""D1 profile composition/validation/migration: pure descriptors, no storage handles."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

import pytest

from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.graph import (
    EntityRecord,
    EntityWrite,
    GraphProfile,
    IndexRequirement,
    Properties,
    RelationshipRecord,
    VersionIntent,
    Visibility,
)
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.storage.profiles import (
    RESERVED_PROVENANCE_KEYS,
    MigrationError,
    ProfileConflictError,
    ProfileViolationError,
    compose_profiles,
    missing_capabilities,
    plan_migration,
    require_capabilities,
    validate_profile,
    validate_record,
)

NOW = datetime(2026, 11, 28, tzinfo=UTC)
HASH = json_fingerprint({})

ROOT = Path(__file__).resolve().parents[1]


def mapping(name="mapper"):
    return ArtifactSpec(
        implementation=f"test:{name}", implementation_version="1", config_fingerprint=HASH
    )


def profile(name, **updates):
    values = dict(
        profile_id=f"profile:{name}",
        version="1",
        mapping=mapping(name),
        identity_version="contracts-v1",
        labels=("Document",),
        predicates=("https://example/mentions",),
    )
    return GraphProfile(**(values | updates))


def visibility():
    return Visibility(
        source_instance="source:docs",
        collection_ids=("collection:one",),
        timing=RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW),
    )


def entity(**updates):
    values = dict(
        entity_id="entity:one",
        version_id="version:one",
        labels=("Document",),
        properties=Properties({"title": "Notes"}),
        visibility=visibility(),
    )
    return EntityRecord(**(values | updates))


def relationship(**updates):
    values = dict(
        relationship_id="relationship:one",
        version_id="version:one",
        predicate_id="https://example/mentions",
        source_id="entity:one",
        target_id="entity:two",
        properties=Properties({}),
        visibility=visibility(),
    )
    return RelationshipRecord(**(values | updates))


def composed(*profiles, **updates):
    values = dict(
        profile_id="profile:composed",
        version="1",
        mapping=mapping("composer"),
        identity_version="contracts-v1",
    )
    return compose_profiles(profiles, **(values | updates))


def test_composition_merges_deterministically_regardless_of_input_order():
    left = profile("doc", labels=("Document", "Section"), required_properties=("title",))
    right = profile(
        "lexical",
        labels=("Chunk",),
        predicates=("https://example/mentions", "https://example/partOf"),
        indexes=(IndexRequirement(entity_kind="node", property_name="title"),),
        required_capabilities=("transaction",),
    )
    first = composed(left, right)
    second = composed(right, left)
    assert first.fingerprint == second.fingerprint
    assert first.labels == ("Chunk", "Document", "Section")
    assert first.predicates == (
        "https://example/mentions",
        "https://example/partOf",
    )
    assert first.required_properties == ("title",)
    assert first.required_capabilities == ("transaction",)
    assert GraphProfile.model_validate_json(first.model_dump_json()) == first


def test_composition_rejects_conflicting_definitions():
    with pytest.raises(ProfileConflictError, match="at least one profile"):
        composed()
    with pytest.raises(ProfileConflictError, match="declares versions"):
        composed(profile("doc", version="1"), profile("doc", version="2"))
    changed = profile("doc", labels=("Document", "Changed"))
    with pytest.raises(ProfileConflictError, match="conflicting definitions"):
        composed(profile("doc"), changed)
    with pytest.raises(ProfileConflictError, match="identity"):
        composed(profile("doc"), profile("other", identity_version="contracts-v2"))
    with pytest.raises(ProfileConflictError, match="identity"):
        composed(
            profile("doc"),
            profile_id="profile:composed",
            version="1",
            mapping=mapping("composer"),
            identity_version="contracts-v2",
        )


def test_identical_duplicates_compose_cleanly():
    assert composed(profile("doc"), profile("doc")).labels == ("Document",)
    assert (
        composed(profile("doc"), profile("doc")).fingerprint == composed(profile("doc")).fingerprint
    )
    # Versioned composition-v1 mapping/descriptor golden; change only with an
    # explicit composition identity migration, not an incidental refactor.
    result = composed(profile("doc"))
    assert result.mapping.config_fingerprint == (
        "sha256:2b53e1e1151c82aaad31d8a6712c409bb2a9cd8f965207d617a63d2afc62c46b"
    )
    assert result.fingerprint == (
        "sha256:8cf613618c9eb5409374d089a4fcfb2b2360e555b091a0c14849f733da06118c"
    )


def test_capability_requirements_fail_closed():
    full = profile("doc", required_capabilities=("transaction", "temporal"))
    assert missing_capabilities(full, ("transaction", "temporal", "index")) == ()
    assert missing_capabilities(full, ("transaction",)) == ("temporal",)
    require_capabilities(full, ("transaction", "temporal"))
    with pytest.raises(ProfileViolationError, match="temporal"):
        require_capabilities(full, ("transaction",))


def test_records_must_use_declared_vocabulary_and_required_properties():
    full = composed(
        profile("doc", required_properties=("title",), reserved_properties=("internal",))
    )
    validate_record(entity(), full)
    validate_record(relationship(properties=Properties({"title": "edge"})), full)
    with pytest.raises(ProfileViolationError, match="undeclared labels"):
        validate_record(entity(labels=("Secret",)), full)
    with pytest.raises(ProfileViolationError, match="undeclared predicate"):
        validate_record(relationship(predicate_id="https://example/unknown"), full)
    with pytest.raises(ProfileViolationError, match="required properties"):
        validate_record(entity(properties=Properties({})), full)


def test_reserved_keys_include_driver_provenance_and_profile_lists():
    full = composed(profile("doc", reserved_properties=("internal",)))
    for key in ("prov_run_id", "type", "internal"):
        with pytest.raises(ProfileViolationError, match="reserved"):
            validate_record(entity(properties=Properties({"title": "t", key: "x"})), full)
    assert "prov_run_id" in RESERVED_PROVENANCE_KEYS
    assert "type" in RESERVED_PROVENANCE_KEYS


def test_empty_vocabulary_authorizes_nothing():
    empty = GraphProfile(
        profile_id="profile:empty",
        version="1",
        mapping=mapping("empty"),
        identity_version="contracts-v1",
    )
    with pytest.raises(ProfileViolationError, match="undeclared labels"):
        validate_record(entity(), empty)
    with pytest.raises(ProfileViolationError, match="undeclared predicate"):
        validate_record(relationship(), empty)


def test_additive_migration_plans_without_approval_prompts():
    old = composed(profile("doc"))
    new = composed(profile("doc", labels=("Document", "Section")))
    plan = plan_migration(old, new)
    assert plan.from_fingerprint == old.fingerprint
    assert plan.to_fingerprint == new.fingerprint
    assert plan.added_labels == ("Section",)
    assert plan.removed_labels == ()
    assert plan.requires_approval is True
    assert type(plan).model_validate_json(plan.model_dump_json()) == plan


def test_drops_relabels_and_identity_rewrites_need_explicit_approval():
    old = composed(
        profile(
            "doc",
            labels=("Document", "Section"),
            predicates=("https://example/mentions", "https://example/old"),
            indexes=(IndexRequirement(entity_kind="node", property_name="title"),),
        )
    )
    slimmer = composed(profile("doc", labels=("Document",)))
    with pytest.raises(MigrationError, match="allow_drops"):
        plan_migration(old, slimmer)
    approved = plan_migration(old, slimmer, allow_drops=True)
    assert approved.removed_labels == ("Section",)
    assert approved.removed_predicates == ("https://example/old",)
    assert approved.removed_indexes == (
        IndexRequirement(entity_kind="node", property_name="title"),
    )
    rewritten = composed(profile("doc"), identity_version="contracts-v1")
    changed_scheme = GraphProfile.model_validate(
        rewritten.model_dump() | {"identity_version": "contracts-v2"}
    )
    with pytest.raises(MigrationError, match="allow_drops"):
        plan_migration(rewritten, changed_scheme)
    assert plan_migration(rewritten, changed_scheme, allow_drops=True).identity_version_changed


def test_generic_backend_module_has_no_source_or_storage_imports():
    source = (ROOT / "src/synirmos/storage/profiles.py").read_text()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                assert node.level == 2 and module.startswith("core."), module
            else:
                assert module in {"__future__", "collections.abc"}, module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name in {"collections"}, alias.name


@pytest.mark.parametrize("name", ["type", "prov_run_id", "prov_future_key", "internal"])
def test_cross_profile_required_reserved_conflicts_fail_in_both_orders(name):
    required = profile("required", required_properties=(name,))
    reserved = profile("reserved", reserved_properties=(name,))
    for parts in ((required, reserved), (reserved, required)):
        with pytest.raises(ProfileConflictError, match="requires reserved"):
            composed(*parts)


def test_single_profile_validation_is_not_bypassed_by_direct_use():
    invalid = profile(
        "invalid", required_properties=("internal",), reserved_properties=("internal",)
    )
    for validate in (
        lambda: validate_profile(invalid),
        lambda: composed(invalid),
        lambda: validate_record(entity(), invalid),
        lambda: require_capabilities(invalid, ()),
        lambda: plan_migration(invalid, profile("ok")),
        lambda: plan_migration(profile("ok"), invalid),
    ):
        with pytest.raises(ProfileConflictError, match="requires reserved"):
            validate()


@pytest.mark.parametrize("labels", [(), ("Document",)])
def test_unlabelled_entities_cannot_bypass_empty_or_nonempty_vocabulary(labels):
    descriptor = profile("test", labels=labels)
    with pytest.raises(ProfileViolationError, match="at least one declared label"):
        validate_record(entity(labels=()), descriptor)


def test_neutral_intents_and_future_provenance_namespace_use_same_validation():
    write = EntityWrite(
        entity_id="entity:one",
        labels=("Document",),
        properties=Properties({"title": "Notes"}),
        visibility=visibility(),
        intent=VersionIntent(version_key="write:one"),
    )
    validate_record(write, profile("docs"))
    for record in (write, entity(), relationship()):
        reserved = record.model_copy(update={"properties": Properties({"prov_future_key": "x"})})
        with pytest.raises(ProfileViolationError, match="reserved"):
            validate_record(reserved, profile("docs"))


def test_migration_describes_property_capability_and_descriptor_changes():
    old = profile(
        "docs",
        required_properties=("old",),
        reserved_properties=("retired",),
        required_capabilities=("old-feature",),
    )
    new = profile(
        "docs",
        version="2",
        required_properties=("title",),
        reserved_properties=("internal",),
        required_capabilities=("transaction",),
    )
    plan = plan_migration(old, new)
    assert plan.added_required_properties == ("title",)
    assert plan.removed_required_properties == ("old",)
    assert plan.added_reserved_properties == ("internal",)
    assert plan.removed_reserved_properties == ("retired",)
    assert plan.added_required_capabilities == ("transaction",)
    assert plan.removed_required_capabilities == ("old-feature",)
    assert plan.version_changed
    assert not plan.mapping_changed
    assert not plan.profile_id_changed
    assert plan.requires_approval
    assert type(plan).model_validate_json(plan.model_dump_json()) == plan
    assert plan_migration(new, new).from_fingerprint == plan_migration(new, new).to_fingerprint


def test_profile_identity_changes_are_never_silent():
    old = profile("docs")
    new = profile("docs", profile_id="new")
    with pytest.raises(MigrationError, match="identity"):
        plan_migration(old, new)
    described = plan_migration(old, new, allow_drops=True)
    assert described.mapping_changed == (old.mapping != new.mapping)
    assert described.profile_id_changed == (old.profile_id != new.profile_id)
    assert described.requires_approval  # allow_drops describes; it never grants authority.


def test_mapping_changes_are_described_and_require_review_even_without_drops():
    old = profile("docs")
    new = profile("docs", mapping=mapping("changed"))
    plan = plan_migration(old, new)
    assert plan.mapping_changed
    assert plan.requires_approval
    assert plan.removed_labels == ()


@pytest.mark.parametrize(
    "updates",
    [
        {"version": "2"},
        {"mapping": mapping("changed")},
        {"profile_id": "profile:renamed"},
    ],
)
def test_composed_fingerprint_binds_constituent_identity_and_mapping_lineage(updates):
    before = composed(profile("docs"))
    after = composed(profile("docs", **updates))
    assert before.labels == after.labels
    assert before.predicates == after.predicates
    assert before.mapping != after.mapping
    assert before.fingerprint != after.fingerprint
    assert plan_migration(before, after).mapping_changed


def test_compose_builtin_profiles_and_uniform_mapper_capture_id():
    from synirmos.storage.document import document_profile
    from synirmos.storage.evidence import evidence_profile
    from synirmos.storage.mappings.accessibility import WorldAccessMapper
    from synirmos.storage.mappings.equality import EqualityMapper
    from synirmos.storage.mappings.evidence import EvidenceMapper
    from synirmos.storage.mappings.knowledge_import import knowledge_import_profile
    from synirmos.storage.mappings.rule_pack import RulePackMapper
    from synirmos.storage.mappings.synthesis import SynthesisMapper
    from synirmos.storage.ontology import ontology_bundle_profile

    builtins = (
        document_profile(),
        evidence_profile(),
        ontology_bundle_profile(),
        knowledge_import_profile(labels=("Imported",)),
    )
    with pytest.raises(ProfileConflictError, match="identity"):
        compose_profiles(
            builtins,
            profile_id="synirmos:combined",
            version="1",
            mapping=mapping("combined"),
            identity_version="combined-v1",
        )
    merged = compose_profiles(
        builtins,
        profile_id="synirmos:combined",
        version="1",
        mapping=mapping("combined"),
        identity_version="combined-v1",
        allow_mixed_identity_versions=True,
    )
    assert {"Document", "Evidence", "OntologyBundle", "Imported"} <= set(merged.labels)

    for mapper in (
        EvidenceMapper(),
        EqualityMapper("s:eq"),
        WorldAccessMapper("s:wa"),
        RulePackMapper("s:rp"),
        SynthesisMapper("s:sy"),
    ):
        ctx = mapper.context(run_id="r1", capture_id="cap:1")
        assert ctx.operation_id == "cap:1"
        with pytest.raises(ValueError, match="exactly one"):
            mapper.context(run_id="r1")
