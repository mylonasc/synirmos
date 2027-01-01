"""Acquire a Python repository and build one self-contained pinned graph snapshot.

The snapshot is a Synirmos ``KnowledgeBase`` workspace plus a private content-
addressed blob store, so browsing and source reading never depend on the original
checkout staying in place. All parsing is deterministic (Git tree capture, AST,
Markdown); no model or credentials are required.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any

import lmdb
import pygit2

from synirmos import KnowledgeBase, Ontology
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.graph import Properties, WriteLimits
from synirmos.core.models import TimeWindow
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.enrichment import parse_enriched
from synirmos.parsing.git import enrich_git_changes
from synirmos.parsing.ontology import git_blob_oid
from synirmos.parsing.registry import ParserRegistry
from synirmos.parsing.structural import enrich_paths
from synirmos.sources.git import GitHistory, MissingParentObject
from synirmos.sources.text_document import capture_bytes

MANIFEST_NAME = "snapshot.json"
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 24 * 1024 * 1024
MAX_LISTED_FILES = 4000
MAX_INGEST_FILES = 1500
# LMDB map size is an address-space reservation, not allocated disk: over-reserving
# is nearly free on 64-bit Linux, and the file grows only with actual pages.
DEFAULT_GRAPH_MAP_BYTES = 8 * 1024**3
MAX_GRAPH_MAP_BYTES = 256 * 1024**3
MEDIA_TYPES = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
}
_EXCLUDED_DIRS = {
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "build",
    "dist",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".idea",
    ".vscode",
    ".github",
}
_URL = re.compile(r"^(?:https?://|git://|ssh://|git@[\w.-]+:)")
_GITHUB_BLOB_BASE = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+$")
SYMBOL_LABELS = frozenset({"Class", "Function", "Method", "Interface", "TypeAlias"})


def _local_repo_url(path: Path) -> str:
    """A canonical identity for local checkouts, which have no remote URL."""
    return f"local.invalid/{hashlib.sha256(str(path).encode()).hexdigest()[:12]}"


_REGISTRY = ParserRegistry.default()
_PARSABLE_EXTENSIONS = frozenset(
    extension for enricher in _REGISTRY.enrichers for extension in enricher.extensions
)


@dataclass(frozen=True)
class SourceSpec:
    """Where one snapshot came from and which immutable revision it pins."""

    kind: str  # "git" or "directory"
    label: str  # display label (GitHub URL, or local path)
    clone_path: Path | None  # local git checkout or bare clone with the pinned objects
    git_url: str | None
    commit: str | None  # 40-hex pinned commit, or None for plain directories
    tree_digest: str  # stable digest of the captured listing
    repository_url: str = ""  # canonical identity used by captured Git records


def is_url(text: str) -> bool:
    return bool(_URL.match(text))


def _slug(text: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", text.rstrip("/").split("/")[-1]).strip("-.")
    return name or "repository"


def _acquire_git(
    url: str, cache_dir: Path, *, ref: str, depth: int, fresh: bool
) -> tuple[Path, str]:
    clone = cache_dir / f"{_slug(url)}-{hashlib.sha256(url.encode()).hexdigest()[:10]}"
    if clone.exists():
        if fresh:
            shutil.rmtree(clone)
        else:
            history = GitHistory.open(str(clone), repository_url=url)
            if history.has_commit(ref):
                history.close()
                return clone, str(
                    pygit2.Repository(clone).revparse_single(ref).peel(pygit2.Commit).id
                )
            history.close()
            shutil.rmtree(clone)
    cache_dir.mkdir(parents=True, exist_ok=True)
    history = GitHistory.clone(url, str(clone), depth=depth, bare=True)
    try:
        if not history.has_commit(ref):
            raise ValueError(f"ref {ref!r} is not present in the freshly cloned repository")
        sha = str(history.repository.revparse_single(ref).peel(pygit2.Commit).id)
    finally:
        history.close()
    return clone, sha


def _is_git_directory(path: Path) -> bool:
    try:
        pygit2.discover_repository(str(path))
    except Exception:  # pragma: no cover - pygit2 raises varied lookup errors
        return False
    return True


ProgressFn = Callable[[dict[str, Any]], None]
GrowthApprover = Callable[[int, int], bool]
"""``approver(current_bytes, proposed_bytes) -> approve?`` for LMDB map growth."""


def _emit(
    progress: ProgressFn | None,
    phase: str,
    *,
    done: int | None = None,
    total: int | None = None,
    detail: str = "",
) -> None:
    """Report one build milestone so callers can show live progress and logs.

    Events carry ``{"phase", "done", "total", "detail"}``; file- and commit-level
    events are per item, so renderers decide how much to print.
    """
    if progress is not None:
        progress({"phase": phase, "done": done, "total": total, "detail": detail})


def _lmdb_env(kb: KnowledgeBase):
    """The live ``lmdb.Env`` behind an open graph store, or None for other backends."""
    db = getattr(kb.graph, "_db", None)
    return getattr(getattr(db, "store", None), "env", None)


class GraphCapacityError(RuntimeError):
    """The graph store filled and could not grow (ceiling reached or growth denied)."""


def human_bytes(size: int) -> str:
    """Render a byte count compactly for log and prompt lines."""
    if size >= 1024**3:
        return f"{size / 1024**3:.1f} GiB"
    return f"{max(size // 1024**2, 1)} MiB"


def _ingest_with_growth(
    kb: KnowledgeBase,
    progress: ProgressFn | None,
    do_ingest: Callable[[], Any],
    approver: GrowthApprover | None = None,
):
    """Run an ingest; on ``MDB_MAP_FULL`` pause, optionally grow the map, and retry.

    LMDB's map size is an address-space reservation, so raising it at runtime via
    ``env.set_mapsize`` is cheap and needs no rebuild. One ingest is one write
    transaction, so a failed ingest left nothing partial behind and re-running it
    after the growth is safe. ``approver(current, proposed)`` is consulted before
    each growth; returning False aborts the build with a clear error instead.
    """
    while True:
        try:
            return do_ingest()
        except lmdb.MapFullError as exc:
            env = _lmdb_env(kb)
            if env is None:
                raise
            current = env.info()["map_size"]
            grown = min(current * 2, MAX_GRAPH_MAP_BYTES)
            if grown <= current:
                raise GraphCapacityError(
                    f"graph store exceeded the {human_bytes(MAX_GRAPH_MAP_BYTES)} growth "
                    "ceiling; narrow the source or lower --commits"
                ) from exc
            if approver is not None and not approver(current, grown):
                raise GraphCapacityError(
                    f"graph store is full at {human_bytes(current)} and growth was not "
                    "approved; rerun with --map-growth yes or a larger --graph-map-size"
                ) from exc
            env.set_mapsize(grown)
            _emit(
                progress,
                "lmdb",
                detail=(
                    f"map full at {human_bytes(current)}; grew graph store to {human_bytes(grown)}"
                ),
            )


def acquire(
    source: str,
    workspace: Path,
    *,
    ref: str = "HEAD",
    clone_depth: int = 64,
    fresh_clone: bool = False,
    progress: ProgressFn | None = None,
) -> SourceSpec:
    """Resolve the input to an immutable capture source; only explicit clones touch the network."""
    if is_url(source):
        url = source.removesuffix(".git")
        if url.endswith("/") or any(part in {".", ".."} for part in PurePosixPath(url).parts):
            raise ValueError(f"Unsupported repository URL: {source!r}")
        cache_dir = workspace.parent / f"{workspace.name}.repos"
        _emit(progress, "acquire", detail=f"cloning {url} (ref {ref}, depth {clone_depth})")
        clone, sha = _acquire_git(url, cache_dir, ref=ref, depth=clone_depth, fresh=fresh_clone)
        _emit(progress, "acquire", done=1, total=1, detail=f"pinned commit {sha[:8]}")
        return SourceSpec(
            kind="git",
            label=url,
            clone_path=clone,
            git_url=url,
            commit=sha,
            tree_digest=sha,
        )
    path = Path(source).expanduser().resolve(strict=True)
    if not path.is_dir():
        raise ValueError(f"Input path is not a directory: {path}")
    git_dir = pygit2.discover_repository(str(path)) if _is_git_directory(path) else None
    if git_dir:
        repository = pygit2.Repository(git_dir)
        sha = str(repository.revparse_single(ref).peel(pygit2.Commit).id)
        _emit(
            progress,
            "acquire",
            done=1,
            total=1,
            detail=f"local Git repository, pinned commit {sha[:8]}",
        )
        return SourceSpec(
            kind="git",
            label=str(path),
            clone_path=Path(git_dir),
            git_url=None,
            commit=sha,
            tree_digest=sha,
            repository_url=_local_repo_url(path),
        )
    _emit(progress, "acquire", done=1, total=1, detail=f"plain directory walk of {path}")
    return SourceSpec(
        kind="directory",
        label=str(path),
        clone_path=None,
        git_url=None,
        commit=None,
        tree_digest="",  # filled from the listing digest in build()
    )


def _excluded(path: PurePosixPath) -> bool:
    return any(part.startswith(".") or part in _EXCLUDED_DIRS for part in path.parts[:-1])


def _walk_directory(root: Path) -> Iterator[tuple[str, bytes]]:
    for dirpath, dirnames, filenames in os.walk(root):
        relative = (
            PurePosixPath(dirpath).relative_to(root) if dirpath != str(root) else PurePosixPath()
        )
        dirnames[:] = sorted(
            name for name in dirnames if not name.startswith(".") and name not in _EXCLUDED_DIRS
        )
        for name in sorted(filenames):
            path = (relative / name) if str(relative) != "." else PurePosixPath(name)
            if _excluded(path):
                continue
            try:
                data = (Path(dirpath) / name).read_bytes()
            except OSError:
                continue
            yield path.as_posix(), data


def _iter_captures(spec: SourceSpec) -> Iterator[tuple[str, bytes]]:
    if spec.kind == "directory":
        yield from _walk_directory(Path(spec.label))
        return
    assert spec.clone_path and spec.commit
    with GitHistory.open(
        str(spec.clone_path), repository_url=spec.repository_url or spec.git_url or spec.label
    ) as git:
        for entry in git.snapshots(spec.commit, max_blob_bytes=MAX_FILE_BYTES):
            if entry.kind != "blob" or entry.content_status != "inspected":
                continue
            if entry.is_binary or entry.is_lfs_pointer:
                continue
            raw = git.read_blob(entry.object_id)
            if raw is not None:
                yield entry.path, raw


def _store_blob(blobs_dir: Path, oid: str, data: bytes) -> None:
    target = blobs_dir / oid[:2] / oid
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_bytes(data)


def _utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    return True


def _with_facets(batch, facets: dict[str, str]):
    """Attach stable path/language/kind facets so retrieval can filter by repository region."""

    def annotate(item, metadata):
        return item.model_copy(update={"metadata": Properties(metadata)})

    def symbol(entity):
        props = entity.metadata.to_dict()
        module = PurePosixPath(facets["path"]).with_suffix("").parts
        if module[-1] == "__init__":
            module = module[:-1]
        return annotate(
            entity, {**props, **facets, "qualified_name": ".".join((*module, props["qualname"]))}
        )

    return replace(
        batch,
        entities=tuple(symbol(e) if e.label in SYMBOL_LABELS else e for e in batch.entities),
        passages=tuple(annotate(p, {**p.metadata.to_dict(), **facets}) for p in batch.passages),
        relations=tuple(
            annotate(r, {**r.metadata.to_dict(), **facets})
            if r.predicate in {"CONTAINS", "DEFINES", "IMPORTS", "OF_FILE"}
            else r
            for r in batch.relations
        ),
    )


def _sync_hybrid_index(kb: KnowledgeBase, at: datetime) -> dict:
    try:
        # Pin the *current* view: as_of selects an historical read point, while the
        # snapshot's knowledge time is already fixed on every record via timing.
        generation = kb.sync_index()
        status = kb.index_status()
    except ImportError:
        return {"index_ready": False, "indexed_at": None, "generation": None}
    return {
        "index_ready": bool(status.ready),
        "indexed_at": at.isoformat(),
        "generation": generation,
    }


def build(
    source: str,
    workspace: Path,
    *,
    ref: str = "HEAD",
    commits: int = 20,
    max_files: int = MAX_INGEST_FILES,
    clone_depth: int = 64,
    reuse: bool = False,
    progress: ProgressFn | None = None,
    graph_map_size_bytes: int = DEFAULT_GRAPH_MAP_BYTES,
    map_growth_approver: GrowthApprover | None = None,
    hybrid_index: bool = True,
) -> dict:
    """Build one pinned snapshot: folder structure, symbols, docs, optional Git history.

    ``progress`` receives ``{"phase", "done", "total", "detail"}`` events so callers
    can show live logs instead of silence while the snapshot is built.
    ``graph_map_size_bytes`` pre-sizes the embedded graph store; if it still fills
    up, ``map_growth_approver`` is asked before the map is grown and the ingest
    retried (``None`` grows automatically).
    """
    workspace = workspace.expanduser()
    if workspace.exists() and any(workspace.iterdir()):
        if not reuse:
            raise ValueError(f"{workspace} is not empty; pass --reuse or choose a new directory")
        if not (workspace / MANIFEST_NAME).is_file():
            raise ValueError(f"{workspace} exists but is not a completed snapshot")
        _emit(progress, "reuse", detail=f"reusing completed snapshot in {workspace}")
        return build_report(workspace)
    spec = acquire(source, workspace, ref=ref, clone_depth=clone_depth, progress=progress)
    _emit(progress, "listing", detail="capturing the file listing")
    at = datetime.now(UTC)
    source_instance = (
        f"repo:{spec.git_url.removeprefix('https://').lower()}"
        if spec.git_url
        else f"repo:{_slug(spec.label)}"
    )
    timing = RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at)
    registry = ParserRegistry.default()
    blobs_dir = workspace / "blobs"
    manifest = {
        "format": 1,
        "repository": spec.label,
        "kind": spec.kind,
        "github_url": (
            spec.git_url if spec.git_url and _GITHUB_BLOB_BASE.fullmatch(spec.git_url) else None
        ),
        "commit": spec.commit,
        "ref": ref if spec.commit else None,
        "built_at": at.isoformat(),
        "files": {},
        "revisions": {},
        "gaps": {},
        "embeddings": None,
        "commits_ingested": 0,
        "graph_map_size_bytes": graph_map_size_bytes,
    }
    counts: Counter = Counter()
    listing: dict[str, bytes] = {}
    total = 0
    for path, data in _iter_captures(spec):
        clean = PurePosixPath(path)
        if clean.is_absolute() or ".." in clean.parts or str(clean) != path:
            counts["excluded"] += 1
            continue
        if len(listing) >= MAX_LISTED_FILES:
            manifest["gaps"]["listing-truncated"] = [f"capped at {MAX_LISTED_FILES} files"]
            break
        if len(data) > MAX_FILE_BYTES or not _utf8(data):
            manifest["gaps"][path] = ["oversized" if len(data) > MAX_FILE_BYTES else "non-utf8"]
            continue
        listing[path] = data
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise ValueError("repository exceeds the explorer's total UTF-8 input budget")
    if not listing:
        raise ValueError("no eligible UTF-8 files found under the selected source")
    _emit(
        progress,
        "listed",
        done=len(listing),
        total=len(listing),
        detail=f"{len(listing)} eligible files ({counts['excluded']} excluded)",
    )
    if spec.kind == "directory":
        digest = hashlib.sha256("\n".join(sorted(listing)).encode()).hexdigest()[:16]
        spec = replace(spec, tree_digest=digest)

    # mkdir is exclusive so a failed build is never mistaken for a ready snapshot.
    workspace.mkdir(parents=True, exist_ok=True)
    embeddings = HashEmbeddings(dimension=32) if hybrid_index and _lancedb_available() else None
    if embeddings is not None:
        manifest["embeddings"] = "offline-hash-32"
    ontology = Ontology.structural()
    with KnowledgeBase.open(
        workspace / "kb",
        ontology=ontology,
        embeddings=embeddings,
        graph_map_size_bytes=graph_map_size_bytes,
    ) as kb:
        # 1. Folder structure metadata: one deterministic observation over the full listing.
        _ingest_with_growth(
            kb,
            progress,
            lambda: kb.ingest(
                sorted(listing),
                parser=enrich_paths,
                source_instance=source_instance,
                revision_id=f"tree:{spec.tree_digest[:12]}",
                observed_at=at,
                limits=WriteLimits.for_large_document(max_records=12000),
            ),
            map_growth_approver,
        )
        counts["listed"] = len(listing)
        _emit(
            progress,
            "tree",
            done=1,
            total=1,
            detail=f"folder structure captured for {len(listing)} files",
        )
        # 2. Version-addressed content: symbols, docstrings, sections, imports per file.
        parsed = 0
        for path in sorted(
            listing, key=lambda p: (PurePosixPath(p).suffix.lower() not in MEDIA_TYPES, p)
        ):
            data = listing[path]
            suffix = PurePosixPath(path).suffix.lower()
            capture = capture_bytes(
                data,
                document=TextDocument(
                    key=SourceKey(source_instance=source_instance, native_key=path)
                ),
                media_type=MEDIA_TYPES.get(suffix, "text/plain"),
                timing=timing,
                native_revision=spec.tree_digest or "tree",
            )
            enricher = registry.resolve(capture)
            if enricher is None:
                counts["unparsed"] += 1
                continue
            if parsed >= max_files:
                manifest["gaps"].setdefault("parse-truncated", []).append(path)
                continue
            parsed += 1
            facets = {
                "path": path,
                "language": enricher.language,
                "source_kind": "docs" if suffix in MEDIA_TYPES else "code",
            }
            batch = _with_facets(parse_enriched(capture, enricher.parser), facets)
            report = _ingest_with_growth(
                kb,
                progress,
                lambda batch=batch, capture=capture, facets=facets: kb.ingest(
                    batch,
                    capture=capture,
                    metadata={"repository": source_instance, **facets},
                    limits=WriteLimits.for_large_document(max_records=12000),
                ),
                map_growth_approver,
            )
            if report.diagnostics:
                manifest["gaps"][path] = list(report.diagnostics)
            _emit(
                progress,
                "file",
                done=parsed,
                total=len(listing),
                detail=f"{path} (+{report.entities} entities, +{report.passages} passages)",
            )
            _store_blob(blobs_dir, git_blob_oid(data), data)
            oid = git_blob_oid(data)
            manifest["files"][path] = {
                "oid": oid,
                "revision": capture.revision.revision_id,
                "language": enricher.language,
                "source_kind": facets["source_kind"],
                "size": len(data),
            }
            manifest["revisions"][capture.revision.revision_id] = path
            counts[enricher.language] += 1
            counts["entities"] += report.entities
            counts["relationships"] += report.relationships
            counts["passages"] += report.passages
        _emit(
            progress,
            "files",
            done=parsed,
            total=len(listing),
            detail=(
                f"parsed {parsed} files: {counts['entities']} entities, "
                f"{counts['relationships']} relationships, {counts['passages']} passages"
            ),
        )
        # 3. Optional Git history: commits, changes and prior file versions.
        if commits and spec.kind == "git" and spec.clone_path and spec.commit:
            _emit(progress, "commits", detail=f"reading up to {commits} commits of history")
            manifest["commits_ingested"] = _ingest_commits(
                kb,
                spec,
                source_instance=source_instance,
                limit=commits,
                now=at,
                progress=progress,
                approver=map_growth_approver,
            )
        env = _lmdb_env(kb)
        if env is not None:
            # Readers must reopen the environment with at least the size that was
            # actually used, so persist the effective (possibly grown) reservation.
            manifest["graph_map_size_bytes"] = env.info()["map_size"]
        _emit(progress, "index", detail="syncing the hybrid search index")
        index = _sync_hybrid_index(kb, at) if hybrid_index else {"index_ready": False}
        manifest.update(index)
        _emit(
            progress,
            "index",
            done=1,
            total=1,
            detail=(
                "hybrid index ready"
                if index["index_ready"]
                else "hybrid index unavailable; using Cypher text search"
            ),
        )
        manifest["counts"] = dict(counts)
        _emit(progress, "census", done=1, total=1, detail="counting nodes and relationships")
        manifest["graph_summary"] = graph_summary(kb)
    manifest["blobs"] = True
    pending = workspace / f"{MANIFEST_NAME}.pending"
    pending.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    pending.replace(workspace / MANIFEST_NAME)
    _emit(progress, "ready", done=1, total=1, detail=f"snapshot written to {workspace}")
    return manifest


def _lancedb_available() -> bool:
    try:
        import lancedb  # noqa: F401
    except ImportError:
        return False
    return True


def _ingest_commits(
    kb: KnowledgeBase,
    spec: SourceSpec,
    *,
    source_instance: str,
    limit: int,
    now: datetime,
    progress: ProgressFn | None = None,
    approver: GrowthApprover | None = None,
) -> int:
    """Attach the newest commits' first-parent changes to the pinned graph."""
    assert spec.clone_path and spec.commit
    with GitHistory.open(
        str(spec.clone_path), repository_url=spec.repository_url or spec.git_url or spec.label
    ) as git:
        window = TimeWindow(start=datetime(2000, 1, 1, tzinfo=UTC), end=now + timedelta(minutes=1))
        selection = git.select(spec.commit, window, max_depth=limit + 2)
        recent = sorted(
            selection.selected_commits, key=lambda record: (record.committed_at, record.sha)
        )[-limit:]
        ingested = 0
        for index, record in enumerate(reversed(recent), start=1):
            subject = (
                record.message.strip().splitlines()[0] if record.message.strip() else "(no message)"
            )
            try:
                changes = list(git.changes(record.sha))
            except (MissingParentObject, pygit2.GitError):
                _emit(
                    progress,
                    "commit",
                    done=index,
                    total=len(recent),
                    detail=f"{record.sha[:8]} {subject} (history beyond the clone depth)",
                )
                continue
            if not changes:
                _emit(
                    progress,
                    "commit",
                    done=index,
                    total=len(recent),
                    detail=f"{record.sha[:8]} {subject} (no changes)",
                )
                continue
            observed = min(record.committed_at, now)
            try:
                _ingest_with_growth(
                    kb,
                    progress,
                    lambda changes=changes, record=record, observed=observed: kb.ingest(
                        changes,
                        parser=partial(enrich_git_changes, commits={record.sha: record}),
                        source_instance=source_instance,
                        revision_id=f"git:{record.sha}",
                        observed_at=observed,
                        limits=WriteLimits.for_large_document(max_records=12000),
                    ),
                    approver,
                )
            except ValueError:
                _emit(
                    progress,
                    "commit",
                    done=index,
                    total=len(recent),
                    detail=f"{record.sha[:8]} {subject} (rejected by write limits)",
                )
                continue
            ingested += 1
            _emit(
                progress,
                "commit",
                done=index,
                total=len(recent),
                detail=f"{record.sha[:8]} {subject} ({len(changes)} changes)",
            )
        return ingested


