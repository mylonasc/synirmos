"""Captured Git/GitHub evidence to legacy graph-v1 writes; no acquisition."""

from __future__ import annotations

from datetime import datetime

from ...core.ids import IdFactory, stable_id
from ...sources.git import GitIndex
from ...sources.github import GitHubDiscovery
from ..records import EntityWrite, MappedGraph, RelationshipWrite
from ..repository import CHILD_OF, HAS_LABEL, MEMBER_OF, MERGED_AS, OF_FILE, PARENT_COMMIT, TIP_OF


def map_git_index(index: GitIndex, ids: IdFactory, *, run_id: str) -> MappedGraph:
    """Map commits, snapshots, files, and branches to graph writes."""

    entities: list[EntityWrite] = []
    relationships: list[RelationshipWrite] = []
    skipped: list[str] = []
    commit_times = {
        record.sha: record.committed_at
        for record in (*index.selection.selected_commits, *index.selection.boundary_commits)
    }
    in_scope = set(commit_times)

    for record in (*index.selection.selected_commits, *index.selection.boundary_commits):
        observed = record.committed_at
        logical_id = ids.commit(record.sha)
        entities.append(
            EntityWrite(
                logical_id=logical_id,
                labels=("Commit",),
                properties={
                    "sha": record.sha,
                    "message": record.message,
                    "author_name": record.author_name,
                    "author_email": record.author_email,
                    "committed_at": record.committed_at.isoformat(),
                    "parents": list(record.parents),
                    "is_merge": record.is_merge,
                    "tree_sha": record.tree_sha,
                    "source_url": record.source_url,
                },
                valid_from=record.committed_at,
                origin="git",
                origin_id=record.sha,
                event_id=stable_id("graph-write", ids.repository_id, "git-commit", record.sha),
                run_id=run_id,
                info_horizon=observed,
                evidence_ids=(ids.evidence("git", record.sha, record.source_url),),
            )
        )
        for parent in record.parents:
            if parent not in in_scope:
                skipped.append(f"parent-commit:{record.sha[:8]}->{parent[:8]} out of scope")
                continue
            relationships.append(
                RelationshipWrite(
                    edge_id=stable_id("edge", ids.repository_id, PARENT_COMMIT, record.sha, parent),
                    edge_type=PARENT_COMMIT,
                    source=logical_id,
                    target=ids.commit(parent),
                    properties={},
                    valid_from=record.committed_at,
                    origin="git",
                    origin_id=f"{record.sha}:{parent}",
                    event_id=stable_id(
                        "graph-write", ids.repository_id, "git-parent", record.sha, parent
                    ),
                    run_id=run_id,
                    info_horizon=observed,
                    evidence_ids=(ids.evidence("git", record.sha, record.source_url),),
                )
            )

    for entry in index.snapshots:
        committed_at = commit_times.get(entry.commit_sha)
        if committed_at is None:
            skipped.append(f"snapshot:{entry.snapshot_id} without commit time")
            continue
        snapshot_id = entry.snapshot_id
        entities.append(
            EntityWrite(
                logical_id=snapshot_id,
                labels=("Snapshot",),
                properties={
                    "commit_sha": entry.commit_sha,
                    "path": entry.path,
                    "object_id": entry.object_id,
                    "content_status": entry.content_status,
                    "is_baseline": entry.is_baseline,
                    "source_url": entry.source_url,
                },
                valid_from=committed_at,
                origin="git",
                origin_id=f"{entry.commit_sha}:{entry.path}",
                event_id=stable_id("graph-write", ids.repository_id, "git-snapshot", snapshot_id),
                run_id=run_id,
                info_horizon=committed_at,
                evidence_ids=(ids.evidence("git", entry.commit_sha, entry.source_url),),
            )
        )
        relationships.append(
            RelationshipWrite(
                edge_id=stable_id("edge", ids.repository_id, MEMBER_OF, snapshot_id),
                edge_type=MEMBER_OF,
                source=snapshot_id,
                target=ids.commit(entry.commit_sha),
                properties={},
                valid_from=committed_at,
                origin="git",
                origin_id=f"{entry.commit_sha}:{entry.path}:member",
                event_id=stable_id("graph-write", ids.repository_id, "git-member", snapshot_id),
                run_id=run_id,
                info_horizon=committed_at,
                evidence_ids=(ids.evidence("git", entry.commit_sha, entry.source_url),),
            )
        )
        relationships.append(
            RelationshipWrite(
                edge_id=stable_id("edge", ids.repository_id, OF_FILE, snapshot_id),
                edge_type=OF_FILE,
                source=snapshot_id,
                target=ids.file(entry.path),
                properties={},
                valid_from=committed_at,
                origin="git",
                origin_id=f"{entry.commit_sha}:{entry.path}:file",
                event_id=stable_id("graph-write", ids.repository_id, "git-offile", snapshot_id),
                run_id=run_id,
                info_horizon=committed_at,
                evidence_ids=(),
            )
        )

    # One File entity per path, valid from its earliest observed commit.
    first_seen: dict[str, datetime] = {}
    for entry in index.snapshots:
        committed_at = commit_times.get(entry.commit_sha)
        if committed_at is None:
            continue
        previous = first_seen.get(entry.path)
        if previous is None or committed_at < previous:
            first_seen[entry.path] = committed_at
    for path, valid_from in sorted(first_seen.items()):
        file_id = ids.file(path)
        entities.append(
            EntityWrite(
                logical_id=file_id,
                labels=("File",),
                properties={"path": path},
                valid_from=valid_from,
                origin="git",
                origin_id=path,
                event_id=stable_id("graph-write", ids.repository_id, "git-file", path),
                run_id=run_id,
                info_horizon=valid_from,
                evidence_ids=(),
            )
        )

    for branch in index.branches:
        branch_id = ids.branch(branch.name)
        entities.append(
            EntityWrite(
                logical_id=branch_id,
                labels=("Branch",),
                properties={
                    "name": branch.name,
                    "ref": branch.ref,
                    "tip_sha": branch.tip_sha,
                    "contains_anchor": branch.contains_anchor,
                    "source": branch.source,
                },
                valid_from=index.selection.window.start,
                origin="git",
                origin_id=branch.name,
                event_id=stable_id("graph-write", ids.repository_id, "git-branch", branch.name),
                run_id=run_id,
                info_horizon=index.selection.window.start,
                evidence_ids=(),
            )
        )
        relationships.append(
            RelationshipWrite(
                edge_id=stable_id("edge", ids.repository_id, TIP_OF, branch.name, branch.tip_sha),
                edge_type=TIP_OF,
                source=branch_id,
                target=ids.commit(branch.tip_sha),
                properties={"contains_anchor": branch.contains_anchor},
                valid_from=index.selection.window.start,
                origin="git",
                origin_id=f"{branch.name}:{branch.tip_sha}",
                event_id=stable_id(
                    "graph-write", ids.repository_id, "git-tip", branch.name, branch.tip_sha
                ),
                run_id=run_id,
                info_horizon=index.selection.window.start,
                evidence_ids=(),
            )
        )

    return MappedGraph(
        entities=tuple(entities), relationships=tuple(relationships), skipped=tuple(skipped)
    )


