"""Document job envelopes are versioned and never reinterpreted."""

import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from synirmos.runtime.document_jobs import (
    DOCUMENT_JOB_VERSION,
    DocumentJobError,
    job_path,
    read_document_job,
    write_document_job,
)


def payload(**updates):
    base = {
        "envelope_version": DOCUMENT_JOB_VERSION,
        "job_id": "job:one",
        "subject_id": "subject:one",
        "parser_fingerprint": "sha256:" + "a" * 64,
        "config_fingerprint": "sha256:" + "c" * 64,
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
    job_path(tmp_path, "job:one").write_text('{"envelope_version": 999, "job_id": "job:one"}')
    with pytest.raises(DocumentJobError, match="reinterpret"):
        read_document_job(tmp_path, "job:one")
    with pytest.raises(DocumentJobError, match="unsupported"):
        write_document_job(tmp_path, payload(job_id="job:two", envelope_version=None))


@pytest.mark.parametrize(
    "job_id", ["../escaped", "/absolute", "a/b", "..", "ümlaut/文件", "a\x00b"]
)
def test_job_ids_are_opaque_not_paths(tmp_path, job_id):
    write_document_job(tmp_path, payload(job_id=job_id))
    assert read_document_job(tmp_path, job_id) == payload(job_id=job_id)
    assert job_path(tmp_path, job_id).parent == tmp_path / "jobs"
    assert len(list((tmp_path / "jobs").iterdir())) == 1
    assert not (tmp_path / "escaped.json").exists()


@pytest.mark.parametrize(
    "updates",
    [
        {"envelope_version": True},
        {"envelope_version": 2.0},
        {"envelope_version": "2"},
        {"envelope_version": 1},
        {"job_id": 42},
        {"job_id": " "},
        {"job_id": "a" * 1025},
        {"job_id": "\ud800"},
        {"subject_id": None},
        {"subject_id": " "},
        {"parser_fingerprint": "a" * 64},
        {"config_fingerprint": "sha256:" + "A" * 64},
        {"extra": "not allowed"},
    ],
)
def test_malformed_jobs_fail_before_io(tmp_path, updates):
    with pytest.raises(DocumentJobError):
        write_document_job(tmp_path, payload(**updates))
    assert not (tmp_path / "jobs").exists()


@pytest.mark.parametrize("value", [[], None, "job", 2])
def test_jobs_must_be_objects(tmp_path, value):
    with pytest.raises(DocumentJobError, match="object"):
        write_document_job(tmp_path, value)


@pytest.mark.parametrize("job_id", [None, 42, "", " ", "a" * 1025, "\ud800"])
def test_read_rejects_invalid_ids(tmp_path, job_id):
    with pytest.raises(DocumentJobError):
        read_document_job(tmp_path, job_id)


@pytest.mark.parametrize(
    "stored,match",
    [
        ("not JSON", "JSON"),
        ('{"envelope_version": 2}', "invalid"),
        (json.dumps(payload(job_id="other")), "identity"),
        ("[]", "object"),
        ("x" * (64 * 1024 + 1), "byte limit"),
    ],
)
def test_read_validates_entire_envelope(tmp_path, stored, match):
    write_document_job(tmp_path, payload())
    job_path(tmp_path, "job:one").write_text(stored)
    with pytest.raises(DocumentJobError, match=match):
        read_document_job(tmp_path, "job:one")


@pytest.mark.parametrize("component", ["root", "jobs", "file"])
def test_symlinks_are_never_followed(tmp_path, component):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    if component == "root":
        root.rmdir()
        root.symlink_to(outside, target_is_directory=True)
    elif component == "jobs":
        (root / "jobs").symlink_to(outside, target_is_directory=True)
    else:
        (root / "jobs").mkdir()
        target = outside / "victim.json"
        target.write_text(json.dumps(payload()))
        job_path(root, "job:one").symlink_to(target)
    with pytest.raises(DocumentJobError):
        write_document_job(root, payload())
    with pytest.raises(DocumentJobError):
        read_document_job(root, "job:one")
    assert not list(outside.glob("*.tmp"))
    if component == "file":
        assert json.loads(target.read_text()) == payload()
    else:
        assert list(outside.iterdir()) == []


def test_nonregular_and_missing_job_files_fail(tmp_path):
    (tmp_path / "jobs").mkdir()
    os.mkfifo(job_path(tmp_path, "job:one"))
    with pytest.raises(DocumentJobError, match="regular"):
        read_document_job(tmp_path, "job:one")
    with pytest.raises(DocumentJobError, match="read failed"):
        read_document_job(tmp_path, "missing")


def test_concurrent_equal_and_conflicting_submissions(tmp_path):
    def submit(subject):
        try:
            return write_document_job(tmp_path, payload(subject_id=subject))
        except DocumentJobError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=8) as executor:
        assert list(executor.map(submit, ["same"] * 16)) == ["job:one"] * 16
        assert all("different payload" in r for r in executor.map(submit, ["other"] * 8))
    assert read_document_job(tmp_path, "job:one")["subject_id"] == "same"
    assert len(list((tmp_path / "jobs").iterdir())) == 1


def test_concurrent_first_submit_has_one_payload_winner(tmp_path):
    def submit(number):
        try:
            write_document_job(tmp_path, payload(subject_id=f"s:{number}"))
            return number
        except DocumentJobError as exc:
            assert "different payload" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=8) as executor:
        winners = [n for n in executor.map(submit, range(16)) if n is not None]
    assert len(winners) == 1
    assert read_document_job(tmp_path, "job:one")["subject_id"] == f"s:{winners[0]}"


def test_failed_job_fsync_can_retry_without_temp_leaks(tmp_path, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk failure")))
        with pytest.raises(DocumentJobError, match="disk failure"):
            write_document_job(tmp_path, payload())
    assert write_document_job(tmp_path, payload()) == "job:one"
    assert read_document_job(tmp_path, "job:one") == payload()
    assert len(list((tmp_path / "jobs").iterdir())) == 1
