"""Pure repository specialization: vocabulary, profile and explicit indexes."""

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import GraphProfile, IndexRequirement

PARENT_COMMIT = "PARENT_COMMIT"
MEMBER_OF = "MEMBER_OF"
OF_FILE = "OF_FILE"
HAS_LABEL = "HAS_LABEL"
CHILD_OF = "CHILD_OF"
TIP_OF = "TIP_OF"
MERGED_AS = "MERGED_AS"

NODE_INDEXES = ("sha", "path", "number", "name", "prov_run_id")
EDGE_INDEXES = ("confidence",)
NODE_LABELS = ("Commit", "File", "Snapshot", "WorkItem", "ProviderLabel", "Branch")
STRUCTURAL_PREDICATES = (
    PARENT_COMMIT,
    MEMBER_OF,
    OF_FILE,
    HAS_LABEL,
    CHILD_OF,
    TIP_OF,
    MERGED_AS,
)
LINK_PREDICATES = (
    "MENTIONS",
    "INTENDS_TO_RESOLVE",
    "CLOSED_BY",
    "RELATED_TO",
)
EDGE_TYPES = (*STRUCTURAL_PREDICATES, *LINK_PREDICATES)


def repository_profile(*, link_predicates: tuple[str, ...] = LINK_PREDICATES) -> GraphProfile:
    """Compose structural vocabulary with caller-selected link predicate identities."""
    link_predicates = tuple(sorted(set(link_predicates)))
    if set(link_predicates) & set(STRUCTURAL_PREDICATES):
        raise ValueError("Link predicates cannot reuse structural repository predicate IDs")
    return GraphProfile(
        profile_id="synirmos:repository",
        version="2",
        mapping=ArtifactSpec(
            implementation="synirmos.storage.mappings.repository:RepositoryMapper",
            implementation_version="2",
            config_fingerprint=json_fingerprint(
                {
                    "mutable_validity": "observation",
                    "git_horizon": "capture-unless-explicit-availability",
                    "endpoint_policy": "captured-selection-only",
                    "link_predicates": list(link_predicates),
                }
            ),
        ),
        identity_version="repository-logical-v1-neutral-intents-v2",
        labels=NODE_LABELS,
        predicates=tuple(dict.fromkeys((*STRUCTURAL_PREDICATES, *link_predicates))),
        indexes=tuple(IndexRequirement(entity_kind="node", property_name=p) for p in NODE_INDEXES)
        + tuple(IndexRequirement(entity_kind="edge", property_name=p) for p in EDGE_INDEXES),
        required_capabilities=("temporal", "atomic_history_current", "indexes", "json_properties"),
    )
