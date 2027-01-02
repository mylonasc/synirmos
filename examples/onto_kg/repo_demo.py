"""Local, commit-pinned repository intelligence. Run with ``--help`` for commands."""

import argparse
import json
import re
import sys
from bisect import bisect_right
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal
from urllib.parse import quote

import pygit2

from synirmos import KnowledgeBase, Ontology, ProgressCallback, ProgressUpdate
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import ContentReference, TextDocument
from synirmos.core.graph import Properties, WriteLimits
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.enrichment import parse_enriched
from synirmos.sources.git import GitHistory
from synirmos.sources.text_document import capture_bytes

from .repo_demo_links import SYMBOL_LABELS, index_symbols, link_docs
from .repo_demo_models import openai_embeddings
from .repo_demo_parsers import MAX_FILE_BYTES, registry

TF_GNNS = "https://github.com/mylonasc/tf_gnns"
_MANIFEST = "snapshot.json"
_MAX_TOTAL_BYTES = 16 * 1024 * 1024
_MEDIA_TYPES = {".md": "text/markdown", ".markdown": "text/markdown", ".rst": "text/x-rst"}
REPO_PREDICATES = ("DOCUMENTS", "DEFINES", "CONTAINS", "OF_FILE", "MENTIONS_SYMBOL")


def _open(workspace: Path, *, linked: bool = False, embeddings=None) -> KnowledgeBase:
    relations = {"DOCUMENTS": {"definition": "An explicit Sphinx automodule directive."}}
    if linked:
        relations["MENTIONS_SYMBOL"] = {
            "definition": "An explicit documentation tag resolved to a unique code symbol."
        }
    ontology = Ontology.compose(
        Ontology.structural("code"),
        Ontology.from_dict({"relations": relations}),
    )
    return KnowledgeBase.open(workspace / "kb", ontology=ontology, embeddings=embeddings)


def _embedder(config):
    return openai_embeddings(**config) if config else HashEmbeddings(dimension=32)


def _with_facets(batch, facets):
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
            if r.predicate in {"CONTAINS", "DEFINES", "DOCUMENTS", "IMPORTS"}
            else r
            for r in batch.relations
        ),
    )


