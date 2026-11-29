"""Strict document jobs, atomically published within a trusted local directory.

Version 2 deliberately does not discover or reinterpret the unsafe v1 filenames.
The directory's ancestors must be trusted; its root, jobs directory and files
are opened without following symlinks. IDs are opaque, never filesystem paths.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from ..core.contracts import SHA256, canonical_json

DOCUMENT_JOB_VERSION = 2
_MAX_JOB_BYTES = 64 * 1024
_Identifier = Annotated[str, StringConstraints(min_length=1, max_length=1024, pattern=r"\S")]


class DocumentJobError(ValueError):
    """Invalid, conflicting or unsafe document job."""


class DocumentJob(BaseModel):
    """Frozen v2 envelope; fingerprints use the neutral SHA-256 contract."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    envelope_version: Literal[2]
    job_id: _Identifier
    subject_id: _Identifier
    parser_fingerprint: SHA256
    config_fingerprint: SHA256


def _validate(payload: Any) -> DocumentJob:
    if not isinstance(payload, dict):
        raise DocumentJobError("document job must be an object")
    version = payload.get("envelope_version")
    if type(version) is not int or version != DOCUMENT_JOB_VERSION:
        raise DocumentJobError(
            f"unsupported document job envelope v{version!r}; refusing reinterpretation"
        )
    try:
        return DocumentJob.model_validate(payload)
    except ValidationError as exc:
        raise DocumentJobError(f"invalid document job: {exc}") from exc


def _filename(job_id: str) -> str:
    if not isinstance(job_id, str) or not job_id.strip() or len(job_id) > 1024:
        raise DocumentJobError("invalid document job ID")
    try:
        digest = hashlib.sha256(job_id.encode("utf-8")).hexdigest()
    except UnicodeError as exc:
        raise DocumentJobError("document job ID must be UTF-8") from exc
    return f"{digest}.json"


def job_path(directory: str | Path, job_id: str) -> Path:
    """Return the encoded v2 location (I/O uses directory descriptors instead)."""
    return Path(directory) / "jobs" / _filename(job_id)


@contextmanager
def _jobs_directory(directory: str | Path, *, create: bool) -> Iterator[int]:
    root = Path(directory)
    if create:
        root.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root_fd = os.open(root, flags)
    try:
        if create:
            try:
                os.mkdir("jobs", mode=0o700, dir_fd=root_fd)
                os.fsync(root_fd)
            except FileExistsError:
                pass
        jobs_fd = os.open("jobs", flags, dir_fd=root_fd)
        try:
            yield jobs_fd
        finally:
            os.close(jobs_fd)
    finally:
        os.close(root_fd)


def _read_job(jobs_fd: int, name: str, job_id: str) -> dict[str, Any]:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=jobs_fd)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise DocumentJobError("document job must be a regular file")
        data = handle.read(_MAX_JOB_BYTES + 1)
    if len(data) > _MAX_JOB_BYTES:
        raise DocumentJobError("document job exceeds byte limit")
    try:
        payload = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise DocumentJobError("invalid document job JSON") from exc
    job = _validate(payload)
    if job.job_id != job_id:
        raise DocumentJobError("document job identity does not match requested ID")
    return job.model_dump(mode="json")


def write_document_job(directory: str | Path, payload: dict[str, Any]) -> str:
    """Publish once using an exclusive temp file and atomic no-overwrite link.

    Equal concurrent submissions are idempotent; different payloads conflict.
    File and directory fsyncs precede successful return. I/O errors are surfaced,
    so a caller can retry and verify the published identity after uncertain I/O.
    """
    job = _validate(payload)
    name = _filename(job.job_id)
    data = canonical_json(job.model_dump(mode="json")).encode("utf-8")
    try:
        with _jobs_directory(directory, create=True) as jobs_fd:
            temporary = f".{uuid.uuid4().hex}.tmp"
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=jobs_fd)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                try:
                    os.link(
                        temporary,
                        name,
                        src_dir_fd=jobs_fd,
                        dst_dir_fd=jobs_fd,
                        follow_symlinks=False,
                    )
                except FileExistsError:
                    if _read_job(jobs_fd, name, job.job_id) != job.model_dump(mode="json"):
                        raise DocumentJobError("job ID reuse with different payload") from None
                os.fsync(jobs_fd)
            finally:
                os.unlink(temporary, dir_fd=jobs_fd)
    except OSError as exc:
        raise DocumentJobError(f"document job publication failed: {exc}") from exc
    return job.job_id


def read_document_job(directory: str | Path, job_id: str) -> dict[str, Any]:
    """Read and validate the complete envelope and its requested identity."""
    name = _filename(job_id)
    try:
        with _jobs_directory(directory, create=False) as jobs_fd:
            return _read_job(jobs_fd, name, job_id)
    except OSError as exc:
        raise DocumentJobError(f"document job read failed: {exc}") from exc
