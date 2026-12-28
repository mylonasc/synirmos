"""Project already captured Git comparisons, without fetching or diffing again."""

from collections.abc import Iterable, Mapping

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..sources.git import CommitRecord, FileChangeRecord
from .enrichment import Enricher
from .ontology import emit_file_version

_ARTIFACT = ArtifactSpec(
    implementation="synirmos.parsing.git.enrich_git_changes",
    implementation_version="2",
    config_fingerprint=json_fingerprint("captured-file-comparisons-v2"),
)
_AUTHOR_ARTIFACT = ArtifactSpec(
    implementation=_ARTIFACT.implementation,
    implementation_version="3",
    config_fingerprint=json_fingerprint("captured-file-comparisons-with-authors-v3"),
)


def enrich_git_changes(
    changes: Iterable[FileChangeRecord],
    out: Enricher,
    *,
    commits: Mapping[str, CommitRecord] | None = None,
) -> None:
    """Project captured comparisons and optionally the author name on each observed commit.

    ``commits`` is a lookup by SHA over already captured records. Missing entries
    produce SHA-only nodes. An author is a literal from the source, not a person
    ID or a verified identity; neither email nor committer name is projected.
    """
    out.describe_parser(_ARTIFACT if commits is None else _AUTHOR_ARTIFACT)

    def emit_commit(sha: str) -> str:
        metadata = {"sha": sha}
        record = commits.get(sha) if commits is not None else None
        if record is not None:
            if record.sha != sha:
                raise ValueError("Captured commit does not match its lookup SHA")
            metadata["author"] = record.author_name
        return out.entity("Commit", key=sha, evidence=f"commit:{sha}", metadata=metadata)

    for change in changes:
        locator = change.change_id
        commit = emit_commit(change.commit_sha)
        item = out.entity(
            "Change",
            key=locator,
            evidence=locator,
            metadata=change.model_dump(mode="json", exclude={"change_id"}),
        )
        out.relate(commit, "HAS_CHANGE", item, evidence=locator)
        if change.parent_sha is not None:
            parent = emit_commit(change.parent_sha)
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
