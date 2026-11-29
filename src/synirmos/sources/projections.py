"""Pure document-view projections for captured repository objects; no fetching.

Each function maps an already-captured source object (commit, work item,
repository path) to a stable `TextDocument` identity with an `OriginReference`
binding. Projection performs no I/O, network, or clock reads: content bytes and
observation timing are supplied separately by the caller through the explicit
capture path. Docstring projection remains deferred to techdebt #36.
"""

from __future__ import annotations

from ..core.contracts import SourceKey
from ..core.documents import OriginReference, TextDocument


def _source_instance(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("source_instance must be a nonblank string")
    return value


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
