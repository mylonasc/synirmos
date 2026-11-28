"""Document job envelopes are versioned and never reinterpreted."""

import pytest

from synirmos.runtime.document_jobs import (
    DOCUMENT_JOB_VERSION,
    DocumentJobError,
    read_document_job,
    write_document_job,
)


def payload(**updates):
    base = {
        "envelope_version": DOCUMENT_JOB_VERSION,
        "job_id": "job:one",
        "subject_id": "subject:one",
        "parser_fingerprint": "p" * 64,
        "config_fingerprint": "c" * 64,
    }
    return base | updates


def test_document_jobs_are_idempotent_versioned_and_never_reinterpreted(tmp_path):
    assert write_document_job(tmp_path, payload()) == "job:one"
    assert write_document_job(tmp_path, payload()) == "job:one"
    assert read_document_job(tmp_path, "job:one")["subject_id"] == "subject:one"
    with pytest.raises(DocumentJobError, match="different payload"):
        write_document_job(tmp_path, payload(subject_id="subject:other"))
    with pytest.raises(DocumentJobError, match="unsupported"):
        write_document_job(tmp_path, payload(envelope_version=999))
    with pytest.raises(DocumentJobError, match="missing"):
        write_document_job(tmp_path, {k: v for k, v in payload().items() if k != "job_id"})
    (tmp_path / "jobs" / "job:one.json").write_text(
        '{"envelope_version": 999, "job_id": "job:one"}'
    )
    with pytest.raises(DocumentJobError, match="reinterpret"):
        read_document_job(tmp_path, "job:one")
    with pytest.raises(DocumentJobError, match="unsupported"):
        write_document_job(tmp_path, payload(job_id="job:two", envelope_version=None))
