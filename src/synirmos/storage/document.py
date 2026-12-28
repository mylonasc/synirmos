"""Pure document specialization: vocabulary, profile and explicit indexes."""

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import GraphProfile, IndexRequirement

PART_OF = "PART_OF"
NEXT_CHUNK = "NEXT_CHUNK"

NODE_INDEXES = ("prov_run_id",)
EDGE_INDEXES: tuple[str, ...] = ()
NODE_LABELS = ("Document", "Section", "Chunk")
EDGE_TYPES = (PART_OF, NEXT_CHUNK)

LOCAL_READ_PROFILE_FINGERPRINT = json_fingerprint("synirmos:local-read-v2")


def document_profile() -> GraphProfile:
    return GraphProfile(
        profile_id="synirmos:document",
        version="1",
        mapping=ArtifactSpec(
            implementation="synirmos.storage.mappings.document:DocumentMapper",
            implementation_version="1",
            config_fingerprint=json_fingerprint({"lexical": "document-section-chunk-v1"}),
        ),
        identity_version="document-logical-v1-neutral-intents-v1",
        labels=NODE_LABELS,
        predicates=EDGE_TYPES,
        indexes=tuple(IndexRequirement(entity_kind="node", property_name=p) for p in NODE_INDEXES)
        + tuple(IndexRequirement(entity_kind="edge", property_name=p) for p in EDGE_INDEXES),
        required_capabilities=("temporal", "atomic_history_current", "indexes", "json_properties"),
    )