def build(
    repo: Path,
    workspace: Path,
    *,
    ref: str = "HEAD",
    url: str = TF_GNNS,
    max_files: int = 500,
    embedding_model: str | None = None,
    embedding_dimensions: int | None = None,
    on_progress: ProgressCallback | None = None,
) -> dict:
    """Capture a tree, not its diff or the working directory. Publish readiness last."""
    if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", url):
        raise ValueError("Use an HTTPS GitHub repository URL without a trailing slash or .git")
    if url.endswith(".git") or any(part in {".", ".."} for part in url.split("/")[3:]):
        raise ValueError("Use an HTTPS GitHub repository URL without a trailing slash or .git")
    if not 1 <= max_files <= 1024:
        raise ValueError("max_files must be between 1 and 1024")
    repo = repo.resolve(strict=True)
    at = datetime.now(UTC)
    timing = RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at)
    source = f"repo:{url.removeprefix('https://').lower()}"
    embed_config = (
        {"model": embedding_model, "dimensions": embedding_dimensions} if embedding_model else None
    )
    manifest = {
        "format": 1,
        "repository": url,
        "files": {},
        "gaps": {},
        "linked": True,
        "embeddings": embed_config,
    }
    counts: Counter = Counter()
    base_registry = registry({})
    extensions = {ext for item in base_registry.enrichers for ext in item.extensions}
    with GitHistory.open(str(repo), repository_url=url) as git:
        sha = str(git.repository.revparse_single(ref).peel(pygit2.Commit).id)
        manifest.update(commit=sha, git_dir=git.repository.path)
        blobs: dict[str, bytes] = {}
        python_files: dict[str, str] = {}
        total = selected = 0
        for entry in git.snapshots(sha, max_blob_bytes=MAX_FILE_BYTES):
            path = PurePosixPath(entry.path)
            if path.suffix.lower() not in extensions or any(p.startswith(".") for p in path.parts):
                counts["outside-policy"] += 1
                continue
            selected += 1
            if selected > max_files:
                raise ValueError("Tree exceeds max_files; no snapshot was published")
            if entry.kind != "blob" or entry.content_status != "inspected":
                manifest["gaps"][entry.path] = [
                    entry.kind if entry.kind != "blob" else entry.content_status
                ]
                continue
            if entry.is_binary or entry.is_lfs_pointer:
                manifest["gaps"][entry.path] = ["lfs-pointer" if entry.is_lfs_pointer else "binary"]
                continue
            raw = git.read_blob(entry.object_id)
            if raw is None:
                manifest["gaps"][entry.path] = ["unavailable"]
                continue
            try:
                raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                manifest["gaps"][entry.path] = ["non-utf8"]
                continue
            total += len(raw)
            if total > _MAX_TOTAL_BYTES:
                raise ValueError("Tree exceeds the demo's total input byte limit")
            blobs[entry.path] = raw
            if path.suffix == ".py":
                python_files[entry.path] = entry.object_id
            manifest["files"][entry.path] = {"oid": entry.object_id}

    if not blobs:
        raise ValueError("No eligible UTF-8 files in the selected tree")
    # mkdir is exclusive. Failed builds are never opened by the read commands or reused.
    workspace.mkdir(parents=True, exist_ok=False)
    parsers = registry(python_files)
    aliases = {}
    with _open(workspace, linked=True, embeddings=_embedder(embed_config)) as kb:
        for path in sorted(
            blobs, key=lambda p: (PurePosixPath(p).suffix.lower() in _MEDIA_TYPES, p)
        ):
            raw = blobs[path]
            suffix = PurePosixPath(path).suffix.lower()
            capture = capture_bytes(
                raw,
                document=TextDocument(key=SourceKey(source_instance=source, native_key=path)),
                timing=timing,
                native_revision=sha,
                media_type=_MEDIA_TYPES.get(suffix, "text/plain"),
            )
            parser = parsers.resolve(capture)
            if parser is None:
                raise ValueError(f"No parser registered for selected file {path!r}")
            facets = {
                "path": path,
                "language": parser.language,
                "source_kind": "docs" if suffix in _MEDIA_TYPES else "code",
            }
            batch = _with_facets(parse_enriched(capture, parser.parser), facets)
            if suffix in _MEDIA_TYPES:
                batch = link_docs(capture, batch, aliases)
                counts["symbol_links"] += sum(
                    r.predicate == "MENTIONS_SYMBOL" for r in batch.relations
                )
            else:
                index_symbols(batch, aliases)
            result = kb.ingest(
                batch,
                capture=capture,
                metadata={"repository": source, **facets},
                limits=WriteLimits.for_large_document(max_records=12000),
                on_progress=on_progress,
            )
            if result.diagnostics:
                manifest["gaps"][path] = list(result.diagnostics)
            manifest["files"][path]["revision"] = capture.revision.revision_id
            counts[parser.language] += 1
            counts["entities"] += result.entities
            counts["relationships"] += result.relationships
            counts["passages"] += result.passages
        cutoff = datetime.now(UTC)
        manifest["indexed_at"] = cutoff.isoformat()
        manifest["generation"] = kb.sync_index(as_of=cutoff, on_progress=on_progress)
        if not kb.index_status(as_of=cutoff).ready:
            raise ValueError("Snapshot index is not ready")
        manifest["graph_commit"] = kb.index_status().graph_commit
    manifest["counts"] = dict(counts)
    pending = workspace / "snapshot.pending"
    pending.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    pending.replace(workspace / _MANIFEST)
    return {key: value for key, value in manifest.items() if key not in {"files", "git_dir"}}


def _load(workspace: Path) -> dict:
    path = workspace / _MANIFEST
    if not path.is_file() or not (workspace / "kb" / "graph").is_dir():
        raise ValueError("Not a ready snapshot; build into a new directory first")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("format") != 1:
        raise ValueError("Unsupported snapshot manifest")
    return manifest


def snapshot_info(workspace: Path) -> dict:
    """Public summary for local clients; do not disclose the Git object store's path."""
    manifest = _load(workspace)
    return {
        key: manifest[key] for key in ("repository", "commit", "indexed_at", "counts", "gaps")
    } | {
        "embeddings": (manifest.get("embeddings") or {}).get("model", "offline-hash"),
        "linked": bool(manifest.get("linked")),
    }


