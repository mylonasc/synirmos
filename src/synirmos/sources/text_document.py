"""Explicit, bounded capture and replay of caller-selected text documents.

No crawling, URL loaders, Git identities or implicit clocks. File acquisition is
separate from the frozen source: replay never reopens mutable original files.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..core.contracts import json_fingerprint
from ..core.documents import (
    ContentReference,
    DocumentBatch,
    DocumentLimitError,
    DocumentLimits,
    DocumentRevision,
    TextDocument,
)
from ..core.temporal import RevisionTiming


@dataclass(frozen=True, slots=True)
class CapturedDocument:
    revision: DocumentRevision
    data: bytes

    def __post_init__(self) -> None:
        if not isinstance(self.data, bytes):
            raise TypeError("Captured content must be immutable bytes")
        self.revision.content.verify(self.data)


def capture_bytes(
    data: bytes,
    *,
    document: TextDocument,
    timing: RevisionTiming,
    limits: DocumentLimits | None = None,
    media_type: str = "text/plain",
    native_revision: str | None = None,
    evidence_ids: tuple[str, ...] = (),
) -> CapturedDocument:
    """Capture original bytes unchanged; decoding is a parser decision."""
    limits = limits or DocumentLimits()
    if not isinstance(data, bytes):
        raise TypeError("Capture requires bytes; use capture_text for strings")
    if len(data) > limits.max_content_bytes:
        raise DocumentLimitError("capture exceeds max_content_bytes")
    # This source establishes only observation-time availability. Historical
    # availability belongs to an evidence-verifying source specialization.
    if timing.info_horizon != timing.observed_at:
        raise ValueError("Explicit text capture cannot authenticate historical availability")
    revision = DocumentRevision(
        document=document,
        content=ContentReference.from_bytes(data),
        timing=timing,
        media_type=media_type,
        encoding="utf-8",
        native_revision=native_revision,
        evidence_ids=evidence_ids,
    )
    return CapturedDocument(revision, data)


def capture_text(text: str, **kwargs) -> CapturedDocument:
    """Explicit UTF-8 text capture; never normalize whitespace or line endings."""
    return capture_bytes(text.encode("utf-8"), **kwargs)


def capture_binary(
    data: bytes,
    *,
    document: TextDocument,
    timing: RevisionTiming,
    media_type: str = "application/pdf",
    limits: DocumentLimits | None = None,
    native_revision: str | None = None,
    evidence_ids: tuple[str, ...] = (),
) -> CapturedDocument:
    """Explicit binary artifact capture using :meth:`DocumentLimits.for_binary` by default."""
    return capture_bytes(
        data,
        document=document,
        timing=timing,
        limits=limits if limits is not None else DocumentLimits.for_binary(),
        media_type=media_type,
        native_revision=native_revision,
        evidence_ids=evidence_ids,
    )


def capture_file(
    root: Path,
    relative_path: str,
    *,
    document: TextDocument,
    timing: RevisionTiming,
    limits: DocumentLimits | None = None,
    media_type: str = "text/plain",
    evidence_ids: tuple[str, ...] = (),
) -> CapturedDocument:
    """Read one regular file beneath an explicit root, refusing every symlink.

    Linux descriptor-relative opens prevent path-component replacement from
    redirecting acquisition outside the root. At most the byte ceiling plus one
    byte is read. No directory enumeration, extension inference or execution.
    """
    limits = limits or DocumentLimits()
    path = PurePosixPath(relative_path)
    if (
        path.is_absolute()
        or not path.parts
        or any(p in {".", ".."} for p in relative_path.split("/"))
    ):
        raise ValueError(
            "File capture requires a nonempty root-relative path without dot components"
        )
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in path.parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(
            path.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("File capture accepts regular files only")
            if before.st_size > limits.max_content_bytes:
                raise DocumentLimitError("file exceeds max_content_bytes")
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                data = stream.read(limits.max_content_bytes + 1)
            after = os.fstat(descriptor)
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise ValueError("File changed during capture; retry explicitly")
        finally:
            os.close(descriptor)
    finally:
        os.close(directory)
    return capture_bytes(
        data,
        document=document,
        timing=timing,
        limits=limits,
        media_type=media_type,
        evidence_ids=evidence_ids,
    )


class TextDocumentSource:
    """One bounded, frozen capture manifest and its handle-local content reader.

    Access is limited to bytes supplied to this instance, not a global digest
    cache. Construct a new source for a new observation; retries reuse this one.
    """

    def __init__(
        self,
        source_instance: str,
        captures: Sequence[CapturedDocument],
        *,
        limits: DocumentLimits | None = None,
    ) -> None:
        limits = limits or DocumentLimits()
        if not source_instance.strip():
            raise ValueError("source_instance must not be blank")
        # Validate before retaining/copying the manifest or content index.
        if (
            len(captures) > limits.max_revisions
            or sum(c.revision.content.byte_length for c in captures) > limits.max_content_bytes
        ):
            raise DocumentLimitError("Frozen capture manifest exceeds declared limits")
        self._captures = {}
        self._content = {}
        for captured in captures:
            if captured.revision.document.key.source_instance != source_instance:
                raise ValueError("Capture belongs to another source instance")
            key = captured.revision.document.key.native_key
            if key in self._captures:
                raise ValueError("A frozen source contains one observation per native key")
            captured.revision.content.verify(captured.data)
            self._captures[key] = captured.revision
            self._content[captured.revision.content.digest] = captured.data
        self._source_instance = source_instance
        self._fingerprint = json_fingerprint(sorted(r.revision_id for r in self._captures.values()))

    @property
    def source_instance(self) -> str:
        return self._source_instance

    def capture(
        self,
        *,
        native_keys: tuple[str, ...],
        limits: DocumentLimits,
        continuation: str | None = None,
    ) -> DocumentBatch:
        if len(set(native_keys)) != len(native_keys):
            raise ValueError("Selection contains duplicate native keys")
        revisions = tuple(self._captures[key] for key in native_keys)  # unknown is never empty
        binding = json_fingerprint(
            {
                "source": self.source_instance,
                "capture": self._fingerprint,
                "keys": list(native_keys),
                "limits": limits.model_dump(mode="json"),
            }
        )
        offset = 0
        if continuation is not None:
            prefix, separator, number = continuation.rpartition(":")
            if not separator or prefix != binding or not number.isdecimal():
                raise ValueError("Continuation does not match this frozen source/selection/limits")
            offset = int(number)
            if not 0 < offset < len(revisions):
                raise ValueError("Continuation offset is outside the selection")
        page, size = [], 0
        for revision in revisions[offset:]:
            if revision.content.byte_length > limits.max_content_bytes:
                raise DocumentLimitError("One complete revision exceeds page max_content_bytes")
            if (
                len(page) == limits.max_revisions
                or size + revision.content.byte_length > limits.max_content_bytes
            ):
                break
            page.append(revision)
            size += revision.content.byte_length
        end = offset + len(page)
        return DocumentBatch(
            revisions=tuple(page),
            limits=limits,
            continuation=f"{binding}:{end}" if end < len(revisions) else None,
        )

    def read(self, reference: ContentReference, *, max_bytes: int) -> bytes:
        if max_bytes < 0:
            raise ValueError("max_bytes must be nonnegative")
        if reference.byte_length > max_bytes:
            raise DocumentLimitError("Content read exceeds max_bytes")
        data = self._content[reference.digest]  # denied/missing is not empty bytes
        reference.verify(data)
        return data
