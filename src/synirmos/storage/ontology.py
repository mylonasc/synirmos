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
DEFAULT_MAX_CHUNK_BYTES = 256 * 1024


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


# Local v1 pins originally used the bundled ontology profile. Keep the exact
# fingerprint for existing workspaces and derived generations; local reads do
# not select a published activation or instantiate the bundle mapper.
LOCAL_READ_PROFILE_FINGERPRINT = ontology_bundle_profile().fingerprint


def split_utf8_chunks(raw: bytes, max_chunk_bytes: int) -> list[bytes]:
    """Split UTF-8 bytes into bounded chunks on codepoint boundaries."""
    if max_chunk_bytes < 4:
        raise ValueError("max_chunk_bytes must be at least 4 to hold any UTF-8 codepoint")
    parts: list[bytes] = []
    start = 0
    total = len(raw)
    while start < total:
        end = min(start + max_chunk_bytes, total)
        if end < total:
            while end > start and 0x80 <= raw[end] <= 0xBF:
                end -= 1
            if end == start:
                raise ValueError("invalid UTF-8 sequence in ontology document")
        parts.append(raw[start:end])
        start = end
    return parts


def record_fingerprint(record) -> str:
    """Canonical semantic fingerprint of a graph record or write, excluding intent/version."""

    return json_fingerprint(record.model_dump(mode="json", exclude={"intent", "version_id"}))