def map_discovery(discovery: GitHubDiscovery, ids: IdFactory, *, run_id: str) -> MappedGraph:
    """Map work items, labels, hierarchy, and merge evidence to writes."""

    entities: list[EntityWrite] = []
    relationships: list[RelationshipWrite] = []
    skipped: list[str] = []

    for item in discovery.work_items:
        logical_id = ids.work_item("github", item.number)
        entities.append(
            EntityWrite(
                logical_id=logical_id,
                labels=("WorkItem",),
                properties={
                    "number": item.number,
                    "kind": item.kind,
                    "title": item.title,
                    "state": item.state,
                    "author": item.author,
                    "created_at": item.created_at.isoformat(),
                    "updated_at": item.updated_at.isoformat(),
                    "closed_at": item.closed_at.isoformat() if item.closed_at else None,
                    "url": item.url,
                    "labels": list(item.labels),
                    "source_hash": item.source_hash,
                },
                valid_from=item.created_at,
                origin="github",
                origin_id=str(item.number),
                event_id=stable_id(
                    "graph-write", ids.repository_id, "github-item", str(item.number)
                ),
                run_id=run_id,
                info_horizon=item.observed_at,
                evidence_ids=(ids.evidence("github", str(item.number), item.url),),
            )
        )

    for label in discovery.provider_labels:
        entities.append(
            EntityWrite(
                logical_id=ids.provider_label("github", label.name),
                labels=("ProviderLabel",),
                properties={
                    "name": label.name,
                    "color": label.color,
                    "description": label.description,
                    "provider": "github",
                },
                valid_from=discovery.observed_at,
                origin="github",
                origin_id=f"label:{label.name}",
                event_id=stable_id("graph-write", ids.repository_id, "github-label", label.name),
                run_id=run_id,
                info_horizon=discovery.observed_at,
                evidence_ids=(),
            )
        )

    for assignment in discovery.label_assignments:
        entities.append(
            EntityWrite(
                logical_id=ids.provider_label("github", assignment.label_name),
                labels=("ProviderLabel",),
                properties={"name": assignment.label_name, "provider": "github"},
                valid_from=assignment.observed_at,
                origin="github",
                origin_id=f"label:{assignment.label_name}",
                event_id=stable_id(
                    "graph-write", ids.repository_id, "github-label", assignment.label_name
                ),
                run_id=run_id,
                info_horizon=assignment.observed_at,
                evidence_ids=(assignment.evidence_id,),
            )
        )
        relationships.append(
            RelationshipWrite(
                edge_id=stable_id(
                    "edge",
                    ids.repository_id,
                    HAS_LABEL,
                    str(assignment.work_item_number),
                    assignment.label_name,
                ),
                edge_type=HAS_LABEL,
                source=ids.work_item("github", assignment.work_item_number),
                target=ids.provider_label("github", assignment.label_name),
                properties={},
                valid_from=assignment.observed_at,
                origin="github",
                origin_id=f"{assignment.work_item_number}:{assignment.label_name}",
                event_id=stable_id(
                    "graph-write",
                    ids.repository_id,
                    "github-has-label",
                    str(assignment.work_item_number),
                    assignment.label_name,
                ),
                run_id=run_id,
                info_horizon=assignment.observed_at,
                evidence_ids=(assignment.evidence_id,),
            )
        )

    for edge in discovery.hierarchy_edges:
        if not edge.in_scope:
            skipped.append(f"hierarchy:{edge.parent_number}->{edge.child_number} out of scope")
            continue
        relationships.append(
            RelationshipWrite(
                edge_id=edge.evidence_id,
                edge_type=CHILD_OF,
                source=ids.work_item("github", edge.child_number),
                target=ids.work_item("github", edge.parent_number),
                properties={"relation": edge.relation},
                valid_from=discovery.observed_at,
                origin="github",
                origin_id=f"{edge.parent_number}:{edge.child_number}",
                event_id=stable_id(
                    "graph-write",
                    ids.repository_id,
                    "github-child",
                    str(edge.parent_number),
                    str(edge.child_number),
                ),
                run_id=run_id,
                info_horizon=discovery.observed_at,
                evidence_ids=(edge.evidence_id,),
            )
        )

    pull_requests = {pull.number: pull for pull in discovery.pull_requests}
    for item in discovery.work_items:
        pull = pull_requests.get(item.number)
        if pull is None or not pull.merged or not pull.merge_commit_sha:
            continue
        merged_at = pull.merged_at or discovery.observed_at
        relationships.append(
            RelationshipWrite(
                edge_id=stable_id(
                    "edge",
                    ids.repository_id,
                    MERGED_AS,
                    str(item.number),
                    pull.merge_commit_sha,
                ),
                edge_type=MERGED_AS,
                source=ids.work_item("github", item.number),
                target=ids.commit(pull.merge_commit_sha),
                properties={
                    "merge_commit_sha": pull.merge_commit_sha,
                    "head_sha": pull.head_sha,
                    "base_sha": pull.base_sha,
                },
                valid_from=merged_at,
                origin="github",
                origin_id=f"{item.number}:merged",
                event_id=stable_id(
                    "graph-write", ids.repository_id, "github-merged", str(item.number)
                ),
                run_id=run_id,
                info_horizon=merged_at,
                evidence_ids=(ids.evidence("github", str(item.number), pull.url),),
            )
        )

    return MappedGraph(
        entities=tuple(entities), relationships=tuple(relationships), skipped=tuple(skipped)
    )
