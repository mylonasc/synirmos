"""Pure ontology specialization: vocabulary, profile and explicit indexes."""

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import GraphProfile, IndexRequirement

SUBCLASS_OF = "SUBCLASS_OF"
SUBPROPERTY_OF = "SUBPROPERTY_OF"

NODE_INDEXES = ("prov_run_id",)
EDGE_INDEXES: tuple[str, ...] = ()
NODE_LABELS = ("OntologyArtifact", "OntologyClass", "OntologyProperty", "OntologyRelease")
EDGE_TYPES = (SUBCLASS_OF, SUBPROPERTY_OF)

BUNDLE_NODE_LABELS = ("OntologyBundle", "OntologyBundleChunk", "OntologyRelease")


def ontology_profile() -> GraphProfile:
    return GraphProfile(
        profile_id="synirmos:ontology",
        version="3",
        mapping=ArtifactSpec(
            implementation="synirmos.storage.mappings.ontology:OntologyMapper",
            implementation_version="3",
            config_fingerprint=json_fingerprint(
                {"ontology": "immutable-exact-compiled-release-v3"}
            ),
        ),
        identity_version="ontology-release-qualified-v3-neutral-intents-v1",
        labels=NODE_LABELS,
        predicates=EDGE_TYPES,
        indexes=tuple(IndexRequirement(entity_kind="node", property_name=p) for p in NODE_INDEXES)
        + tuple(IndexRequirement(entity_kind="edge", property_name=p) for p in EDGE_INDEXES),
        required_capabilities=("temporal", "atomic_history_current", "indexes", "json_properties"),
    )


def ontology_bundle_profile() -> GraphProfile:
    """Bundle layout: canonical artifact + activation, no member records."""

    return GraphProfile(
        profile_id="synirmos:ontology",
        version="4",
        mapping=ArtifactSpec(
            implementation="synirmos.storage.mappings.ontology_bundle:OntologyBundleMapper",
            implementation_version="1",
            config_fingerprint=json_fingerprint({"ontology": "canonical-bundle-activation-v4"}),
        ),
        identity_version="ontology-bundle-qualified-v4-neutral-intents-v1",
        labels=BUNDLE_NODE_LABELS,
        predicates=(),
        indexes=tuple(IndexRequirement(entity_kind="node", property_name=p) for p in NODE_INDEXES),
        required_capabilities=("temporal", "atomic_history_current", "indexes", "json_properties"),
    )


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
        indexes=tuple(IndexRequirement(entity_kind="node", property_name=p) for p in NODE_INDEXES),
        required_capabilities=("temporal", "atomic_history_current", "indexes", "json_properties"),
    )
