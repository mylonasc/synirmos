"""Neutral temporal evidence vocabulary; no source or extraction dependencies."""

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.graph import GraphProfile


def evidence_profile() -> GraphProfile:
    return GraphProfile(
        profile_id="synirmos:evidence",
        version="1",
        mapping=ArtifactSpec(
            implementation="synirmos.storage.mappings.evidence:EvidenceMapper",
            implementation_version="1",
            config_fingerprint=json_fingerprint("evidence-record-v1"),
        ),
        identity_version="evidence-logical-v1-neutral-intents-v1",
        labels=("Evidence",),
        required_capabilities=("temporal", "atomic_history_current", "json_properties"),
    )