def _line_offsets(raw: bytes) -> list[int]:
    starts = [0, *(m.end() for m in re.finditer(rb"\r\n|\r|\n", raw))]
    return starts[:-1] if starts[-1] == len(raw) else starts


def _location(manifest: dict, path: str, start: int, end: int) -> dict:
    sha = manifest["commit"]
    return {
        "commit": sha,
        "path": path,
        "start_line": start,
        "end_line": end,
        "url": f"{manifest['repository']}/blob/{sha}/{quote(path)}#L{start}-L{end}",
    }


def _blob(git: GitHistory, manifest: dict, path: str) -> bytes:
    raw = git.read_blob(manifest["files"][path]["oid"])
    if raw is None:
        raise ValueError(f"Pinned blob no longer available for {path!r}; restore the Git checkout")
    return raw


def read_lines(workspace: Path, path: str, start: int, end: int) -> dict:
    """Open only captured paths, with a bounded line window, at the pinned commit."""
    if not 1 <= start <= end < start + 80:
        raise ValueError("Read requires an inclusive range of 1 to 80 positive lines")
    manifest = _load(workspace)
    if path not in manifest["files"]:
        raise ValueError("Path is not among the files captured in this snapshot")
    with GitHistory.open(manifest["git_dir"], repository_url=manifest["repository"]) as git:
        raw = _blob(git, manifest, path)
    starts = _line_offsets(raw)
    if end > len(starts):
        raise ValueError(f"Requested range exceeds the {len(starts)} lines in {path}")
    text = raw[starts[start - 1] : starts[end] if end < len(starts) else len(raw)].decode("utf-8")
    return {
        **_location(manifest, path, start, end),
        "text": text[:12000],
        "truncated": len(text) > 12000,
    }


def _cite(manifest: dict, result: dict) -> dict:
    revisions = {item["revision"]: path for path, item in manifest["files"].items()}
    cache: dict[str, tuple[ContentReference, list[int]]] = {}
    with GitHistory.open(manifest["git_dir"], repository_url=manifest["repository"]) as git:
        for citation in result["citations"]:
            span = citation.get("span")
            if span is None or (path := revisions.get(span["revision_id"])) is None:
                continue
            if path not in cache:
                raw = _blob(git, manifest, path)
                cache[path] = (ContentReference.from_bytes(raw), _line_offsets(raw))
            digest, starts = cache[path]
            if digest != ContentReference.model_validate(span["content"]):
                raise ValueError(f"Citation does not match pinned blob for {path!r}")
            start = bisect_right(starts, span["start"])
            end = bisect_right(starts, span["end"] - 1)
            citation["source"] = _location(manifest, path, start, end)
    return {
        "repository": manifest["repository"],
        "commit": manifest["commit"],
        "ingest_gaps": manifest["gaps"],
        **result,
    }


def search(
    workspace: Path,
    query: str,
    *,
    kind: str | None = None,
    path: str | None = None,
    path_prefix: str | None = None,
    language: str | None = None,
    entity_type: str | None = None,
    mode: Literal["lexical", "hybrid"] = "lexical",
    expand: bool = False,
) -> dict:
    if not query.strip() or len(query) > 1000:
        raise ValueError("Search requires a query of 1 to 1000 characters")
    manifest = _load(workspace)
    if path and path_prefix:
        raise ValueError("Provide either path or path_prefix")
    filters = {
        key: value
        for key, value in {
            "source_kind": kind,
            "path": path or ({"$prefix": path_prefix} if path_prefix else None),
            "language": language,
        }.items()
        if value
    }
    embedder = _embedder(manifest.get("embeddings")) if mode == "hybrid" else None
    with _open(workspace, linked=bool(manifest.get("linked")), embeddings=embedder) as kb:
        result = kb.retrieve(
            query,
            mode=mode,
            as_of=datetime.fromisoformat(manifest["indexed_at"]),
            filters=filters,
            seed_kinds=("entity",) if entity_type else ("entity", "chunk"),
            entity_types=(entity_type,) if entity_type else None,
            predicates=("MENTIONS_SYMBOL", "DOCUMENTS", "DEFINES") if expand else None,
            top_k=8,
            hops=1 if expand else 0,
            max_tokens=2600,
        )
    if result.diagnostics.generation_id != manifest["generation"]:
        raise ValueError("Search index does not match the published snapshot generation")
    return _cite(manifest, result.to_dict())


