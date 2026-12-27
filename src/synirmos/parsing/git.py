"""Project already captured Git comparisons, without fetching or diffing again."""

from collections.abc import Iterable

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..sources.git import FileChangeRecord
from .enrichment import Enricher
from .ontology import emit_file_version

_ARTIFACT = ArtifactSpec(
    implementation="synirmos.parsing.git.enrich_git_changes",
    implementation_version="2",
    config_fingerprint=json_fingerprint("captured-file-comparisons-v2"),
)


def enrich_git_changes(changes: Iterable[FileChangeRecord], out: Enricher) -> None:
    """Keep comparison-qualified change records and version-addressed file versions."""
    out.describe_parser(_ARTIFACT)
    for change in changes:
        locator = change.change_id
        commit = out.entity(
            "Commit",
            key=change.commit_sha,
            evidence=f"commit:{change.commit_sha}",
            metadata={"sha": change.commit_sha},
        )
        item = out.entity(
            "Change",
            key=locator,
            evidence=locator,
            metadata=change.model_dump(mode="json", exclude={"change_id"}),
        )
        out.relate(commit, "HAS_CHANGE", item, evidence=locator)
        if change.parent_sha is not None:
            parent = out.entity(
                "Commit",
                key=change.parent_sha,
                evidence=f"commit:{change.parent_sha}",
                metadata={"sha": change.parent_sha},
            )
            out.relate(item, "COMPARED_AGAINST", parent, evidence=locator)
        if change.old_oid is not None:
            file, version = emit_file_version(
                out, change.old_path or change.path, change.old_oid, evidence=locator
            )
            out.relate(item, "OLD_VERSION", version, evidence=locator)
            if change.new_oid is None:
                out.relate(item, "DELETES", file, evidence=locator)
        if change.new_oid is not None:
            file, version = emit_file_version(out, change.path, change.new_oid, evidence=locator)
            out.relate(item, "NEW_VERSION", version, evidence=locator)
            out.relate(item, "MODIFIES", file, evidence=locator)
