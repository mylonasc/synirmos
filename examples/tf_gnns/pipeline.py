"""Shared offline slice collection for the tf_gnns example viewers and reports.

This module owns the read-only pipeline used by both ``runbook.py`` and
``build_viewer.py``: explicit local checkout plus recorded GitHub evidence in,
adapter outputs out. No network, no model calls, no graph writes. Callers pass
an explicit horizon so repeated runs over the same evidence stay comparable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from synirmos.core.config import load_config
from synirmos.core.ids import IdFactory
from synirmos.core.models import CoverageGap
from synirmos.processing.labeling import (
    DeterministicLabeler,
    TopicAssignment,
    extract_snapshot_features,
    extract_work_item_features,
    seed_registry,
)
from synirmos.processing.repository.content import ContentExtractor, ContentIndex
from synirmos.processing.repository.linking import (
    LinkRecord,
    LinkReport,
    infer_topical_links,
    resolve_provider_links,
    resolve_textual_links,
)
from synirmos.sources.git import GitHistory, GitIndex, GitSelection
from synirmos.sources.github import (
    EvidenceCache,
    GitHubCredentials,
    GitHubDiscoverer,
    GitHubDiscovery,
)

__all__ = ["SliceData", "collect_slice"]


@dataclass(frozen=True)
class SliceData:
    """Everything the example reports and figures render from."""

    config: object
    ids: IdFactory
    selection: GitSelection
    index: GitIndex
    discovery: GitHubDiscovery
    content: ContentIndex
    text_report: LinkReport
    provider_report: LinkReport
    topic_report: LinkReport
    links: tuple[LinkRecord, ...] = ()
    assignments: tuple[TopicAssignment, ...] = ()
    item_assignments: dict = field(default_factory=dict)
    file_assignments: dict = field(default_factory=dict)
    known_items: dict = field(default_factory=dict)
    topic_names: dict = field(default_factory=dict)
    gaps: tuple[CoverageGap, ...] = ()


def collect_slice(
    checkout: Path,
    cache: Path,
    config_path: Path,
    *,
    run_id: str,
    horizon: datetime,
) -> SliceData:
    """Collect one slice from explicit evidence; never touches the network."""

    config = load_config(config_path)
    ids = IdFactory(config.repository.url)

    history = GitHistory.open(str(checkout), repository_url=config.repository.url)
    try:
        selection = history.select(
            config.repository.anchor,
            config.repository.window,
            max_depth=config.git.max_depth,
        )
        index = history.index(selection)
    finally:
        history.close()
    anchor_ids = {
        s.snapshot_id for s in index.snapshots if s.commit_sha == config.repository.anchor
    }
    subset = index.model_copy(
        update={"snapshots": tuple(s for s in index.snapshots if s.snapshot_id in anchor_ids)}
    )

    history = GitHistory.open(str(checkout), repository_url=config.repository.url)
    try:
        content = ContentExtractor.from_history(history).extract(subset)
    finally:
        history.close()

    discovery = GitHubDiscoverer(
        config.repository,
        config.github,
        cache=EvidenceCache(cache, offline=True),
        credentials=GitHubCredentials.from_env(config.github),
    ).run()

    known_items = {
        item.number: ids.work_item("github", item.number) for item in discovery.work_items
    }
    known_commits = {c.sha for c in (*selection.selected_commits, *selection.boundary_commits)}
    for pull in discovery.pull_requests:
        known_commits.update(
            [pull.merge_commit_sha, pull.head_sha, pull.base_sha, *(c.sha for c in pull.commits)]
        )
    known_files = {s.path for s in content.snapshots}

    texts = []
    for item in discovery.work_items:
        texts.append(
            (
                known_items[item.number],
                item.title,
                f"issue:{item.number}:title",
                item.url,
            )
        )
        if item.body:
            texts.append(
                (
                    known_items[item.number],
                    item.body,
                    f"issue:{item.number}:body",
                    item.url,
                )
            )
    for record in (*selection.selected_commits, *selection.boundary_commits):
        texts.append(
            (
                ids.commit(record.sha),
                record.message,
                f"commit:{record.sha}",
                record.source_url,
            )
        )
    text_report = resolve_textual_links(
        texts,
        ids=ids,
        items=known_items,
        commits=known_commits,
        files=known_files,
        repository=config.repository.full_name,
        run_id=run_id,
        horizon=horizon,
    )
    provider_report = resolve_provider_links(
        discovery, index, ids=ids, run_id=run_id, horizon=horizon
    )

    labeler = DeterministicLabeler(config.labeling)
    registry = seed_registry(at=horizon)
    file_features = [
        extract_snapshot_features(
            snap, content.content_for(snap.snapshot_id), subject_id=snap.snapshot_id
        )
        for snap in content.snapshots
    ]
    for features in file_features:
        got = labeler.assign(
            features,
            registry,
            subject_id=features.subject_id,
            run_id=run_id,
            info_horizon=horizon,
        )
        proposed = got.result.value["proposed_name"]
        if got.action == "propose" and registry.lookup(proposed) is None:
            registry, _ = registry.register(
                got.result.value["proposed_name"],
                at=horizon,
                created_by=run_id,
                ids=ids,
                description=features.text(),
            )
    item_assignments, file_assignments = {}, {}
    for item in discovery.work_items:
        workflow = extract_work_item_features(item, subject_id=f"workitem:github:{item.number}")
        item_assignments[f"workitem:github:{item.number}"] = [
            labeler.assign(
                workflow,
                registry,
                subject_id=workflow.subject_id,
                run_id=run_id,
                info_horizon=horizon,
            )
        ]
    for features in file_features:
        file_assignments[features.subject_id] = [
            labeler.assign(
                features,
                registry,
                subject_id=features.subject_id,
                run_id=run_id,
                info_horizon=horizon,
            )
        ]
    topic_report = infer_topical_links(
        item_assignments, file_assignments, ids=ids, run_id=run_id, horizon=horizon
    )
    links = [
        *text_report.links,
        *provider_report.links,
        *topic_report.links,
    ]
    assignments = [
        assignment
        for mapping in (item_assignments, file_assignments)
        for group in mapping.values()
        for assignment in group
    ]
    topic_names = {
        assignment.topic_id: assignment.topic_name or assignment.topic_id
        for group in list(item_assignments.values()) + list(file_assignments.values())
        for assignment in group
        if assignment.topic_id
    }
    gaps = (
        *selection.gaps,
        *index.gaps,
        *discovery.gaps,
        *content.gaps,
        *text_report.gaps,
        *provider_report.gaps,
        *topic_report.gaps,
    )
    return SliceData(
        config=config,
        ids=ids,
        selection=selection,
        index=index,
        discovery=discovery,
        content=content,
        text_report=text_report,
        provider_report=provider_report,
        topic_report=topic_report,
        links=tuple(links),
        assignments=tuple(assignments),
        item_assignments=item_assignments,
        file_assignments=file_assignments,
        known_items=known_items,
        topic_names=topic_names,
        gaps=tuple(gaps),
    )