def related(
    workspace: Path, entity: str, *, hops: int = 1, predicates: tuple[str, ...] = REPO_PREDICATES
) -> dict:
    if not 1 <= hops <= 2 or not set(predicates) <= set(REPO_PREDICATES):
        raise ValueError("Use 1–2 hops and the demo's structural predicates")
    manifest = _load(workspace)
    with _open(workspace, linked=bool(manifest.get("linked"))) as kb:
        result = kb.retrieve(
            mode="graph",
            as_of=datetime.fromisoformat(manifest["indexed_at"]),
            entity_ids=(entity,),
            predicates=predicates,
            hops=hops,
            top_k=8,
            fanout=8,
            max_tokens=3000,
        )
    return _cite(manifest, result.to_dict())


def _stderr_progress(update: ProgressUpdate) -> None:
    """Render compact progress lines on stderr so stdout remains valid JSON."""
    if update.operation == "ingest" and update.phase != "completed":
        return
    if update.operation == "sync_index" and update.phase not in {
        "started",
        "embedding",
        "indexing",
        "completed",
    }:
        return
    counter = (
        f" {update.processed_items}/{update.total_items}" if update.total_items is not None else ""
    )
    target = f" {update.source_key}" if update.source_key else ""
    print(
        f"[{update.elapsed_ms / 1000.0:6.1f}s] {update.operation}:{update.phase}"
        f"{counter}{target} — {update.message}",
        file=sys.stderr,
        flush=True,
    )


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("build", help="Index one Git tree into a new workspace")
    ingest.add_argument("repo", type=Path)
    ingest.add_argument("workspace", type=Path)
    ingest.add_argument("--ref", default="HEAD")
    ingest.add_argument("--url", default=TF_GNNS)
    ingest.add_argument("--max-files", type=int, default=500)
    ingest.add_argument(
        "--embedding-model", help="OpenAI-compatible embedding model; omit for offline hash vectors"
    )
    ingest.add_argument("--embedding-dimensions", type=int)
    ingest.add_argument(
        "--progress",
        action="store_true",
        help="Stream build and index progress lines to stderr while keeping JSON on stdout",
    )
    query = commands.add_parser("search", help="Find symbols and passages")
    query.add_argument("workspace", type=Path)
    query.add_argument("query")
    query.add_argument("--kind", choices=("code", "docs"))
    query.add_argument("--path", help="Restrict results to an exact repo-relative path")
    query.add_argument("--path-prefix")
    query.add_argument("--language")
    query.add_argument("--mode", choices=("lexical", "hybrid"), default="lexical")
    graph = commands.add_parser("related", help="Expand a returned entity ID in either direction")
    graph.add_argument("workspace", type=Path)
    graph.add_argument("entity")
    graph.add_argument("--hops", type=int, choices=(1, 2), default=1)
    graph.add_argument("--predicate", action="append", choices=REPO_PREDICATES)
    read = commands.add_parser("read", help="Open a cited range from the original Git blob")
    read.add_argument("workspace", type=Path)
    read.add_argument("path")
    read.add_argument("start", type=int)
    read.add_argument("end", type=int)
    args = cli.parse_args()
    try:
        if args.command == "build":
            result = build(
                args.repo,
                args.workspace,
                ref=args.ref,
                url=args.url,
                max_files=args.max_files,
                embedding_model=args.embedding_model,
                embedding_dimensions=args.embedding_dimensions,
                on_progress=_stderr_progress if args.progress else None,
            )
        elif args.command == "search":
            result = search(
                args.workspace,
                args.query,
                kind=args.kind,
                path=args.path,
                mode=args.mode,
                language=args.language,
                path_prefix=args.path_prefix,
            )
        elif args.command == "related":
            result = related(
                args.workspace,
                args.entity,
                hops=args.hops,
                predicates=tuple(args.predicate or REPO_PREDICATES),
            )
        else:
            result = read_lines(args.workspace, args.path, args.start, args.end)
    except (ValueError, OSError, KeyError, pygit2.GitError) as exc:
        cli.exit(2, f"repo-demo: {exc}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
