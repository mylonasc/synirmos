"""Pure document-view projections for captured repository objects; no fetching.

Each function maps an already-captured source object (commit, work item,
repository path) to a stable `TextDocument` identity with an `OriginReference`
binding. Projection performs no I/O, network, or clock reads: content bytes and
observation timing are supplied separately by the caller through the explicit
capture path. Docstrings additionally require the original frozen blob bytes.
"""

from __future__ import annotations

import hashlib
import io
import tokenize
from typing import TYPE_CHECKING

from ..core.contracts import SourceKey
from ..core.documents import (
    ContentMismatchError,
    DocumentLimitError,
    DocumentLimits,
    OriginReference,
    TextDocument,
)
from ..core.temporal import RevisionTiming
from .text_document import CapturedDocument, capture_bytes

if TYPE_CHECKING:
    from ..processing.repository.content import ParsedContent, SnapshotContent


def _source_instance(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("source_instance must be a nonblank string")
    return value


def docstrings_from_content(
    snapshot: SnapshotContent,
    content: ParsedContent,
    *,
    data: bytes,
    source_instance: str,
    timing: RevisionTiming,
    limits: DocumentLimits | None = None,
) -> tuple[CapturedDocument, ...]:
    """Capture the literal interiors of one trusted Python snapshot, in source order.

    Keep escapes, indentation and line endings verbatim so document offsets
    translate directly to blob offsets. Never use the cleaned display preview.
    """
    instance = _source_instance(source_instance)
    limits = limits or DocumentLimits()
    if (
        snapshot.content_id != content.content_id
        or snapshot.oid != content.oid
        or hashlib.sha256(data).hexdigest() != content.sha256
    ):
        raise ContentMismatchError("snapshot, parsed content and blob must match")
    code = content.code
    if content.parser_version != "repository-content-v3" or not code or code.language != "python":
        raise ValueError("docstrings require source-mapped Python content")
    if code.syntax_error or code.symbols_truncated:
        raise ValueError("docstrings require a complete Python parse")

    captures = []
    total = 0
    entries = [("<module>", 1, code.docstring_span)]
    entries.extend((s.qualname, s.line, s.docstring_span) for s in code.symbols)
    for name, line, span in entries:
        if span is None:
            continue
        if not 0 <= span.start < span.end <= len(data):
            raise ContentMismatchError("invalid docstring byte range")
        literal = data[span.start : span.end].decode("utf-8")
        token = next(tokenize.generate_tokens(io.StringIO(literal).readline))
        if token.type != tokenize.STRING or token.string != literal:
            raise ValueError("docstring must be a single contiguous literal")
        prefix = int(literal[0] not in "\"'")  # r/R or u/U
        width = 3 if literal[prefix:].startswith(('"""', "'''")) else 1
        start, end = span.start + prefix + width, span.end - width
        total += end - start
        if len(captures) >= limits.max_revisions or total > limits.max_content_bytes:
            raise DocumentLimitError("docstrings exceed capture limits")
        key = f"docstring:{snapshot.path}:{name}:{line}"
        document = TextDocument(
            key=SourceKey(source_instance=instance, native_key=key),
            title=f"{snapshot.path}: {name}",
            kind="python-docstring",
            origin=OriginReference(
                source_entity_id=snapshot.snapshot_id,
                source_version=snapshot.commit_sha,
                field=f"docstring:bytes:{start}:{end}",
            ),
        )
        captures.append(
            capture_bytes(
                data[start:end],
                document=document,
                timing=timing,
                limits=limits,
                native_revision=content.oid,
            )
        )
    return tuple(captures)


def commit_message_document(*, source_instance: str, sha: str) -> TextDocument:
    """Project a captured commit's message as a document view."""
    instance = _source_instance(source_instance)
    if not isinstance(sha, str) or not sha.strip():
        raise ValueError("commit sha must be a nonblank string")
    return TextDocument(
        key=SourceKey(source_instance=instance, native_key=f"commit:{sha}:message"),
        title=f"Commit {sha[:8]} message",
        kind="commit-message",
        origin=OriginReference(source_entity_id=sha, field="message", source_version=sha),
    )


def work_item_body_document(
    *, source_instance: str, number: int, kind: str, body: str | None, source_hash: str
) -> TextDocument | None:
    """Project a captured work-item body as a document view; None when absent."""
    instance = _source_instance(source_instance)
    if type(number) is not int or number < 0:
        raise ValueError("work-item number must be a nonnegative integer")
    if kind not in ("issue", "pull_request"):
        raise ValueError("work-item kind must be 'issue' or 'pull_request'")
    if body is None:
        return None
    if not isinstance(source_hash, str) or not source_hash.strip():
        raise ValueError("source_hash must be a nonblank string")
    return TextDocument(
        key=SourceKey(source_instance=instance, native_key=f"work-item:{number}:body"),
        title=f"{kind} {number} body",
        kind="work-item-body",
        origin=OriginReference(
            source_entity_id=f"work-item:{number}",
            field="body",
            source_version=source_hash,
        ),
    )


def repository_path_document(*, source_instance: str, commit_sha: str, path: str) -> TextDocument:
    """Project a repository path at a captured commit as a document view.

    Identity and origin only; content bytes still require explicit file capture.
    """
    instance = _source_instance(source_instance)
    if not isinstance(commit_sha, str) or not commit_sha.strip():
        raise ValueError("commit sha must be a nonblank string")
    if not isinstance(path, str) or not path.strip() or path.startswith("/"):
        raise ValueError("repository path must be a nonblank relative path")
    return TextDocument(
        key=SourceKey(source_instance=instance, native_key=f"commit:{commit_sha}:path:{path}"),
        title=path,
        kind="repository-path",
        origin=OriginReference(
            source_entity_id=commit_sha, field=f"path:{path}", source_version=commit_sha
        ),
    )
