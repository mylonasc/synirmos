"""Pure captured Git/GitHub/link projections into the shared neutral write path."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TypeVar

from ...core.contracts import contract_id, json_fingerprint
from ...core.graph import (
    ApprovalStatus,
    EntityValue,
    EntityWrite,
    GraphProfile,
    Properties,
    RelationshipValue,
    RelationshipWrite,
    VersionIntent,
    Visibility,
    WriteContext,
)
from ...core.ids import IdFactory, stable_id
from ...core.models import CoverageGap, CoverageStatus, ensure_utc
from ...core.temporal import RevisionTiming, ValidInterval
from ...processing.linking import LinkRecord
from ...sources.git import CommitRecord, GitIndex
from ...sources.github import GitHubDiscovery
from ..batches import MappingItem
from ..repository import (
    CHILD_OF,
    HAS_LABEL,
    MEMBER_OF,
    MERGED_AS,
    OF_FILE,
    PARENT_COMMIT,
    TIP_OF,
    repository_profile,
)

T = TypeVar("T", EntityValue, RelationshipValue)


def _commits(index: GitIndex) -> dict[str, CommitRecord]:
    records = {}
    for record in (*index.selection.selected_commits, *index.selection.boundary_commits):
        if record.sha in records and records[record.sha] != record:
            raise ValueError("Conflicting immutable commit records in the captured selection")
        records[record.sha] = record
    return records


@dataclass(frozen=True)
class RepositoryMapper:
    """Source specialization, not acquisition, persistence or write authority.

    Output is ordered entities-before-edges and never requires synthetic endpoint
    nodes. Approval is explicit application input, still checked by writer policy.
    Git needs the persisted capture clock; mutable GitHub fields use their actual
    observation clocks, not creation/merge times as information horizons.
    """

    ids: IdFactory
    approval: ApprovalStatus = ApprovalStatus.PROPOSED
    profile: GraphProfile = field(default_factory=repository_profile)

    @property
    def collection_id(self) -> str:
        return contract_id("collection", self.ids.repository_id, "repository")

    def source_instance(self, origin: str) -> str:
        return contract_id("source", self.ids.repository_id, origin)

    def context(self, *, run_id: str, capture_id: str) -> WriteContext:
        return WriteContext(
            run_id=run_id,
            operation_id=contract_id(
                "operation", self.ids.repository_id, self.profile.fingerprint, capture_id
            ),
            mapping=self.profile.mapping,
            profile_fingerprint=self.profile.fingerprint,
        )

    def _visibility(self, origin: str, timing: RevisionTiming) -> Visibility:
        return Visibility(
            source_instance=self.source_instance(origin),
            collection_ids=(self.collection_id,),
            approval=self.approval,
            timing=timing,
        )

    @staticmethod
    def _timing(valid_from: datetime, observed_at: datetime) -> RevisionTiming:
        return RevisionTiming(
            valid=ValidInterval(start=valid_from),
            observed_at=observed_at,
            info_horizon=observed_at,
        )

    def _write(self, value: T) -> EntityWrite | RelationshipWrite:
        payload = value.model_dump(mode="json")
        intent = VersionIntent(
            version_key=contract_id(
                "intent",
                "repository-mapper-v2",
                self.profile.fingerprint,
                json_fingerprint(payload),
            )
        )
        model = EntityWrite if isinstance(value, EntityValue) else RelationshipWrite
        return model.model_validate(payload | {"intent": intent})

    def _node(self, logical_id, label, properties, *, origin, native_id, timing, evidence=()):
        return self._write(
            EntityValue(
                entity_id=logical_id,
                labels=(label,),
                properties=Properties(
                    properties | {"source_origin": origin, "source_native_id": native_id}
                ),
                visibility=self._visibility(origin, timing),
                evidence_ids=evidence,
            )
        )

    def _edge(
        self,
        edge_id,
        predicate,
        source,
        target,
        properties,
        *,
        origin,
        native_id,
        timing,
        evidence=(),
    ):
        return self._write(
            RelationshipValue(
                relationship_id=edge_id,
                predicate_id=predicate,
                source_id=source,
                target_id=target,
                properties=Properties(
                    properties | {"source_origin": origin, "source_native_id": native_id}
                ),
                visibility=self._visibility(origin, timing),
                evidence_ids=evidence,
            )
        )

    def _gap(self, *ids: str) -> CoverageGap:
        return CoverageGap(
            code="graph-endpoint-out-of-selection",
            status=CoverageStatus.PARTIAL,
            message="Captured relation omitted: an endpoint is absent from the selected projection",
            source="repository-mapping",
            source_ids=tuple(ids),
        )

    def entity_ids(self, index: GitIndex, discovery: GitHubDiscovery) -> frozenset[str]:
        commits = _commits(index)
        snapshots = [entry for entry in index.snapshots if entry.commit_sha in commits]
        return frozenset(
            [self.ids.commit(sha) for sha in commits]
            + [entry.snapshot_id for entry in snapshots]
            + [self.ids.file(entry.path) for entry in snapshots]
            + [self.ids.branch(branch.name) for branch in index.branches]
            + [self.ids.work_item("github", item.number) for item in discovery.work_items]
            + [self.ids.provider_label("github", name) for name in self._labels(discovery)]
        )

    def git(
        self,
        index: GitIndex,
        *,
        captured_at: datetime,
        availability: Mapping[str, RevisionTiming] | None = None,
    ) -> Iterator[MappingItem]:
        """Historical Git availability is opt-in, source-verified application input.

        A commit timestamp/hash alone is not a historical availability proof. The
        default is capture-time knowledge. Explicit timings must match capture,
        validity and core evidence rules; construction is not authentication.
        """
        captured_at = ensure_utc(captured_at)
        commits = _commits(index)
        timings = {}
        for sha, record in commits.items():
            timing = (availability or {}).get(sha) or self._timing(record.committed_at, captured_at)
            if timing.observed_at != captured_at or timing.valid != ValidInterval(
                start=record.committed_at
            ):
                raise ValueError(
                    "Git availability must match the captured revision's observation and validity"
                )
            timings[sha] = timing
            yield self._node(
                self.ids.commit(sha),
                "Commit",
                {
                    "sha": sha,
                    "message": record.message,
                    "author_name": record.author_name,
                    "author_email": record.author_email,
                    "committed_at": record.committed_at.isoformat(),
                    "parents": list(record.parents),
                    "is_merge": record.is_merge,
                    "tree_sha": record.tree_sha,
                    "source_url": record.source_url,
                },
                origin="git",
                native_id=sha,
                timing=timing,
                evidence=(self.ids.evidence("git", sha, record.source_url),),
            )
        yield from self._git_content_nodes(index, commits, timings, captured_at)
        yield from self._git_edges(index, commits, timings, captured_at)

    def _git_content_nodes(self, index, commits, timings, captured_at):
        files = {}
        for entry in index.snapshots:
            if entry.commit_sha not in commits:
                yield self._gap(entry.snapshot_id, self.ids.commit(entry.commit_sha))
                continue
            timing = timings[entry.commit_sha]
            yield self._node(
                entry.snapshot_id,
                "Snapshot",
                {
                    "commit_sha": entry.commit_sha,
                    "path": entry.path,
                    "object_id": entry.object_id,
                    "content_status": entry.content_status,
                    "is_baseline": entry.is_baseline,
                    "source_url": entry.source_url,
                },
                origin="git",
                native_id=f"{entry.commit_sha}:{entry.path}",
                timing=timing,
                evidence=(self.ids.evidence("git", entry.commit_sha, entry.source_url),),
            )
            if entry.path not in files or timing.valid.start < files[entry.path].valid.start:
                files[entry.path] = timing
        for path, timing in sorted(files.items()):
            yield self._node(
                self.ids.file(path),
                "File",
                {"path": path},
                origin="git",
                native_id=path,
                timing=timing,
            )
        branch_time = self._timing(captured_at, captured_at)
        for branch in index.branches:
            yield self._node(
                self.ids.branch(branch.name),
                "Branch",
                {
                    "name": branch.name,
                    "ref": branch.ref,
                    "tip_sha": branch.tip_sha,
                    "contains_anchor": branch.contains_anchor,
                    "source": branch.source,
                },
                origin="git",
                native_id=branch.name,
                timing=branch_time,
            )

    def _git_edges(self, index, commits, timings, captured_at):
        branch_time = self._timing(captured_at, captured_at)
        for sha, record in commits.items():
            for parent in record.parents:
                if parent not in commits:
                    yield self._gap(self.ids.commit(sha), self.ids.commit(parent))
                    continue
                yield self._edge(
                    stable_id("edge", self.ids.repository_id, PARENT_COMMIT, sha, parent),
                    PARENT_COMMIT,
                    self.ids.commit(sha),
                    self.ids.commit(parent),
                    {},
                    origin="git",
                    native_id=f"{sha}:{parent}",
                    timing=timings[sha],
                    evidence=(self.ids.evidence("git", sha, record.source_url),),
                )
        for entry in index.snapshots:
            if entry.commit_sha not in commits:
                continue
            for predicate, target in (
                (MEMBER_OF, self.ids.commit(entry.commit_sha)),
                (OF_FILE, self.ids.file(entry.path)),
            ):
                yield self._edge(
                    stable_id("edge", self.ids.repository_id, predicate, entry.snapshot_id),
                    predicate,
                    entry.snapshot_id,
                    target,
                    {},
                    origin="git",
                    native_id=f"{entry.commit_sha}:{entry.path}:{predicate}",
                    timing=timings[entry.commit_sha],
                    evidence=(self.ids.evidence("git", entry.commit_sha, entry.source_url),),
                )
        for branch in index.branches:
            if branch.tip_sha not in commits:
                yield self._gap(self.ids.branch(branch.name), self.ids.commit(branch.tip_sha))
                continue
            yield self._edge(
                stable_id("edge", self.ids.repository_id, TIP_OF, branch.name, branch.tip_sha),
                TIP_OF,
                self.ids.branch(branch.name),
                self.ids.commit(branch.tip_sha),
                {"contains_anchor": branch.contains_anchor},
                origin="git",
                native_id=f"{branch.name}:{branch.tip_sha}",
                timing=branch_time,
            )

    @staticmethod
    def _labels(discovery: GitHubDiscovery) -> dict:
        labels = {}
        for label in discovery.provider_labels:
            if label.name in labels and labels[label.name] != label:
                raise ValueError("Conflicting label catalog observations")
            labels[label.name] = label
        for assignment in discovery.label_assignments:
            labels.setdefault(assignment.label_name, None)
        return labels

    def github(
        self, discovery: GitHubDiscovery, *, commit_ids: Collection[str] = ()
    ) -> Iterator[MappingItem]:
        yield from self._github_nodes(discovery)
        yield from self._github_memberships(discovery)
        yield from self._github_merges(discovery, commit_ids)

    def _github_nodes(self, discovery):
        for item in discovery.work_items:
            yield self._node(
                self.ids.work_item("github", item.number),
                "WorkItem",
                {
                    "number": item.number,
                    "kind": item.kind,
                    "title": item.title,
                    "body": item.body,
                    "state": item.state,
                    "author": item.author,
                    "created_at": item.created_at.isoformat(),
                    "updated_at": item.updated_at.isoformat(),
                    "closed_at": item.closed_at.isoformat() if item.closed_at else None,
                    "url": item.url,
                    "labels": list(item.labels),
                    "source_hash": item.source_hash,
                },
                origin="github",
                native_id=str(item.number),
                timing=self._timing(item.observed_at, item.observed_at),
                evidence=(self.ids.evidence("github", str(item.number), item.url),),
            )
        by_label = defaultdict(list)
        for assignment in discovery.label_assignments:
            by_label[assignment.label_name].append(assignment)
        for name, label in self._labels(discovery).items():
            assignments = by_label[name]
            valid_from = (
                discovery.observed_at
                if label is not None
                else min(a.observed_at for a in assignments)
            )
            observed = max([valid_from, *(a.observed_at for a in assignments)])
            properties = {"name": name, "provider": "github"}
            if label is not None:
                properties.update(color=label.color, description=label.description)
            yield self._node(
                self.ids.provider_label("github", name),
                "ProviderLabel",
                properties,
                origin="github",
                native_id=f"label:{name}",
                timing=self._timing(valid_from, observed),
                evidence=tuple(a.evidence_id for a in assignments),
            )

    def _github_memberships(self, discovery):
        items = {item.number for item in discovery.work_items}
        for assignment in discovery.label_assignments:
            if assignment.work_item_number not in items:
                yield self._gap(self.ids.work_item("github", assignment.work_item_number))
                continue
            yield self._edge(
                stable_id(
                    "edge",
                    self.ids.repository_id,
                    HAS_LABEL,
                    assignment.work_item_number,
                    assignment.label_name,
                ),
                HAS_LABEL,
                self.ids.work_item("github", assignment.work_item_number),
                self.ids.provider_label("github", assignment.label_name),
                {},
                origin="github",
                native_id=f"{assignment.work_item_number}:{assignment.label_name}",
                timing=self._timing(assignment.observed_at, assignment.observed_at),
                evidence=(assignment.evidence_id,),
            )
        for edge in discovery.hierarchy_edges:
            if (
                not edge.in_scope
                or edge.parent_number not in items
                or edge.child_number not in items
            ):
                yield self._gap(
                    self.ids.work_item("github", edge.child_number),
                    self.ids.work_item("github", edge.parent_number),
                )
                continue
            yield self._edge(
                edge.evidence_id,
                CHILD_OF,
                self.ids.work_item("github", edge.child_number),
                self.ids.work_item("github", edge.parent_number),
                {"relation": edge.relation},
                origin="github",
                native_id=f"{edge.parent_number}:{edge.child_number}",
                timing=self._timing(discovery.observed_at, discovery.observed_at),
                evidence=(edge.evidence_id,),
            )

    def _github_merges(self, discovery, commit_ids):
        items = {item.number for item in discovery.work_items}
        for pull in discovery.pull_requests:
            if not pull.merged or not pull.merge_commit_sha:
                continue
            source, target = (
                self.ids.work_item("github", pull.number),
                self.ids.commit(pull.merge_commit_sha),
            )
            if pull.number not in items or target not in commit_ids:
                yield self._gap(source, target)
                continue
            yield self._edge(
                stable_id(
                    "edge", self.ids.repository_id, MERGED_AS, pull.number, pull.merge_commit_sha
                ),
                MERGED_AS,
                source,
                target,
                {
                    "merge_commit_sha": pull.merge_commit_sha,
                    "head_sha": pull.head_sha,
                    "base_sha": pull.base_sha,
                },
                origin="github",
                native_id=f"{pull.number}:merged",
                timing=self._timing(pull.merged_at or discovery.observed_at, discovery.observed_at),
                evidence=(self.ids.evidence("github", str(pull.number), pull.url),),
            )

    def links(
        self, links: Iterable[LinkRecord], *, observed_at: datetime, entity_ids: Collection[str]
    ) -> Iterator[MappingItem]:
        observed_at = ensure_utc(observed_at)
        for link in links:
            if link.source_id not in entity_ids or link.target_id not in entity_ids:
                yield self._gap(link.source_id, link.target_id)
                continue
            if ensure_utc(link.info_horizon) > observed_at:
                raise ValueError("Link input knowledge horizon cannot follow its observation")
            properties = {
                "confidence": link.confidence,
                "rationale": link.rationale,
                "method": link.method,
                "analysis_info_horizon": link.info_horizon.isoformat(),
            }
            if link.association is not None:
                properties["association"] = link.association
            yield self._edge(
                link.link_id,
                link.relation,
                link.source_id,
                link.target_id,
                properties,
                origin="linking",
                native_id=link.link_id,
                timing=self._timing(link.info_horizon, observed_at),
                evidence=tuple(ref.evidence_id for ref in link.evidence),
            )