def graph_summary(kb: KnowledgeBase) -> dict:
    """Live label/predicate census for the UI header and schema panel.

    Census uses GestaltDB's native label/type indexes: full ``MATCH ()-[r]->()``
    Cypher scans take minutes on large graphs, the index counts take
    milliseconds and agree exactly with the scans.
    """
    labels = kb.graph.all_label_counts()
    predicates = kb.graph.all_relation_counts()
    nodes = kb.cypher("MATCH (n) RETURN count(n) AS count").records
    hidden = {"Evidence", "EnrichmentObservation", "LocalOntologyDefinition"}
    return {
        "nodes": nodes[0]["count"] if nodes else sum(labels.values()),
        "edges": sum(predicates.values()),
        "labels": [
            {"label": label, "count": count}
            for label, count in sorted(labels.items(), key=lambda item: (-item[1], item[0]))
            if label not in hidden
        ],
        "predicates": [
            {"predicate": predicate, "count": count}
            for predicate, count in sorted(predicates.items(), key=lambda item: (-item[1], item[0]))
        ],
    }


def build_report(workspace: Path) -> dict:
    """Reuse an existing snapshot's manifest without rebuilding."""
    manifest = json.loads((workspace / MANIFEST_NAME).read_text(encoding="utf-8"))
    if manifest.get("format") != 1:
        raise ValueError("Unsupported snapshot manifest; rebuild into a new directory")
    return manifest
