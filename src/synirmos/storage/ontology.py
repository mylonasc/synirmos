"""Pure ontology specialization: vocabulary, profile and explicit indexes."""

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import GraphProfile, IndexRequirement

SUBCLASS_OF = "SUBCLASS_OF"
SUBPROPERTY_OF = "SUBPROPERTY_OF"

NODE_INDEXES = ("prov_run_id",)
EDGE_INDEXES: tuple[str, ...] = ()
NODE_LABELS = ("OntologyArtifact", "OntologyClass", "OntologyProperty", "OntologyRelease")
EDGE_TYPES = (SUBCLASS_OF, SUBPROPERTY_OF)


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
