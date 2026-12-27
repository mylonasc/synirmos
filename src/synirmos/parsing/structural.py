"""Deterministic structure from selected native listings and captured Markdown."""

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

from ..core.contracts import ArtifactSpec, canonical_json, json_fingerprint
from ..sources.text_document import CapturedDocument
from .enrichment import Enricher
from .ontology import emit_file, emit_file_version, git_blob_oid
from .text import TextParser

_MAX_FOREIGN_KEYS = 4096
_RECORD_ARTIFACT = ArtifactSpec(
    implementation="synirmos.parsing.structural.enrich_records",
    implementation_version="1",
    config_fingerprint=json_fingerprint({"max_foreign_keys": _MAX_FOREIGN_KEYS}),
)
_PATH_ARTIFACT = ArtifactSpec(
    implementation="synirmos.parsing.structural.enrich_paths",
    implementation_version="1",
    config_fingerprint=json_fingerprint("normalized-posix-paths-v1"),
)


@dataclass(frozen=True)
class Record:
    """A selected structured row, plus named foreign keys in the same source."""

    kind: str
    key: str
    fields: dict
    references: tuple[tuple[str, str, str], ...] = ()


def enrich_records(rows: Iterable[Record], out: Enricher) -> None:
    """Read selected rows once; resolve forward keys without creating absent rows."""
    out.describe_parser(_RECORD_ARTIFACT)
    entities = {}
    pending = []
    for row in rows:
        key = (row.kind, row.key)
        if key in entities:
            raise ValueError(f"Ambiguous record key: {key!r}")
        locator = canonical_json(list(key))
        owner = out.entity(row.kind, key=row.key, evidence=locator, metadata=row.fields)
        entities[key] = owner
        for predicate, target_kind, target_key in row.references:
            if len(pending) >= _MAX_FOREIGN_KEYS:
                out.note("foreign-key-limit")
                break
            pending.append((owner, predicate, (target_kind, target_key), locator))
    for owner, predicate, key, locator in pending:
        if (target := entities.get(key)) is None:
            out.note("unresolved-foreign-key")
        else:
            out.relate(owner, predicate, target, evidence=locator)


def enrich_paths(paths: Iterable[str], out: Enricher) -> None:
    """Parse an explicit list of file paths; never enumerate or open a filesystem."""
    out.describe_parser(_PATH_ARTIFACT)
    for name in paths:
        path = PurePosixPath(name)
        if path.is_absolute() or not path.parts or ".." in path.parts or str(path) != name:
            raise ValueError(f"Expected a normalized relative POSIX file path: {name!r}")
        previous = None
        for depth in range(1, len(path.parts) + 1):
            key = "/".join(path.parts[:depth])
            locator = f"path:{key}"
            if depth == len(path.parts):
                owner = emit_file(out, key, evidence=locator)
            else:
                owner = out.entity("Folder", key=key, evidence=locator, metadata={"path": key})
            if previous is not None:
                out.relate(previous, "CONTAINS", owner, evidence=locator)
            previous = owner


def enrich_markdown(source: CapturedDocument, out: Enricher) -> None:
    """Use the shared Markdown parser once; sections attach to the versioned file."""
    revision = source.revision
    if revision.media_type != "text/markdown":
        raise ValueError("Expected an explicitly captured Markdown document")
    parsed = TextParser().parse(revision, source.data)
    out.describe_parser(
        ArtifactSpec(
            implementation="synirmos.parsing.structural.enrich_markdown",
            implementation_version="2",
            config_fingerprint=json_fingerprint(
                {"text_parser": parsed.parser.fingerprint, "version_addressed": True}
            ),
        )
    )
    path = revision.document.key.native_key
    blob_oid = git_blob_oid(source.data)
    _, version = emit_file_version(out, path, blob_oid)
    for section in parsed.sections:
        if section.span.start == section.span.end:
            continue
        meta = {
            "language": "markdown",
            "heading": section.heading,
            "level": section.level,
            "slug": section.slug,
        }
        child = out.entity(
            "Section",
            key=canonical_json([path, blob_oid, section.ordinal]),
            evidence=section.span,
            metadata=meta,
        )
        out.relate(version, "CONTAINS", child, evidence=section.span)
        out.passage(section.span, owner=child, metadata=meta)
    for link in parsed.links:
        reference = out.entity(
            "LinkReference",
            key=canonical_json([path, blob_oid, link.target]),
            evidence=f"link:{link.target}",
            metadata={"target": link.target},
        )
        out.relate(version, "REFERENCES", reference, evidence=link.span)
    if parsed.truncated:
        out.note("markdown-truncated")
