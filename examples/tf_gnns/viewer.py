"""Offline interactive viewer payload for the pinned tf_gnns slice.

Builds a bounded, deterministic JSON graph from already-collected adapter
outputs (no network, no models, no graph database) and renders one
self-contained HTML page with vanilla SVG/JavaScript: pan/zoom, kind and
relation filters, text search, a time-window control, and click-to-focus
details with evidence and source links. Nothing here invents history:
endpoints must resolve to collected entities, truncations are reported as
omissions, and ``workitem:github:N`` subjects are resolved to their canonical
work-item node with the alias recorded on the edge.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from html import escape as html_escape
from typing import Any

__all__ = [
    "VIEWER_FORMAT",
    "build_viewer_payload",
    "render_viewer_html",
]

VIEWER_FORMAT = "repository-viewer-v1"

LANES = {
    "repository": 70,
    "branch": 140,
    "workitem": 215,
    "commit": 300,
    "file": 390,
    "snapshot": 470,
    "section": 545,
    "symbol": 615,
    "module": 680,
    "topic": 745,
    "label": 810,
}

STRUCTURAL = {
    "PARENT_COMMIT",
    "MEMBER_OF",
    "OF_FILE",
    "TIP_OF",
    "HAS_LABEL",
    "CHILD_OF",
    "HAS_BRANCH",
    "HAS_SECTION",
    "HAS_SYMBOL",
    "MERGED_AS",
}

_ALIAS = re.compile(r"^workitem:github:(\d+)$")


def _short(text: str, limit: int = 48) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _stamp(value: Any) -> float | None:
    if isinstance(value, datetime):
        return value.timestamp()
    return None


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _resolve_alias(node_id: str, aliases: dict[str, str]) -> tuple[str, str | None]:
    """Resolve viewer-local subject aliases to canonical node IDs."""

    match = _ALIAS.match(node_id)
    if match and match.group(1) in aliases:
        return aliases[match.group(1)], node_id
    return node_id, None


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


def _node(
    node_id: str,
    kind: str,
    label: str,
    *,
    title: str | None = None,
    time: str | None = None,
    properties: dict[str, Any] | None = None,
    evidence: list[str] | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    return {
        "id": node_id,
        "kind": kind,
        "label": label,
        "title": title if title is not None else label,
        "time": time,
        "properties": properties or {},
        "evidence": evidence or [],
        "url": url,
    }


def _edge(
    source: str,
    target: str,
    relation: str,
    *,
    inferred: bool,
    confidence: float = 1.0,
    rationale: str = "",
    method: str = "",
) -> dict[str, Any]:
    return {
        "source": source,
        "target": target,
        "relation": relation,
        "inferred": inferred,
        "confidence": confidence,
        "rationale": rationale,
        "method": method,
    }


def _add_repository(assembly: _Assembly, ids: Any, config: Any) -> None:
    assembly.add_node(
        _node(
            ids.repository_id,
            "repository",
            config.repository.full_name,
            properties={
                "url": config.repository.url,
                "anchor": config.repository.anchor,
                "window": [
                    _iso(config.repository.window.start),
                    _iso(config.repository.window.end),
                ],
            },
        )
    )


def _add_branches(assembly: _Assembly, ids: Any, index: Any) -> None:
    for branch in sorted(index.branches, key=lambda item: item.name):
        if assembly.add_node(
            _node(
                ids.branch(branch.name),
                "branch",
                branch.name,
                title=f"{branch.ref} @ {branch.tip_sha[:8]}",
                properties={
                    "ref": branch.ref,
                    "tip_sha": branch.tip_sha,
                    "contains_anchor": branch.contains_anchor,
                    "source": branch.source,
                },
            )
        ):
            assembly.add_edge(
                _edge(
                    ids.repository_id,
                    ids.branch(branch.name),
                    "HAS_BRANCH",
                    inferred=False,
                    rationale=f"Observed branch {branch.name!r}.",
                    method="git-index",
                )
            )


def _commits(index: Any) -> dict[str, Any]:
    records: dict[str, Any] = {}
    for record in (*index.selection.selected_commits, *index.selection.boundary_commits):
        records[record.sha] = record
    return records


def _add_commits(
    assembly: _Assembly, ids: Any, index: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    commits = _commits(index)
    in_selection = set(index.selection.selected_shas)
    commit_time: dict[str, Any] = {}
    for sha in sorted(commits):
        record = commits[sha]
        commit_time[sha] = record.committed_at
        first_line = record.message.splitlines()[0][:40] if record.message else ""
        assembly.add_node(
            _node(
                ids.commit(sha),
                "commit",
                f"{sha[:8]} {first_line}".strip(),
                title=record.message,
                time=_iso(record.committed_at),
                properties={
                    "sha": sha,
                    "parents": list(record.parents),
                    "author": record.author_name,
                    "is_merge": record.is_merge,
                    "boundary": sha not in in_selection,
                    "source_url": record.source_url,
                },
                evidence=[ids.evidence("git", sha, record.source_url)],
                url=record.source_url,
            )
        )
    for sha in sorted(commits):
        for parent in commits[sha].parents:
            if parent in commits:
                assembly.add_edge(
                    _edge(
                        ids.commit(sha),
                        ids.commit(parent),
                        "PARENT_COMMIT",
                        inferred=False,
                        rationale="Recorded Git parent.",
                        method="git-index",
                    )
                )
    return commits, commit_time


def _add_work_items(assembly: _Assembly, ids: Any, discovery: Any) -> None:
    for item in sorted(discovery.work_items, key=lambda entry: entry.number):
        assembly.add_node(
            _node(
                ids.work_item("github", item.number),
                "workitem",
                f"#{item.number} {item.title[:40]}",
                title=item.body or item.title,
                time=_iso(item.created_at),
                properties={
                    "number": item.number,
                    "kind": item.kind,
                    "state": item.state,
                    "author": item.author,
                    "labels": list(item.labels),
                    "url": item.url,
                },
                evidence=[ids.evidence("github", str(item.number), item.url)],
                url=item.url,
            )
        )
    for assignment in sorted(
        discovery.label_assignments, key=lambda entry: (entry.work_item_number, entry.label_name)
    ):
        if assembly.add_node(
            _node(
                ids.provider_label("github", assignment.label_name),
                "label",
                assignment.label_name,
                properties={
                    "provider": "github",
                    "source_url": assignment.source_url,
                },
                evidence=[assignment.evidence_id],
                url=assignment.source_url,
            )
        ):
            assembly.add_edge(
                _edge(
                    ids.work_item("github", assignment.work_item_number),
                    ids.provider_label("github", assignment.label_name),
                    "HAS_LABEL",
                    inferred=False,
                    rationale="Observed provider label assignment.",
                    method="github-discovery",
                )
            )
    for edge in sorted(
        discovery.hierarchy_edges, key=lambda entry: (entry.parent_number, entry.child_number)
    ):
        if edge.in_scope:
            assembly.add_edge(
                _edge(
                    ids.work_item("github", edge.child_number),
                    ids.work_item("github", edge.parent_number),
                    "CHILD_OF",
                    inferred=False,
                    rationale=f"Observed hierarchy edge ({edge.relation}).",
                    method="github-discovery",
                )
            )


def _add_pull_placeholders(assembly: _Assembly, ids: Any, index: Any, discovery: Any) -> None:
    commits = _commits(index)
    roles: dict[str, str] = {}
    for pull in discovery.pull_requests:
        for role, sha in (
            ("merge", pull.merge_commit_sha),
            ("head", pull.head_sha),
            ("base", pull.base_sha),
        ):
            if sha and sha not in commits:
                roles.setdefault(sha, role)
    for sha in sorted(roles):
        assembly.add_node(
            _node(
                ids.commit(sha),
                "commit",
                f"{sha[:8]} (outside selection)",
                title=f"PR {roles[sha]} commit outside the bounded selection.",
                properties={
                    "sha": sha,
                    "parents": [],
                    "outside_selection": True,
                    "role": roles[sha],
                },
            )
        )


def _add_files(
    assembly: _Assembly, ids: Any, content: Any, commit_time: dict[str, Any], *, max_files: int
) -> tuple[dict[str, dict[str, Any]], int]:
    snapshots = sorted(content.snapshots, key=lambda entry: (entry.commit_sha, entry.path))
    files: dict[str, dict[str, Any]] = {}
    for snap in snapshots:
        files.setdefault(snap.path, {"commits": [], "snapshots": 0})
        files[snap.path]["commits"].append(snap.commit_sha)
        files[snap.path]["snapshots"] += 1
    kept = 0
    for path in sorted(files):
        if kept >= max_files:
            assembly.omitted["file"] = assembly.omitted.get("file", 0) + 1
            continue
        probe = next(snap for snap in snapshots if snap.path == path)
        parsed = content.content_for(probe.snapshot_id)
        if assembly.add_node(
            _node(
                ids.file(path),
                "file",
                path[-48:],
                title=path,
                time=_iso(commit_time.get(files[path]["commits"][0])),
                properties={
                    "path": path,
                    "language": parsed.language if parsed is not None else None,
                    "commits": sorted({sha[:8] for sha in files[path]["commits"]}),
                    "snapshots": files[path]["snapshots"],
                },
            )
        ):
            kept += 1
    return files, kept


def _add_snapshots(
    assembly: _Assembly,
    ids: Any,
    content: Any,
    commit_time: dict[str, Any],
    kept_paths: set[str],
    *,
    max_snapshots: int,
) -> set[str]:
    kept = 0
    for snap in sorted(content.snapshots, key=lambda entry: (entry.commit_sha, entry.path)):
        if snap.path not in kept_paths:
            continue
        if kept >= max_snapshots:
            assembly.omitted["snapshot"] = assembly.omitted.get("snapshot", 0) + 1
            continue
        if assembly.add_node(
            _node(
                snap.snapshot_id,
                "snapshot",
                f"{snap.path[-32:]} @ {snap.commit_sha[:8]}",
                title=f"{snap.path} @ {snap.commit_sha}",
                time=_iso(commit_time.get(snap.commit_sha)),
                properties={
                    "path": snap.path,
                    "commit_sha": snap.commit_sha,
                    "object_id": snap.oid,
                    "content_status": snap.status,
                    "is_baseline": snap.is_baseline,
                    "source_url": snap.source_url,
                },
                evidence=[ids.evidence("git", snap.commit_sha, snap.source_url)],
                url=snap.source_url,
            )
        ):
            kept += 1
            assembly.add_edge(
                _edge(
                    snap.snapshot_id,
                    ids.commit(snap.commit_sha),
                    "MEMBER_OF",
                    inferred=False,
                    rationale="Snapshot occurrence of the commit.",
                    method="git-index",
                )
            )
            assembly.add_edge(
                _edge(
                    snap.snapshot_id,
                    ids.file(snap.path),
                    "OF_FILE",
                    inferred=False,
                    rationale="Snapshot occurrence of the file.",
                    method="git-index",
                )
            )
    return {node["id"] for node in assembly.nodes.values() if node["kind"] == "snapshot"}


def _add_sections(
    assembly: _Assembly,
    ids: Any,
    content: Any,
    commit_time: dict[str, Any],
    kept_snapshot_ids: set[str],
    *,
    max_sections: int,
) -> None:
    kept = 0
    for section in sorted(
        content.sections, key=lambda entry: (entry.commit_sha, entry.path, entry.ordinal)
    ):
        snap_id = next(
            (
                snap.snapshot_id
                for snap in content.snapshots
                if snap.commit_sha == section.commit_sha and snap.path == section.path
            ),
            None,
        )
        if snap_id not in kept_snapshot_ids:
            continue
        if kept >= max_sections:
            assembly.omitted["section"] = assembly.omitted.get("section", 0) + 1
            continue
        section_id = ids.section(section.commit_sha, section.path, section.ordinal)
        if assembly.add_node(
            _node(
                section_id,
                "section",
                (section.heading or f"L{section.start_line}-{section.end_line}")[-40:],
                title=section.heading or section.section_id,
                time=_iso(commit_time.get(section.commit_sha)),
                properties={
                    "path": section.path,
                    "commit_sha": section.commit_sha,
                    "lines": [section.start_line, section.end_line],
                    "offsets": [section.start_offset, section.end_offset],
                    "source_url": section.source_url,
                },
                url=section.source_url,
            )
        ):
            kept += 1
            assembly.add_edge(
                _edge(
                    snap_id,
                    section_id,
                    "HAS_SECTION",
                    inferred=False,
                    rationale="Parsed document section.",
                    method="content-parser",
                )
            )


def _add_symbols_imports(
    assembly: _Assembly,
    ids: Any,
    content: Any,
    commit_time: dict[str, Any],
    kept_snapshot_ids: set[str],
    *,
    max_symbols: int,
) -> None:
    local_modules = {
        module
        for snap in content.snapshots
        if snap.snapshot_id in kept_snapshot_ids
        for module in [_module_of(snap.path)]
        if module is not None
    }
    local_roots = {module.split(".")[0] for module in local_modules}
    kept = 0
    for snap in sorted(content.snapshots, key=lambda entry: (entry.commit_sha, entry.path)):
        if snap.snapshot_id not in kept_snapshot_ids:
            continue
        parsed = content.content_for(snap.snapshot_id)
        if parsed is None or parsed.code is None:
            continue
        for symbol in sorted(parsed.code.symbols, key=lambda entry: (entry.line, entry.qualname)):
            if kept >= max_symbols:
                assembly.omitted["symbol"] = assembly.omitted.get("symbol", 0) + 1
                break
            symbol_id = f"{snap.snapshot_id}::symbol::{symbol.qualname}::{symbol.line}"
            if assembly.add_node(
                _node(
                    symbol_id,
                    "symbol",
                    symbol.qualname[-40:],
                    title=f"{symbol.kind} {symbol.qualname}",
                    time=_iso(commit_time.get(snap.commit_sha)),
                    properties={
                        "qualname": symbol.qualname,
                        "symbol_kind": symbol.kind,
                        "path": snap.path,
                        "commit_sha": snap.commit_sha,
                        "lines": [symbol.line, symbol.end_line],
                    },
                )
            ):
                kept += 1
                assembly.add_edge(
                    _edge(
                        snap.snapshot_id,
                        symbol_id,
                        "HAS_SYMBOL",
                        inferred=False,
                        rationale="Parsed code definition.",
                        method="content-parser",
                    )
                )
        for record in sorted(
            parsed.code.imports, key=lambda entry: (entry.module or "", entry.level)
        ):
            module = record.module
            if module is None:
                if record.kind == "import" and record.names:
                    module = record.names[0].split(".")[0]
                else:
                    assembly.omitted["relative-import"] = (
                        assembly.omitted.get("relative-import", 0) + 1
                    )
                    continue
            module_id = f"module:{module}"
            assembly.add_node(
                _node(
                    module_id,
                    "module",
                    module,
                    properties={
                        "module": module,
                        "external": module.split(".")[0] not in local_roots,
                    },
                )
            )
            assembly.add_edge(
                _edge(
                    snap.snapshot_id,
                    module_id,
                    "IMPORTS",
                    inferred=False,
                    rationale=f"Observed import (level {record.level}).",
                    method="content-parser",
                )
            )


def _add_topics(
    assembly: _Assembly, data: Any, aliases: dict[str, str], *, max_topics: int
) -> None:
    kept = 0
    for topic_id in sorted(data.topic_names):
        if kept >= max_topics:
            assembly.omitted["topic"] = assembly.omitted.get("topic", 0) + 1
            continue
        if assembly.add_node(
            _node(
                topic_id,
                "topic",
                data.topic_names[topic_id][-32:],
                title=data.topic_names[topic_id],
                properties={"name": data.topic_names[topic_id]},
            )
        ):
            kept += 1
    for assignment in sorted(
        data.assignments, key=lambda entry: (str(entry.subject_id), str(entry.topic_id or ""))
    ):
        if assignment.topic_id is None or assignment.topic_id not in assembly.nodes:
            continue
        subject, alias = _resolve_alias(str(assignment.subject_id), aliases)
        if subject not in assembly.nodes:
            assembly.omitted["assignment-edge"] = assembly.omitted.get("assignment-edge", 0) + 1
            continue
        edge = _edge(
            subject,
            assignment.topic_id,
            "ABOUT",
            inferred=assignment.kind == "derived",
            confidence=assignment.confidence,
            rationale=assignment.rationale,
            method="topic-labeler",
        )
        if alias is not None:
            edge["alias_of"] = alias
        assembly.add_edge(edge)


def _add_links(assembly: _Assembly, data: Any, aliases: dict[str, str]) -> None:
    for link in sorted(
        data.links,
        key=lambda entry: (str(entry.source_id), str(entry.relation), str(entry.target_id)),
    ):
        source, source_alias = _resolve_alias(str(link.source_id), aliases)
        target, target_alias = _resolve_alias(str(link.target_id), aliases)
        if source not in assembly.nodes or target not in assembly.nodes:
            assembly.omitted["link-edge"] = assembly.omitted.get("link-edge", 0) + 1
            continue
        edge = _edge(
            source,
            target,
            link.relation,
            inferred=link.method == "link-inference",
            confidence=link.confidence,
            rationale=link.rationale,
            method=link.method,
        )
        alias = source_alias or target_alias
        if alias is not None:
            edge["alias_of"] = alias
        assembly.add_edge(edge)


def _layout(assembly: _Assembly) -> None:
    stamps = sorted(
        (stamp, node["id"])
        for node in assembly.nodes.values()
        if (stamp := _stamp(_parse_time(node["time"]))) is not None
    )
    low = stamps[0][0] if stamps else 0.0
    high = stamps[-1][0] if stamps else 1.0
    span = max(high - low, 1.0)
    for node in assembly.nodes.values():
        stamp = _stamp(_parse_time(node["time"])) if node["time"] else None
        ratio = (stamp - low) / span if stamp is not None else 0.5
        node["x"] = round(90 + ratio * 1020)
        node["y"] = LANES[node["kind"]]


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
) -> dict[str, Any]:
    """Project collected slice outputs to a bounded viewer payload.

    ``data`` is the :class:`SliceData` namespace from ``pipeline.py`` (duck
    typed so this module stays importable without example-local imports).
    """

    assembly = _Assembly(max_nodes=max_nodes, max_edges=max_edges)
    _add_repository(assembly, data.ids, data.config)
    _add_branches(assembly, data.ids, data.index)
    _commits_done, commit_time = _add_commits(assembly, data.ids, data.index)
    _add_work_items(assembly, data.ids, data.discovery)
    _add_pull_placeholders(assembly, data.ids, data.index, data.discovery)
    _files, _kept = _add_files(assembly, data.ids, data.content, commit_time, max_files=max_files)
    kept_paths = {
        node["properties"]["path"] for node in assembly.nodes.values() if node["kind"] == "file"
    }
    kept_snapshot_ids = _add_snapshots(
        assembly, data.ids, data.content, commit_time, kept_paths, max_snapshots=max_snapshots
    )
    _add_sections(
        assembly, data.ids, data.content, commit_time, kept_snapshot_ids, max_sections=max_sections
    )
    _add_symbols_imports(
        assembly, data.ids, data.content, commit_time, kept_snapshot_ids, max_symbols=max_symbols
    )
    aliases = {str(number): node_id for number, node_id in data.known_items.items()}
    _add_topics(assembly, data, aliases, max_topics=max_topics)
    _add_links(assembly, data, aliases)

    kept = [
        edge
        for edge in assembly.edges
        if edge["source"] in assembly.nodes and edge["target"] in assembly.nodes
    ]
    dangling = len(assembly.edges) - len(kept)
    if dangling:
        assembly.omitted["dangling-edge"] = assembly.omitted.get("dangling-edge", 0) + dangling
    kept.sort(key=lambda edge: (edge["source"], edge["relation"], edge["target"]))
    drawn, overflow = kept[:max_edges], kept[max_edges:]
    if overflow:
        assembly.omitted["edges"] = assembly.omitted.get("edges", 0) + len(overflow)

    _layout(assembly)

    counts: dict[str, int] = {}
    for node in assembly.nodes.values():
        counts[node["kind"]] = counts.get(node["kind"], 0) + 1
    config = data.config
    return {
        "format": VIEWER_FORMAT,
        "meta": {
            "title": f"{config.repository.full_name} slice @ {config.repository.anchor[:8]}",
            "run_id": run_id,
            "horizon": horizon.isoformat(),
            "repository": config.repository.full_name,
            "repository_url": config.repository.url,
            "anchor": config.repository.anchor,
            "window": [_iso(config.repository.window.start), _iso(config.repository.window.end)],
            "gaps": sorted({gap.code for gap in data.gaps}),
            "omitted": assembly.omitted,
            "counts": counts,
            "edges_drawn": len(drawn),
        },
        "nodes": sorted(assembly.nodes.values(), key=lambda node: (node["kind"], node["id"])),
        "edges": drawn,
    }


def render_viewer_html(payload: dict[str, Any]) -> str:
    """Render one self-contained interactive HTML page (no CDN, no network)."""

    data_json = (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    kinds = sorted({node["kind"] for node in payload["nodes"]})
    relations = sorted({edge["relation"] for edge in payload["edges"]})
    meta = payload["meta"]

    def checkboxes(name: str, values: list[str]) -> str:
        return " ".join(
            f'<label><input type="checkbox" data-{name}="{html_escape(value)}" checked> '
            f"{html_escape(value)}</label>"
            for value in values
        )

    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_escape(str(meta.get("title", "Repository slice")))} — viewer</title>
<style>
body{{font:14px/1.4 system-ui,sans-serif;margin:0;color:#0b0e14}}
header{{padding:12px 16px;border-bottom:1px solid #d0d7de}}
header p{{margin:4px 0;color:#57606a}}
main{{display:grid;grid-template-columns:280px 1fr 320px;gap:0;height:calc(100vh - 110px)}}
#controls{{border-right:1px solid #d0d7de;padding:12px;overflow:auto}}
#controls h2{{font-size:13px;margin:12px 0 4px}}
#controls label{{display:block;font-size:13px}}
#stage{{position:relative;overflow:hidden;background:#f6f8fa}}
#details{{border-left:1px solid #d0d7de;padding:12px;overflow:auto;font-size:13px}}
#details h2{{font-size:14px;margin:0 0 8px}}
#details dt{{font-weight:600}} #details dd{{margin:0 0 8px;word-break:break-word}}
svg{{width:100%;height:100%;display:block;cursor:grab}}
.node{{cursor:pointer}} .node.dim,.edge.dim{{opacity:.12}}
.edge{{pointer-events:stroke}} .edge:hover{{stroke-width:4}}
footer{{padding:8px 16px;color:#57606a;font-size:12px;border-top:1px solid #d0d7de}}
</style>
<header>
<h1>{html_escape(str(meta.get("title", "Repository slice")))} — interactive viewer</h1>
<p>run {html_escape(str(meta.get("run_id", "?")))} · horizon {html_escape(str(meta.get("horizon", "?")))} ·
{html_escape(str(meta.get("edges_drawn", 0)))} edges drawn · gaps: {html_escape(", ".join(meta.get("gaps", [])) or "none")} ·
omitted: {html_escape(json.dumps(meta.get("omitted", {}), sort_keys=True))}</p>
</header>
<main>
<div id="controls" role="search">
<h2>Search</h2>
<input id="q" type="search" placeholder="label, path, sha…" style="width:100%">
<h2>Kinds</h2>
{checkboxes("kind", kinds)}
<h2>Relations</h2>
{checkboxes("relation", relations)}
<h2>Options</h2>
<label><input id="opt-inferred" type="checkbox" checked> inferred edges</label>
<label>Time window <span id="t-label"></span></label>
<input id="t0" type="range" min="0" max="1000" value="0" style="width:100%">
<input id="t1" type="range" min="0" max="1000" value="1000" style="width:100%">
<button id="reset" type="button">Reset view</button>
</div>
<div id="stage"><svg id="canvas" role="img" aria-label="repository slice graph"><g id="view"></g></svg></div>
<aside id="details"><h2>Details</h2><div id="info">Select a node or edge.</div></aside>
</main>
<footer>Deterministic offline export (<code>{html_escape(str(payload.get("format", "")))}</code>).
Nodes: {html_escape(json.dumps(meta.get("counts", {}), sort_keys=True))}. Inferred links are dashed amber; factual links are solid blue; structural links are gray.</footer>
<script type="application/json" id="payload">{data_json}</script>
<script>
const data = JSON.parse(document.getElementById('payload').textContent);
const svg = document.getElementById('canvas');
const view = document.getElementById('view');
const info = document.getElementById('info');
const NS = 'http://www.w3.org/2000/svg';
const COLORS = {{repository:'#8250df',branch:'#1a7f37',workitem:'#1f6feb',commit:'#ddf4ff',file:'#fbefff',snapshot:'#fff1e5',section:'#e6edf3',symbol:'#ffdfb6',module:'#d8b4fe',topic:'#fff8c5',label:'#dafbe1'}};
const STRUCT = new Set(['PARENT_COMMIT','MEMBER_OF','OF_FILE','TIP_OF','HAS_LABEL','CHILD_OF','HAS_BRANCH','HAS_SECTION','HAS_SYMBOL','MERGED_AS']);
const STAMPS = (() => {{ const ts = data.nodes.filter(n => n.time).map(n => Date.parse(n.time)).filter(t => !Number.isNaN(t)).sort((a, b) => a - b);
  return ts.length ? [ts[0], ts[ts.length - 1]] : []; }})();
let scale = 1, tx = 0, ty = 0;
function apply(){{ view.setAttribute('transform', `translate(${{tx}},${{ty}}) scale(${{scale}})`); }}
let drag = null;
svg.addEventListener('pointerdown', e => {{ drag = [e.clientX, e.clientY, tx, ty]; svg.setPointerCapture(e.pointerId); }});
svg.addEventListener('pointermove', e => {{ if (!drag) return; tx = drag[2] + (e.clientX - drag[0]); ty = drag[3] + (e.clientY - drag[1]); apply(); }});
svg.addEventListener('pointerup', () => drag = null);
svg.addEventListener('wheel', e => {{ e.preventDefault(); const f = e.deltaY < 0 ? 1.1 : 1/1.1; scale = Math.min(8, Math.max(0.2, scale * f)); apply(); }}, {{passive:false}});
document.getElementById('reset').onclick = () => {{ scale = 1; tx = 0; ty = 0; apply(); }};
function el(name, attrs, parent){{ const n = document.createElementNS(NS, name); for (const k in attrs) n.setAttribute(k, attrs[k]); parent.append(n); return n; }}
function activeKinds(){{ return new Set([...document.querySelectorAll('[data-kind]:checked')].map(i => i.dataset.kind)); }}
function activeRels(){{ return new Set([...document.querySelectorAll('[data-relation]:checked')].map(i => i.dataset.relation)); }}
function inWindow(n){{ const t0 = +document.getElementById('t0').value / 1000, t1 = +document.getElementById('t1').value / 1000;
  if (n.time == null || !STAMPS.length) return true; const t = Date.parse(n.time);
  return t >= STAMPS[0] + t0 * (STAMPS[1] - STAMPS[0]) && t <= STAMPS[0] + t1 * (STAMPS[1] - STAMPS[0]); }}
function show(node){{ const dl = document.createElement('dl'); const rows = [['kind', node.kind], ['label', node.label]];
  for (const k of Object.keys(node.properties || {{}})) rows.push([k, JSON.stringify(node.properties[k])]);
  if (node.url) rows.push(['source', node.url]); if (node.evidence && node.evidence.length) rows.push(['evidence', node.evidence.join(', ')]);
  for (const [k, v] of rows){{ const dt = document.createElement('dt'); dt.textContent = k; const dd = document.createElement('dd'); dd.textContent = v; dl.append(dt, dd); }}
  info.replaceChildren(dl); }}
function showEdge(e){{ const dl = document.createElement('dl');
  for (const [k, v] of [['relation', e.relation], ['from', e.source], ['to', e.target], ['method', e.method || ''], ['confidence', e.confidence ?? ''], ['rationale', e.rationale || ''], ['alias', e.alias_of || '']]){{ const dt = document.createElement('dt'); dt.textContent = k; const dd = document.createElement('dd'); dd.textContent = v; dl.append(dt, dd); }}
  info.replaceChildren(dl); }}
function draw(){{
  view.replaceChildren();
  const kinds = activeKinds(), rels = activeRels(), q = document.getElementById('q').value.toLowerCase();
  const showInf = document.getElementById('opt-inferred').checked;
  const byId = Object.fromEntries(data.nodes.map(n => [n.id, n]));
  const keep = new Set(data.nodes.filter(n => kinds.has(n.kind) && inWindow(n) && (!q || (n.label + ' ' + (n.title || '')).toLowerCase().includes(q))).map(n => n.id));
  for (const e of data.edges){{
    if (!rels.has(e.relation) || (e.inferred && !showInf)) continue;
    if (!keep.has(e.source) || !keep.has(e.target)) continue;
    const a = byId[e.source], b = byId[e.target];
    const color = e.inferred ? '#9e6a03' : (STRUCT.has(e.relation) ? '#8b949e' : '#1f6feb');
    const line = el('line', {{x1:a.x, y1:a.y + 16, x2:b.x, y2:b.y - 16, stroke:color, 'stroke-width': e.inferred ? 2 : 1.5, class:'edge'}}, view);
    if (e.inferred) line.setAttribute('stroke-dasharray', '5,3');
    const t = el('title', {{}}, line); t.textContent = e.relation;
    line.addEventListener('click', ev => {{ ev.stopPropagation(); showEdge(e); }});
  }}
  for (const n of data.nodes){{
    if (!keep.has(n.id)) continue;
    const g = el('g', {{class:'node', transform:`translate(${{n.x}},${{n.y}})`}}, view);
    el('rect', {{x:-62, y:-16, width:124, height:32, rx:6, fill:COLORS[n.kind] || '#fff', stroke:'#30363d'}}, g);
    const tx2 = el('text', {{y:5, 'text-anchor':'middle', 'font-size':12, 'font-family':'sans-serif', fill:'#0b0e14'}}, g);
    tx2.textContent = n.label.length > 18 ? n.label.slice(0, 17) + '…' : n.label;
    const ti = el('title', {{}}, g); ti.textContent = n.title || n.label;
    g.addEventListener('click', ev => {{ ev.stopPropagation(); show(n); }});
  }}
}}
for (const id of ['q', 'opt-inferred', 't0', 't1']) document.getElementById(id).addEventListener('input', draw);
for (const c of document.querySelectorAll('[data-kind],[data-relation]')) c.addEventListener('change', draw);
apply(); draw();
</script>
</html>
"""
