"""Project already captured Git comparisons, without fetching or diffing again."""

from collections.abc import Iterable

from ..core.contracts import ArtifactSpec, canonical_json, json_fingerprint
from ..sources.git import FileChangeRecord
from .enrichment import Enricher

_ARTIFACT = ArtifactSpec(
    implementation="synirmos.parsing.git.enrich_git_changes",
    implementation_version="1",
    config_fingerprint=json_fingerprint("captured-file-comparisons-v1"),
)


def _file(path: str, out: Enricher) -> str:
    return out.entity("File", key=path, evidence=f"path:{path}", metadata={"path": path})


def _file_version(path, oid, revision, out):
    file = _file(path, out)
    locator = canonical_json([revision, path, oid])
    version = out.entity(
        "FileVersion",
        key=locator,
        evidence=locator,
        metadata={"path": path, "oid": oid, "commit_sha": revision},
    )
    out.relate(version, "OF_FILE", file, evidence=locator)
    return file, version


def enrich_git_changes(changes: Iterable[FileChangeRecord], out: Enricher) -> None:
    """Keep comparison-qualified change records and both applicable file versions."""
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
            file, version = _file_version(
                change.old_path or change.path, change.old_oid, change.parent_sha, out
            )
            out.relate(item, "OLD_VERSION", version, evidence=locator)
            if change.new_oid is None:
                out.relate(item, "DELETES", file, evidence=locator)
        if change.new_oid is not None:
            file, version = _file_version(change.path, change.new_oid, change.commit_sha, out)
            out.relate(item, "NEW_VERSION", version, evidence=locator)
            out.relate(item, "MODIFIES", file, evidence=locator)
