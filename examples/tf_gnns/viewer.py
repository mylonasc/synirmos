"""Offline interactive viewer payload for the pinned tf_gnns slice.

Builds a bounded, time-normalized node/edge document from already-collected
adapter outputs (no network, no models, no graph database) and renders an
interactive D3 force-directed page whose x-axis is time-biased, following the
original ``gestaltdb-examples/repo-history`` viewer: anchor pulls every node
toward the mid-time center, a second force spreads nodes left/right with
strength growing from mid-time, and hierarchy tiers pull kinds toward their
lane. Snapshot occurrences aggregate to their file; ``workitem:github:N``
subjects canonicalize to work-item nodes. Truncations are reported as
omissions. D3 loads from CDN with an offline raw-data table fallback.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

__all__ = [
    "D3_CDN_URL",
    "VIEWER_FORMAT",
    "build_viewer_payload",
    "render_viewer_html",
]

VIEWER_FORMAT = "repository-viewer-v1"
D3_CDN_URL = "https://cdn.jsdelivr.net/npm/d3@7"

HIERARCHICAL_RELATIONS = {
    "PARENT_COMMIT",
    "TIP_OF",
    "HAS_LABEL",
    "CHILD_OF",
    "HAS_BRANCH",
    "HAS_SECTION",
    "HAS_SYMBOL",
    "MERGED_AS",
    "TOUCHES",
    "CHANGES",
    "BELONGS_TO",
}


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _ensure_utc(value: datetime) -> datetime:
    from synirmos.core.models import ensure_utc

    return ensure_utc(value)


def _module_of(path: str) -> str | None:
    from synirmos.processing.repository.content import module_name

    try:
        return module_name(path)
    except Exception:
        return None


class _Assembly:
    """Bounded node/edge accumulation with omission accounting."""

    def __init__(self, *, max_nodes: int, max_edges: int) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []
        self.omitted: dict[str, int] = {}
        self.max_nodes = max_nodes
        self.max_edges = max_edges

    def add_node(self, node: dict[str, Any]) -> bool:
        if node["id"] in self.nodes:
            return True
        if len(self.nodes) >= self.max_nodes:
            self.omitted[node["kind"]] = self.omitted.get(node["kind"], 0) + 1
            return False
        self.nodes[node["id"]] = node
        return True

    def add_edge(self, edge: dict[str, Any]) -> None:
        if len(self.edges) >= self.max_edges:
            self.omitted["edges"] = self.omitted.get("edges", 0) + 1
            return
        self.edges.append(edge)


def _prov(run_id: str, horizon: datetime, method: str) -> dict[str, str]:
    return {"method": method, "run_id": run_id, "horizon": horizon.isoformat()}


@dataclass
class _Ctx:
    assembly: _Assembly
    ids: Any
    index: Any
    discovery: Any
    content: Any
    config: Any
    run_id: str
    horizon: datetime
    max_files: int = 150
    max_sections: int = 200
    max_symbols: int = 200
    max_topics: int = 80
    max_diffs: int = 300
    commits: dict[str, Any] = field(default_factory=dict)
    commit_times: dict[str, Any] = field(default_factory=dict)
    canonical_id: dict[str, str] = field(default_factory=dict)
    kept_file_ids: set[str] = field(default_factory=set)

    def canonical(self, endpoint: str) -> str:
        return self.canonical_id.get(endpoint, endpoint)


def _add_commits(ctx: _Ctx) -> None:
    for record in (*ctx.index.selection.selected_commits, *ctx.index.selection.boundary_commits):
        ctx.commits[record.sha] = record
    ctx.commit_times = {sha: record.committed_at for sha, record in ctx.commits.items()}
    for sha in sorted(ctx.commits):
        record = ctx.commits[sha]
        ctx.assembly.add_node(
            {
                "id": ctx.ids.commit(sha),
                "kind": "Commit",
                "label": f"{sha[:8]} {record.message.splitlines()[0][:30]}"
                if record.message
                else sha[:8],
                "title": record.message,
                "time": _iso(record.committed_at),
                "props": {
                    "sha": sha,
                    "message": record.message.splitlines()[0][:120] if record.message else "",
                    "committed_at": _iso(record.committed_at),
                    "is_merge": record.is_merge,
                    "url": record.source_url,
                },
                "prov": _prov(ctx.run_id, ctx.horizon, "git-history"),
            }
        )
        for parent in record.parents:
            if parent in ctx.commits:
                ctx.assembly.add_edge(
                    {
                        "source": ctx.ids.commit(sha),
                        "target": ctx.ids.commit(parent),
                        "relation": "PARENT_COMMIT",
                        "hierarchical": True,
                        "inferred": False,
                        "rationale": "Recorded Git parent.",
                        "evidence": 1,
                    }
                )


def _add_work_items(ctx: _Ctx) -> None:
    for item in ctx.discovery.work_items:
        ctx.assembly.add_node(
            {
                "id": ctx.ids.work_item("github", item.number),
                "kind": "WorkItem",
                "label": f"#{item.number} {item.title[:34]}",
                "title": item.title,
                "time": _iso(item.created_at),
                "props": {
                    "number": item.number,
                    "kind": item.kind,
                    "state": item.state,
                    "url": item.url,
                },
                "prov": _prov(ctx.run_id, ctx.horizon, "github-discovery"),
            }
        )


def _add_branches_and_repo(ctx: _Ctx) -> None:
    for branch in sorted(ctx.index.branches, key=lambda entry: entry.name):
        tip_time = ctx.commit_times.get(branch.tip_sha)
        ctx.assembly.add_node(
            {
                "id": ctx.ids.branch(branch.name),
                "kind": "Branch",
                "label": branch.name,
                "title": f"{branch.ref} @ {branch.tip_sha[:8]}",
                "time": _iso(tip_time),
                "props": {
                    "name": branch.name,
                    "ref": branch.ref,
                    "tip_sha": branch.tip_sha,
                    "source": branch.source,
                },
                "prov": _prov(ctx.run_id, ctx.horizon, "git-history"),
            }
        )
        if branch.tip_sha in ctx.commits:
            ctx.assembly.add_edge(
                {
                    "source": ctx.ids.branch(branch.name),
                    "target": ctx.ids.commit(branch.tip_sha),
                    "relation": "TIP_OF",
                    "hierarchical": True,
                    "inferred": False,
                    "rationale": "Observed branch tip.",
                    "evidence": 0,
                }
            )
    ctx.assembly.add_node(
        {
            "id": ctx.ids.repository_id,
            "kind": "Repository",
            "label": ctx.config.repository.full_name,
            "title": ctx.config.repository.full_name,
            "time": None,
            "props": {"url": ctx.config.repository.url, "anchor": ctx.config.repository.anchor},
            "prov": _prov(ctx.run_id, ctx.horizon, "git-history"),
        }
    )
    for branch in sorted(ctx.index.branches, key=lambda entry: entry.name):
        ctx.assembly.add_edge(
            {
                "source": ctx.ids.repository_id,
                "target": ctx.ids.branch(branch.name),
                "relation": "HAS_BRANCH",
                "hierarchical": True,
                "inferred": False,
                "rationale": f"Observed branch {branch.name!r}.",
                "evidence": 0,
            }
        )


def _subject_clocks(ctx: _Ctx) -> dict[str, datetime]:
    clocks: dict[str, datetime] = {}
    for snap in ctx.content.snapshots:
        moment = ctx.commit_times.get(snap.commit_sha)
        if moment is not None:
            clocks[snap.snapshot_id] = moment
    for item in ctx.discovery.work_items:
        clocks[f"workitem:github:{item.number}"] = item.created_at
        clocks[ctx.ids.work_item("github", item.number)] = item.created_at
    for sha, moment in ctx.commit_times.items():
        clocks[sha] = moment
        clocks[ctx.ids.commit(sha)] = moment
    return clocks


def _add_topics(ctx: _Ctx, data: Any, clocks: dict[str, datetime]) -> None:
    topic_names: dict[str, str] = dict(data.topic_names)
    topic_moments: dict[str, list[datetime]] = {}
    for assignment in data.assignments:
        if assignment.kind != "derived" or assignment.topic_id is None:
            continue
        topic_names.setdefault(assignment.topic_id, assignment.topic_name or assignment.topic_id)
        moment = clocks.get(str(assignment.subject_id))
        topic_moments.setdefault(assignment.topic_id, []).append(
            moment if moment is not None else ctx.horizon
        )
    kept = 0
    for topic_id in sorted(topic_names):
        if kept >= ctx.max_topics:
            ctx.assembly.omitted["topic"] = ctx.assembly.omitted.get("topic", 0) + 1
            continue
        first_seen = min(topic_moments.get(topic_id, [ctx.horizon]))
        if ctx.assembly.add_node(
            {
                "id": topic_id,
                "kind": "Topic",
                "label": topic_names[topic_id][-30:],
                "title": topic_names[topic_id],
                "time": _iso(first_seen),
                "props": {"topic_id": topic_id},
                "prov": _prov(ctx.run_id, ctx.horizon, "deterministic-tfidf-labeler"),
            }
        ):
            kept += 1


def _referenced_files(ctx: _Ctx, data: Any) -> tuple[dict[str, str], set[str]]:
    path_of_id = {ctx.ids.file(snap.path): snap.path for snap in ctx.content.snapshots}
    for entry in ctx.index.snapshots:
        path_of_id.setdefault(ctx.ids.file(entry.path), entry.path)
    referenced = {ctx.ids.file(snap.path) for snap in ctx.content.snapshots}
    for link in data.links:
        for endpoint in (str(link.source_id), str(link.target_id)):
            target = ctx.canonical(endpoint)
            if target.startswith("file:"):
                referenced.add(target)
    return path_of_id, referenced


def _add_files(ctx: _Ctx, data: Any) -> None:
    path_of_id, referenced = _referenced_files(ctx, data)
    file_times: dict[str, list[datetime]] = {}
    for snap in ctx.content.snapshots:
        moment = ctx.commit_times.get(snap.commit_sha)
        if moment is not None:
            file_times.setdefault(ctx.ids.file(snap.path), []).append(moment)
    changes_by_path: dict[str, list[tuple[datetime, str, str]]] = {}
    for change in ctx.index.changes:
        moment = ctx.commit_times.get(change.commit_sha)
        if moment is not None:
            changes_by_path.setdefault(change.path, []).append(
                (moment, change.commit_sha, change.status)
            )
    kept = 0
    for file_id in sorted(referenced):
        path = path_of_id.get(file_id)
        if path is None:
            continue
        if kept >= ctx.max_files:
            ctx.assembly.omitted["file"] = ctx.assembly.omitted.get("file", 0) + 1
            continue
        moments = file_times.get(file_id, [])
        first_seen = min(moments) if moments else None
        history = sorted(set(changes_by_path.get(path, [])))
        candidates = [s for s in ctx.content.snapshots if s.path == path]
        latest = max(
            candidates, key=lambda s: ctx.commit_times.get(s.commit_sha, ctx.horizon), default=None
        )
        language = None
        if latest is not None:
            parsed = ctx.content.content_for(latest.snapshot_id)
            language = parsed.language if parsed is not None else None
        if ctx.assembly.add_node(
            {
                "id": file_id,
                "kind": "File",
                "label": path.rsplit("/", 1)[-1][-34:],
                "title": path,
                "time": _iso(first_seen),
                "language": language,
                "props": {
                    "path": path,
                    "language": language,
                    "history": [
                        {"at": moment.isoformat(), "commit": sha, "status": status}
                        for moment, sha, status in history
                    ],
                    "preview": "",
                },
                "prov": _prov(ctx.run_id, ctx.horizon, "linking"),
            }
        ):
            kept += 1
            ctx.kept_file_ids.add(file_id)


def _add_sections(ctx: _Ctx) -> None:
    kept = 0
    for section in sorted(ctx.content.sections, key=lambda s: (s.commit_sha, s.path, s.ordinal)):
        file_id = ctx.ids.file(section.path)
        if file_id not in ctx.kept_file_ids:
            continue
        if kept >= ctx.max_sections:
            ctx.assembly.omitted["section"] = ctx.assembly.omitted.get("section", 0) + 1
            continue
        section_id = ctx.ids.section(section.commit_sha, section.path, section.ordinal)
        if ctx.assembly.add_node(
            {
                "id": section_id,
                "kind": "Section",
                "label": (section.heading or f"L{section.start_line}-{section.end_line}")[-34:],
                "title": section.heading or section.section_id,
                "time": _iso(ctx.commit_times.get(section.commit_sha)),
                "props": {
                    "path": section.path,
                    "lines": [section.start_line, section.end_line],
                    "offsets": [section.start_offset, section.end_offset],
                    "source_url": section.source_url,
                },
                "prov": _prov(ctx.run_id, ctx.horizon, "content-parser"),
            }
        ):
            kept += 1
            ctx.assembly.add_edge(
                {
                    "source": file_id,
                    "target": section_id,
                    "relation": "HAS_SECTION",
                    "hierarchical": True,
                    "inferred": False,
                    "rationale": "Parsed document section.",
                    "evidence": 0,
                }
            )


def _add_symbols_imports(ctx: _Ctx) -> None:
    local_roots = {
        module.split(".")[0]
        for snap in ctx.content.snapshots
        for module in [_module_of(snap.path)]
        if module is not None
    }
    kept = 0
    for snap in sorted(ctx.content.snapshots, key=lambda s: (s.commit_sha, s.path)):
        file_id = ctx.ids.file(snap.path)
        if file_id not in ctx.kept_file_ids:
            continue
        parsed = ctx.content.content_for(snap.snapshot_id)
        if parsed is None or parsed.code is None:
            continue
        for symbol in sorted(parsed.code.symbols, key=lambda s: (s.line, s.qualname)):
            if kept >= ctx.max_symbols:
                ctx.assembly.omitted["symbol"] = ctx.assembly.omitted.get("symbol", 0) + 1
                break
            symbol_id = f"{file_id}::symbol::{symbol.qualname}::{symbol.line}"
            if ctx.assembly.add_node(
                {
                    "id": symbol_id,
                    "kind": "Symbol",
                    "label": symbol.qualname[-34:],
                    "title": f"{symbol.kind} {symbol.qualname}",
                    "time": _iso(ctx.commit_times.get(snap.commit_sha)),
                    "props": {
                        "qualname": symbol.qualname,
                        "symbol_kind": symbol.kind,
                        "path": snap.path,
                        "lines": [symbol.line, symbol.end_line],
                    },
                    "prov": _prov(ctx.run_id, ctx.horizon, "content-parser"),
                }
            ):
                kept += 1
                ctx.assembly.add_edge(
                    {
                        "source": file_id,
                        "target": symbol_id,
                        "relation": "HAS_SYMBOL",
                        "hierarchical": True,
                        "inferred": False,
                        "rationale": "Parsed code definition.",
                        "evidence": 0,
                    }
                )
        for record in sorted(
            parsed.code.imports,
            key=lambda r: ((r.module or r.names[0] if r.names else ""), r.level),
        ):
            module = record.module
            if module is None:
                if record.kind == "import" and record.names:
                    module = record.names[0].split(".")[0]
                else:
                    ctx.assembly.omitted["relative-import"] = (
                        ctx.assembly.omitted.get("relative-import", 0) + 1
                    )
                    continue
            assembly_add = ctx.assembly.add_node(
                {
                    "id": f"module:{module}",
                    "kind": "Module",
                    "label": module,
                    "title": module,
                    "time": None,
                    "props": {
                        "module": module,
                        "external": module.split(".")[0] not in local_roots,
                    },
                    "prov": _prov(ctx.run_id, ctx.horizon, "content-parser"),
                }
            )
            assert assembly_add is not None
            ctx.assembly.add_edge(
                {
                    "source": file_id,
                    "target": f"module:{module}",
                    "relation": "IMPORTS",
                    "hierarchical": False,
                    "inferred": False,
                    "rationale": f"Observed import (level {record.level}).",
                    "evidence": 0,
                }
            )


def _add_diffs(ctx: _Ctx) -> None:
    kept = 0
    for change in sorted(ctx.index.changes, key=lambda c: (c.commit_sha, c.path)):
        if kept >= ctx.max_diffs:
            ctx.assembly.omitted["diff"] = ctx.assembly.omitted.get("diff", 0) + 1
            continue
        file_id = ctx.ids.file(change.path)
        if file_id not in ctx.kept_file_ids:
            continue
        diff_id = f"diff:{change.commit_sha[:12]}:{change.path}"
        if ctx.assembly.add_node(
            {
                "id": diff_id,
                "kind": "Diff",
                "label": f"{change.path.rsplit('/', 1)[-1]}@{change.commit_sha[:8]}",
                "title": f"{change.path} [{change.status}]",
                "time": _iso(ctx.commit_times.get(change.commit_sha)),
                "props": {
                    "path": change.path,
                    "commit_sha": change.commit_sha,
                    "status": change.status,
                    "old_path": change.old_path,
                },
                "prov": _prov(ctx.run_id, ctx.horizon, "git-history"),
            }
        ):
            kept += 1
            ctx.assembly.add_edge(
                {
                    "source": ctx.ids.commit(change.commit_sha),
                    "target": diff_id,
                    "relation": "TOUCHES",
                    "hierarchical": True,
                    "inferred": False,
                    "rationale": "Recorded file change.",
                    "evidence": 0,
                }
            )
            ctx.assembly.add_edge(
                {
                    "source": diff_id,
                    "target": file_id,
                    "relation": "CHANGES",
                    "hierarchical": True,
                    "inferred": False,
                    "rationale": "Diff changes the file.",
                    "evidence": 0,
                }
            )


def _add_folders(ctx: _Ctx) -> None:
    folder_moments: dict[str, list[datetime]] = {}
    for snap in ctx.content.snapshots:
        moment = ctx.commit_times.get(snap.commit_sha)
        if moment is None:
            continue
        parts = snap.path.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            folder_moments.setdefault("/".join(parts[:depth]), []).append(moment)
    folder_ids: dict[str, str] = {}
    for folder in sorted(folder_moments):
        folder_id = f"folder:{folder}"
        if ctx.assembly.add_node(
            {
                "id": folder_id,
                "kind": "Folder",
                "label": folder[-34:],
                "title": folder,
                "time": _iso(min(folder_moments[folder])),
                "props": {"path": folder},
                "prov": _prov(ctx.run_id, ctx.horizon, "git-history"),
            }
        ):
            folder_ids[folder] = folder_id
    for file_id in sorted(ctx.kept_file_ids):
        node = ctx.assembly.nodes[file_id]
        parts = node["props"]["path"].split("/")[:-1]
        if parts and "/".join(parts) in folder_ids:
            ctx.assembly.add_edge(
                {
                    "source": file_id,
                    "target": folder_ids["/".join(parts)],
                    "relation": "BELONGS_TO",
                    "hierarchical": True,
                    "inferred": False,
                    "rationale": "File directory grouping.",
                    "evidence": 0,
                }
            )
    for folder, folder_id in sorted(folder_ids.items()):
        parent = "/".join(folder.split("/")[:-1])
        target = folder_ids.get(parent, ctx.ids.repository_id)
        ctx.assembly.add_edge(
            {
                "source": folder_id,
                "target": target,
                "relation": "BELONGS_TO",
                "hierarchical": True,
                "inferred": False,
                "rationale": "Folder nesting.",
                "evidence": 0,
            }
        )


def _add_assignment_edges(ctx: _Ctx, data: Any) -> None:
    for assignment in sorted(
        data.assignments, key=lambda a: (str(a.subject_id), str(a.topic_id or ""))
    ):
        if assignment.kind != "derived" or assignment.topic_id is None:
            continue
        if assignment.topic_id not in ctx.assembly.nodes:
            continue
        original = str(assignment.subject_id)
        subject = ctx.canonical(original)
        if subject not in ctx.assembly.nodes:
            ctx.assembly.omitted["assignment-edge"] = (
                ctx.assembly.omitted.get("assignment-edge", 0) + 1
            )
            continue
        edge = {
            "source": subject,
            "target": assignment.topic_id,
            "relation": "ABOUT",
            "hierarchical": False,
            "inferred": True,
            "rationale": assignment.rationale[:200],
            "evidence": 0,
        }
        if original != subject:
            edge["alias_of"] = original
        ctx.assembly.add_edge(edge)


def _add_link_edges(ctx: _Ctx, data: Any) -> None:
    for link in sorted(
        data.links,
        key=lambda entry: (str(entry.source_id), str(entry.relation), str(entry.target_id)),
    ):
        raw_source, raw_target = str(link.source_id), str(link.target_id)
        source, target = ctx.canonical(raw_source), ctx.canonical(raw_target)
        if source not in ctx.assembly.nodes or target not in ctx.assembly.nodes:
            ctx.assembly.omitted["link-edge"] = ctx.assembly.omitted.get("link-edge", 0) + 1
            continue
        alias = (
            raw_source if raw_source != source else (raw_target if raw_target != target else None)
        )
        edge = {
            "source": source,
            "target": target,
            "relation": str(link.relation),
            "hierarchical": str(link.relation) in HIERARCHICAL_RELATIONS,
            "inferred": str(link.relation) == "RELATED_TO" and link.method == "link-inference",
            "rationale": link.rationale[:200],
            "evidence": len(link.evidence),
        }
        if alias is not None:
            edge["alias_of"] = alias
        ctx.assembly.add_edge(edge)


def _add_provider_edges(ctx: _Ctx) -> None:
    for assignment in sorted(
        ctx.discovery.label_assignments, key=lambda a: (a.work_item_number, a.label_name)
    ):
        source = ctx.ids.work_item("github", assignment.work_item_number)
        target = ctx.ids.provider_label("github", assignment.label_name)
        if source not in ctx.assembly.nodes:
            continue
        ctx.assembly.add_node(
            {
                "id": target,
                "kind": "ProviderLabel",
                "label": assignment.label_name,
                "title": assignment.label_name,
                "time": None,
                "props": {"provider": "github"},
                "prov": _prov(ctx.run_id, ctx.horizon, "github-discovery"),
            }
        )
        ctx.assembly.add_edge(
            {
                "source": source,
                "target": target,
                "relation": "HAS_LABEL",
                "hierarchical": True,
                "inferred": False,
                "rationale": "Observed provider label assignment.",
                "evidence": 1,
            }
        )
    for edge in sorted(
        ctx.discovery.hierarchy_edges, key=lambda e: (e.parent_number, e.child_number)
    ):
        if not edge.in_scope:
            continue
        source = ctx.ids.work_item("github", edge.child_number)
        target = ctx.ids.work_item("github", edge.parent_number)
        if source in ctx.assembly.nodes and target in ctx.assembly.nodes:
            ctx.assembly.add_edge(
                {
                    "source": source,
                    "target": target,
                    "relation": "CHILD_OF",
                    "hierarchical": True,
                    "inferred": False,
                    "rationale": f"Observed hierarchy edge ({edge.relation}).",
                    "evidence": 1,
                }
            )
    for pull in sorted(ctx.discovery.pull_requests, key=lambda p: p.number):
        if not pull.merged or not pull.merge_commit_sha:
            continue
        source = ctx.ids.work_item("github", pull.number)
        if pull.merge_commit_sha in ctx.commits:
            target = ctx.ids.commit(pull.merge_commit_sha)
        else:
            target = f"commit:missing:{pull.merge_commit_sha[:12]}"
            ctx.assembly.add_node(
                {
                    "id": target,
                    "kind": "Commit",
                    "label": f"{pull.merge_commit_sha[:8]} (outside selection)",
                    "title": f"PR #{pull.number} merge commit outside the bounded selection.",
                    "time": _iso(pull.merged_at),
                    "props": {"sha": pull.merge_commit_sha, "outside_selection": True},
                    "prov": _prov(ctx.run_id, ctx.horizon, "github-discovery"),
                }
            )
        if source in ctx.assembly.nodes and target in ctx.assembly.nodes:
            ctx.assembly.add_edge(
                {
                    "source": source,
                    "target": target,
                    "relation": "CLOSED_BY",
                    "hierarchical": False,
                    "inferred": False,
                    "rationale": f"PR #{pull.number} merged.",
                    "evidence": 1,
                }
            )


def _trim(assembly: _Assembly, max_nodes: int) -> set[str]:
    degree: dict[str, int] = {}
    for edge in assembly.edges:
        if edge["source"] in assembly.nodes and edge["target"] in assembly.nodes:
            degree[edge["source"]] = degree.get(edge["source"], 0) + 1
            degree[edge["target"]] = degree.get(edge["target"], 0) + 1
    core_kinds = {"Commit", "WorkItem", "Branch"}
    kept = {nid for nid, node in assembly.nodes.items() if node["kind"] in core_kinds}
    rest = sorted(
        (nid for nid in assembly.nodes if nid not in kept),
        key=lambda nid: (-degree.get(nid, 0), nid),
    )
    omitted = 0
    for nid in rest:
        if len(kept) < max_nodes:
            kept.add(nid)
        else:
            omitted += 1
    if omitted:
        assembly.omitted["nodes"] = assembly.omitted.get("nodes", 0) + omitted
    while len(kept) > max_nodes:
        kept.discard(sorted(kept)[-1])
        assembly.omitted["nodes"] = assembly.omitted.get("nodes", 0) + 1
    return kept


def _normalize_time(assembly: _Assembly, kept: set[str], index: Any) -> dict[str, float | None]:
    window = index.selection.window
    start = _ensure_utc(window.start).timestamp()
    end = _ensure_utc(window.end).timestamp()
    span = max(end - start, 1.0)
    times: dict[str, datetime] = {}
    for node in assembly.nodes.values():
        if node["id"] in kept and node["time"]:
            try:
                times[node["id"]] = _ensure_utc(datetime.fromisoformat(node["time"]))
            except ValueError:
                continue
    if len(set(times.values())) < 2:
        return {nid: 0.5 for nid in kept}
    return {
        nid: max(0.0, min(1.0, (_ensure_utc(moment).timestamp() - start) / span))
        for nid, moment in times.items()
        if nid in kept
    }


def build_viewer_payload(
    data: Any,
    *,
    run_id: str,
    horizon: datetime,
    max_nodes: int = 800,
    max_edges: int = 2500,
    max_files: int = 150,
    max_snapshots: int = 250,
    max_sections: int = 200,
    max_symbols: int = 200,
    max_topics: int = 80,
    max_diffs: int = 300,
) -> dict[str, Any]:
    """Project collected slice outputs to a bounded viewer document.

    ``data`` is the :class:`SliceData` namespace from ``pipeline.py`` (duck
    typed so this module stays importable without example-local imports).
    """

    _ = max_snapshots  # snapshots aggregate to files; kept for CLI compatibility.
    assembly = _Assembly(max_nodes=max_nodes, max_edges=max_edges)
    ctx = _Ctx(
        assembly=assembly,
        ids=data.ids,
        index=data.index,
        discovery=data.discovery,
        content=data.content,
        config=data.config,
        run_id=run_id,
        horizon=horizon,
        max_files=max_files,
        max_sections=max_sections,
        max_symbols=max_symbols,
        max_topics=max_topics,
        max_diffs=max_diffs,
    )
    ctx.canonical_id = {
        snap.snapshot_id: data.ids.file(snap.path) for snap in data.content.snapshots
    }
    ctx.canonical_id.update(
        {
            f"workitem:github:{item.number}": data.ids.work_item("github", item.number)
            for item in data.discovery.work_items
        }
    )
    _add_commits(ctx)
    _add_work_items(ctx)
    _add_branches_and_repo(ctx)
    _add_topics(ctx, data, _subject_clocks(ctx))
    _add_files(ctx, data)
    _add_sections(ctx)
    _add_symbols_imports(ctx)
    _add_diffs(ctx)
    _add_folders(ctx)
    _add_assignment_edges(ctx, data)
    _add_link_edges(ctx, data)
    _add_provider_edges(ctx)

    kept = _trim(assembly, max_nodes)
    edges = [edge for edge in assembly.edges if edge["source"] in kept and edge["target"] in kept]
    missing = len(assembly.edges) - len(edges)
    if missing:
        assembly.omitted["dangling-edge"] = assembly.omitted.get("dangling-edge", 0) + missing
    edges.sort(key=lambda e: (e["source"], e["target"], e["relation"]))
    seen: dict[tuple[str, str, str], dict[str, Any]] = {}
    for edge in edges:
        seen.setdefault((edge["source"], edge["target"], edge["relation"]), edge)
    edges = list(seen.values())
    drawn, overflow = edges[:max_edges], edges[max_edges:]
    if overflow:
        assembly.omitted["edges"] = assembly.omitted.get("edges", 0) + len(overflow)

    normalized = _normalize_time(assembly, kept, data.index)
    kept_nodes = []
    for node_id in sorted(kept):
        node = dict(assembly.nodes[node_id])
        node["t"] = normalized.get(node_id)
        kept_nodes.append(node)
    counts = {"links": len(drawn), "omitted": sum(assembly.omitted.values())}
    for node in kept_nodes:
        counts[node["kind"]] = counts.get(node["kind"], 0) + 1
    repository_bits = data.config.repository.url.rstrip("/").split("/")
    repository_name = (
        "/".join(repository_bits[-2:]) if len(repository_bits) >= 2 else data.config.repository.url
    )
    if repository_name.endswith(".git"):
        repository_name = repository_name[:-4]
    return {
        "format": VIEWER_FORMAT,
        "nodes": kept_nodes,
        "edges": sorted(drawn, key=lambda e: (e["source"], e["target"], e["relation"])),
        "meta": {
            "title": f"{data.config.repository.full_name} slice @ {data.config.repository.anchor[:8]}",
            "run_id": run_id,
            "horizon": horizon.isoformat(),
            "window": {
                "start": data.config.repository.window.start.isoformat(),
                "end": data.config.repository.window.end.isoformat(),
            },
            "counts": counts,
            "max_nodes": max_nodes,
            "gaps": sorted({gap.code for gap in data.gaps}),
            "omitted": dict(assembly.omitted),
            "repository": {"name": repository_name, "url": data.config.repository.url},
            "notes": (
                "Commits reach files only through diffs: TOUCHES is commit->diff "
                "and CHANGES is diff->file, built from actual change records. "
                "Snapshot occurrences aggregate to their file. Node time t is "
                "anchored to the selection window (out-of-window evidence clamps "
                "to the edges)."
            ),
        },
    }


_VIEWER_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ — temporal repository graph</title>
<style>
body { font-family: sans-serif; margin: 0; display: flex; height: 100vh; }
#main { flex: 1; position: relative; min-width: 0; }
#panel { width: 340px; border-left: 1px solid #ccc; padding: 12px; overflow-y: auto; font-size: 13px; }
#panel h2 { font-size: 15px; margin: 0 0 6px; }
#panel h3 { font-size: 13px; margin: 12px 0 4px; }
.row { margin: 4px 0; }
label.kind { display: inline-block; margin-right: 10px; }
#tip { position: absolute; pointer-events: none; background: #fff; border: 1px solid #999; padding: 6px 8px; font-size: 12px; display: none; max-width: 320px; }
#fallback { padding: 12px; font-size: 13px; }
table { border-collapse: collapse; } td, th { border: 1px solid #ccc; padding: 2px 6px; font-size: 12px; }
input[type=text] { width: 180px; }
button { margin: 2px; }
.dim { opacity: 0.08; }
</style>
</head>
<body>
<div id="main"><svg id="graph" width="100%" height="100%"></svg><div id="tip"></div></div>
<div id="panel">
<h2>Temporal repository graph</h2>
<div class="row" id="stats"></div>
<div class="row" id="runmeta"></div>
<h3>Node kinds</h3><div class="row" id="kindFilters"></div>
<h3>Edge types</h3><div class="row" id="edgeFilters"></div>
<h3>Time window</h3><div class="row"><input type="range" id="tmin" min="0" max="100" value="0"> <input type="range" id="tmax" min="0" max="100" value="100"> <span id="trange"></span></div>
<h3>Forces</h3>
<div class="row">anchor pull <input type="range" id="anchor" min="0" max="30" value="6"></div>
<div class="row">time spread <input type="range" id="spread" min="0" max="40" value="14"></div>
<div class="row">link distance <input type="range" id="ldist" min="20" max="240" value="90"></div>
<div class="row">link pull <input type="range" id="lpull" min="5" max="100" value="25"></div>
<div class="row">hierarchical pull ×<input type="range" id="hier" min="100" max="300" value="160"></div>
<div class="row">repulsion <input type="range" id="charge" min="0" max="400" value="140"></div>
<div class="row">hierarchy pull <input type="range" id="rank" min="0" max="40" value="12"></div>
<div class="row"><label><input id="labels" type="checkbox" checked> labels</label>
<label><input id="bytime" type="checkbox"> color by time</label>
<label><input id="filecolors" type="checkbox" checked> color files by type</label></div>
<h3>Search</h3><div class="row"><input type="text" id="search" placeholder="label substring"><button id="find">Find</button></div>
<div class="row"><button id="pause">Pause</button><button id="reset">Reset view</button></div>
<h3>Details</h3><div class="row" id="repolink"></div><div id="details">Click a node to inspect its relations.</div>
<h3>Legend</h3><div class="row" id="legend"></div>
</div>
<div id="fallback" style="display:none"></div>
<script src="__D3_URL__"></script>
<script>
const DATA = __DATA__;
(function () {
  const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  if (!window.d3) {
    document.getElementById('graph').style.display = 'none';
    const fb = document.getElementById('fallback');
    fb.style.display = 'block';
    let html = '<p>D3 failed to load (offline?). Raw embedded data:</p><h3>Nodes</h3><table><tr><th>id</th><th>kind</th><th>label</th><th>t</th></tr>';
    for (const n of DATA.nodes.slice(0, 200)) html += '<tr><td>' + esc(n.id) + '</td><td>' + esc(n.kind) + '</td><td>' + esc(n.label) + '</td><td>' + esc(n.t) + '</td></tr>';
    html += '</table><h3>Edges</h3><table><tr><th>source</th><th>relation</th><th>target</th></tr>';
    for (const e of DATA.edges.slice(0, 200)) html += '<tr><td>' + esc(e.source) + '</td><td>' + esc(e.relation) + '</td><td>' + esc(e.target) + '</td></tr>';
    html += '</table>';
    fb.innerHTML = html;
    return;
  }
  const W = 1200, H = 640, CX = W / 2, CY = H / 2;
  const kinds = [...new Set(DATA.nodes.map(n => n.kind))];
  const relations = [...new Set(DATA.edges.map(e => e.relation))];
  const kindColor = d3.scaleOrdinal(d3.schemeTableau10).domain(kinds);
  const timeColor = d3.scaleSequential(d3.schemeTurbo || d3.interpolateTurbo).domain([0, 1]);
  const svg = d3.select('#graph').attr('viewBox', `0 0 ${W} ${H}`);
  const g = svg.append('g');
  svg.call(d3.zoom().on('zoom', (ev) => g.attr('transform', ev.transform)));
  const omitted = (DATA.meta.counts && DATA.meta.counts.omitted) || 0;
  document.getElementById('stats').textContent =
    `${DATA.nodes.length} nodes, ${DATA.edges.length} edges shown (+${omitted} by budget ${DATA.meta.max_nodes}). Horizon ${DATA.meta.horizon}.`;
  document.getElementById('runmeta').textContent =
    `run ${DATA.meta.run_id} · window ${DATA.meta.window.start.slice(0, 10)} to ${DATA.meta.window.end.slice(0, 10)} · gaps: ${(DATA.meta.gaps || []).join(', ') || 'none'} · omitted: ${JSON.stringify(DATA.meta.omitted || {})}`;

  const P = { anchor: 0.06, base: 0.015, far: 0.14, gamma: 1.0, link: 0.25, hierMult: 1.6, rank: 0.12 };
  const TIERS = { Repository: 0, Branch: 1, WorkItem: 2, ProviderLabel: 2, Commit: 3, Topic: 4, Diff: 5, Folder: 6, File: 7, Section: 7, Module: 8, Symbol: 9 };
  function temporalForce() {
    let nodes = [];
    function force(alpha) {
      for (const n of nodes) {
        if (n.t == null) continue;
        const d = n.t - 0.5;
        const target = CX + Math.sign(d) * Math.pow(Math.abs(d), P.gamma) * (W / 2 - 90);
        n.vx += (target - n.x) * (P.base + P.far * Math.abs(d)) * alpha;
      }
    }
    force.initialize = (_) => { nodes = _; };
    return force;
  }
  const tForce = temporalForce();
  const maxTier = Math.max(...Object.values(TIERS));
  function rankY(d) { const t = TIERS[d.kind] === undefined ? maxTier : TIERS[d.kind]; return 70 + t * ((H - 140) / maxTier); }

  const sim = d3.forceSimulation(DATA.nodes)
    .force('link', d3.forceLink(DATA.edges).id(d => d.id).distance(90)
      .strength(e => e.hierarchical ? P.link * P.hierMult : P.link))
    .force('charge', d3.forceManyBody().strength(-140))
    .force('collide', d3.forceCollide().radius(22))
    .force('anchor', d3.forceX(CX).strength(P.anchor))
    .force('spread', tForce)
    .force('rank', d3.forceY(d => rankY(d)).strength(P.rank))
    .force('yc', d3.forceY(CY).strength(0.06));
  DATA.nodes.forEach((n, i) => {
    n.x = n.t == null ? CX + ((i % 9) - 4) * 8 : CX + (n.t - 0.5) * W * 0.7;
    n.y = CY + ((i % 7) - 3) * 26;
  });

  const link = g.append('g').selectAll('line').data(DATA.edges).join('line')
    .attr('stroke', e => e.inferred ? '#9e6a03' : (e.hierarchical ? '#8b949e' : '#1f6feb'))
    .attr('stroke-width', e => e.hierarchical ? 1 : 2)
    .attr('stroke-dasharray', e => e.inferred ? '5,3' : null);
  link.append('title').text(e => e.relation + (e.rationale ? ': ' + e.rationale : ''));
  const node = g.append('g').selectAll('g').data(DATA.nodes).join('g')
    .attr('class', 'node').call(d3.drag()
      .on('start', (ev, d) => { if (!ev.active) sim.alphaTarget(0.3).restart(); d.fx = d.x; d.fy = d.y; })
      .on('drag', (ev, d) => { d.fx = ev.x; d.fy = ev.y; })
      .on('end', (ev, d) => { if (!ev.active) sim.alphaTarget(0); d.fx = null; d.fy = null; }))
    .on('click', (ev, d) => { ev.stopPropagation(); select(d); })
    .on('mouseover', (ev, d) => {
      const tip = document.getElementById('tip');
      tip.style.display = 'block'; tip.style.left = (ev.offsetX + 14) + 'px'; tip.style.top = (ev.offsetY + 10) + 'px';
      tip.textContent = `${d.kind} · ${d.label}` + (d.t == null ? ' · no timestamp' : ` · t=${d.t.toFixed(2)}`);
    })
    .on('mouseout', () => { document.getElementById('tip').style.display = 'none'; });
  node.append('circle').attr('r', 9).attr('fill', d => kindColor(d.kind)).attr('stroke', '#333');
  node.append('text').attr('dx', 12).attr('dy', 4).attr('font-size', 11).text(d => d.label);
  svg.on('click', () => select(null));

  sim.on('tick', () => {
    link.attr('x1', e => e.source.x).attr('y1', e => e.source.y)
        .attr('x2', e => e.target.x).attr('y2', e => e.target.y);
    node.attr('transform', d => `translate(${d.x},${d.y})`);
  });

  const fileLangs = [...new Set(DATA.nodes.filter(n => n.kind === 'File').map(n => n.language || 'unknown'))];
  const langColor = d3.scaleOrdinal(d3.schemeSet2).domain(fileLangs);

  function paint() {
    node.select('circle').attr('fill', d => {
      if (colorByTime) return d.t == null ? '#999' : timeColor(d.t);
      if (fileTypeColors && d.kind === 'File') return langColor(d.language || 'unknown');
      return kindColor(d.kind);
    });
    node.select('text').style('display', showLabels ? null : 'none');
  }
  let showLabels = true, colorByTime = false, fileTypeColors = true;

  function visible() {
    const onKinds = new Set([...document.querySelectorAll('#kindFilters input:checked')].map(i => i.value));
    const onRels = new Set([...document.querySelectorAll('#edgeFilters input:checked')].map(i => i.value));
    const lo = +document.getElementById('tmin').value / 100, hi = +document.getElementById('tmax').value / 100;
    document.getElementById('trange').textContent = `${lo.toFixed(2)}–${hi.toFixed(2)}`;
    const keepN = new Set(DATA.nodes.filter(n => onKinds.has(n.kind) && (n.t == null || (n.t >= lo && n.t <= hi))).map(n => n));
    const keepE = DATA.edges.filter(e => onRels.has(e.relation) && keepN.has(e.source) && keepN.has(e.target));
    node.style('display', d => keepN.has(d) ? null : 'none');
    link.style('display', e => keepE.includes(e) ? null : 'none');
    sim.nodes([...keepN]);
    sim.force('link').links(keepE);
    sim.alpha(0.5).restart();
  }

  const idOf = x => (x && x.id) || x;
  const nodesById = new Map(DATA.nodes.map(n => [n.id, n]));

  function select(d) {
    if (!d) {
      node.style('opacity', 1); link.style('opacity', 1);
      document.getElementById('details').textContent = 'Click a node to inspect its relations.';
      return;
    }
    const near = new Set([d.id]);
    DATA.edges.forEach(e => {
      if (idOf(e.source) === d.id) near.add(idOf(e.target));
      if (idOf(e.target) === d.id) near.add(idOf(e.source));
    });
    const diffs = new Set(DATA.edges.filter(e => e.relation === 'TOUCHES' && idOf(e.source) === d.id).map(e => idOf(e.target)));
    DATA.edges.forEach(e => {
      if (diffs.has(idOf(e.source)) && ['CHANGES', 'AFFECTS'].includes(e.relation)) near.add(idOf(e.target));
    });
    node.style('opacity', n => near.has(n.id) ? 1 : 0.12);
    link.style('opacity', e => (idOf(e.source) === d.id || idOf(e.target) === d.id || diffs.has(idOf(e.source))) ? 1 : 0.08);
    const nbrs = DATA.edges.filter(e => idOf(e.source) === d.id || idOf(e.target) === d.id)
      .map(e => {
        const other = idOf(e.source) === d.id ? e.target : e.source;
        const arrow = idOf(e.source) === d.id ? '→' : '←';
        const n = nodesById.get(idOf(other));
        return `<div>${arrow} <b>${esc(e.relation)}</b> <a href="#" data-node-id="${esc(idOf(other))}">${esc(n ? n.label : idOf(other))}</a>${e.inferred ? ' (inferred)' : ''}</div>`;
      }).join('');
    let extra = '';
    if (d.props) {
      if (d.props.path) extra += `path: <code>${esc(d.props.path)}</code><br>`;
      if (d.props.sha) extra += `sha: <code>${esc(d.props.sha)}</code><br>`;
      if (d.props.number != null) extra += `work item: #${esc(d.props.number)} (${esc(d.props.kind || '')}, ${esc(d.props.state || '')})<br>`;
      if (d.props.qualname) extra += `symbol: <code>${esc(d.props.qualname)}</code><br>`;
      if (d.language) extra += `language: ${esc(d.language)}<br>`;
      if (d.props.url) extra += `source: <a href="${esc(d.props.url)}" target="_blank" rel="noopener">open</a><br>`;
      if (Array.isArray(d.props.history) && d.props.history.length) {
        extra += '<br><b>change history</b><br>' + d.props.history.slice(0, 20).map(h =>
          `<div>${esc(h.at.slice(0, 10))} · <code>${esc(h.commit.slice(0, 8))}</code> · ${esc(h.status)}</div>`
        ).join('') + (d.props.history.length > 20 ? `<div>… +${d.props.history.length - 20} more</div>` : '');
      }
    }
    if (d.prov) extra += `<br>provenance: ${esc(d.prov.method)} · run ${esc(d.prov.run_id)}<br>`;
    document.getElementById('details').innerHTML =
      `<b>${d.kind}</b> · ${esc(d.label)}<br>id: <code>${esc(d.id)}</code><br>` +
      (d.time ? `time: ${d.time} (t=${d.t.toFixed(2)})<br>` : 'time: n/a (centered, no time pull)<br>') +
      extra +
      `<br>${nbrs || 'No relations in the current filter.'}`;
  }

  document.getElementById('details').onclick = ev => {
    const target = ev.target.closest('[data-node-id]');
    if (target) { ev.preventDefault(); select(nodesById.get(target.dataset.nodeId)); }
  };
  if (DATA.meta && DATA.meta.repository && DATA.meta.repository.url) {
    document.getElementById('repolink').innerHTML =
      `repository: <a href="${esc(DATA.meta.repository.url)}" target="_blank" rel="noopener">${esc(DATA.meta.repository.name)}</a>`;
  }
  const kf = document.getElementById('kindFilters');
  kinds.forEach(k => { kf.innerHTML += `<label class="kind"><input type="checkbox" value="${k}" checked> ${k}</label>`; });
  const ef = document.getElementById('edgeFilters');
  relations.forEach(r => { ef.innerHTML += `<label class="kind"><input type="checkbox" value="${r}" checked> ${r}</label>`; });
  document.querySelectorAll('#kindFilters input, #edgeFilters input').forEach(i => i.onchange = visible);
  document.getElementById('tmin').oninput = document.getElementById('tmax').oninput = visible;
  document.getElementById('anchor').oninput = ev => { P.anchor = +ev.target.value / 100; sim.force('anchor').strength(P.anchor); sim.alpha(0.4).restart(); };
  document.getElementById('spread').oninput = ev => { P.far = +ev.target.value / 100; sim.alpha(0.4).restart(); };
  document.getElementById('ldist').oninput = ev => { sim.force('link').distance(+ev.target.value); sim.alpha(0.4).restart(); };
  document.getElementById('lpull').oninput = ev => { P.link = +ev.target.value / 100; sim.alpha(0.4).restart(); };
  document.getElementById('hier').oninput = ev => { P.hierMult = +ev.target.value / 100; sim.alpha(0.4).restart(); };
  document.getElementById('charge').oninput = ev => { sim.force('charge').strength(-ev.target.value); sim.alpha(0.4).restart(); };
  document.getElementById('rank').oninput = ev => { P.rank = +ev.target.value / 100; sim.force('rank').strength(P.rank); sim.alpha(0.4).restart(); };
  document.getElementById('labels').onchange = ev => { showLabels = ev.target.checked; paint(); };
  document.getElementById('bytime').onchange = ev => { colorByTime = ev.target.checked; paint(); };
  document.getElementById('filecolors').onchange = ev => { fileTypeColors = ev.target.checked; paint(); };
  document.getElementById('find').onclick = () => {
    const q = document.getElementById('search').value.toLowerCase();
    const hit = DATA.nodes.find(n => n.label.toLowerCase().includes(q));
    if (hit) select(hit);
  };
  document.getElementById('pause').onclick = ev => {
    if (sim.alpha() > 0) { sim.stop(); ev.target.textContent = 'Resume'; }
    else { sim.restart(); ev.target.textContent = 'Pause'; }
  };
  document.getElementById('reset').onclick = () => { svg.transition().call(d3.zoom().transform, d3.zoomIdentity); select(null); };
  const lg = document.getElementById('legend');
  kinds.forEach(k => { lg.innerHTML += `<div><span style="display:inline-block;width:10px;height:10px;background:${kindColor(k)}"></span> ${k}</div>`; });
  if (fileLangs.length) lg.innerHTML += '<div>files by type:</div>';
  fileLangs.forEach(l => { lg.innerHTML += `<div>&nbsp;&nbsp;<span style="display:inline-block;width:10px;height:10px;background:${langColor(l)}"></span> ${esc(l)}</div>`; });
  lg.innerHTML += '<div><span style="color:#1f6feb">━━</span> factual link</div><div><span style="color:#9e6a03">┅</span> inferred link</div><div><span style="color:#8b949e">━━</span> structural link</div>';
  paint();
})();
</script>
</body>
</html>
"""


def render_viewer_html(
    data: dict[str, Any], *, title: str = "Repository graph", d3_url: str = D3_CDN_URL
) -> str:
    """Embed the viewer document in a self-contained HTML page (D3 via CDN)."""

    payload = json.dumps(data, sort_keys=True, separators=(",", ":")).replace("</", "<\\/")
    # NOTE: str.replace is literal (unlike JS); no $-pattern hazard here.
    return (
        _VIEWER_TEMPLATE.replace("__TITLE__", title)
        .replace("__D3_URL__", d3_url)
        .replace("__DATA__", payload)
    )
