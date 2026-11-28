"""Versioned document job envelopes; never reinterpret across versions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DOCUMENT_JOB_VERSION = 1


class DocumentJobError(ValueError):
    pass


def job_path(directory: str | Path, job_id: str) -> Path:
    return Path(directory) / "jobs" / f"{job_id}.json"


def write_document_job(directory: str | Path, payload: dict[str, Any]) -> str:
    """Store a v1 document job; resubmission is idempotent, unknown versions fail."""
    version = payload.get("envelope_version")
    if version != DOCUMENT_JOB_VERSION:
        raise DocumentJobError(f"unsupported document job envelope v{version!r}")
    for field in ("job_id", "subject_id", "parser_fingerprint", "config_fingerprint"):
        if not payload.get(field):
            raise DocumentJobError(f"document job is missing {field}")
    root = Path(directory)
    (root / "jobs").mkdir(parents=True, exist_ok=True)
    path = job_path(directory, payload["job_id"])
    if path.is_file():
        existing = json.loads(path.read_text(encoding="utf-8"))
        if existing != payload:
            raise DocumentJobError("job ID reuse with different payload")
        return payload["job_id"]
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(payload, sort_keys=True, separators=(",", ":")), encoding="utf-8"
    )
    temporary.replace(path)
    return payload["job_id"]


def read_document_job(directory: str | Path, job_id: str) -> dict[str, Any]:
    path = job_path(directory, job_id)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("envelope_version") != DOCUMENT_JOB_VERSION:
        raise DocumentJobError("refusing to reinterpret a non-v1 document job")
    return payload
