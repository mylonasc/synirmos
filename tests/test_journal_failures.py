"""I/O fault injection and single-writer journal continuity regressions."""

import os
from pathlib import Path

import pytest

from synirmos.runtime.orchestration import (
    EventJournal,
    JournalCorrupted,
    JournalMismatch,
)
from tests.test_orchestration import event, gap, manifest


def reopen(journal):
    return EventJournal.open_existing(
        journal.path, repository_id="repo:abc123", config_fingerprint="f" * 64
    )


@pytest.mark.parametrize("partial", [False, True])
def test_failed_write_rolls_back_and_retry_persists_once(tmp_path, monkeypatch, partial):
    journal = EventJournal.create(tmp_path / "events.jsonl", manifest())
    before = journal.path.read_bytes()
    original = EventJournal._append_record

    def broken(handle, record):
        if partial:
            handle.write(b'{"record":')
        raise OSError("disk failure")

    with monkeypatch.context() as patch:
        patch.setattr(EventJournal, "_append_record", staticmethod(broken))
        with pytest.raises(OSError, match="disk failure"):
            journal.append([event("a")])
    assert journal.path.read_bytes() == before
    assert EventJournal._append_record == original
    assert journal.append([event("a")]) == {"events": 1, "gaps": 0}
    assert reopen(journal).append([event("a")]) == {"events": 0, "gaps": 0}
    assert journal.read().events == (event("a"),)


@pytest.mark.parametrize("which", ["events", "gaps"])
@pytest.mark.parametrize("error", [ValueError, KeyboardInterrupt])
def test_iterable_failure_rolls_back_whole_call(tmp_path, which, error):
    journal = EventJournal.create(tmp_path / "events.jsonl", manifest())
    journal.append([event("existing")])
    before = journal.path.read_bytes()

    def broken():
        yield event("new") if which == "events" else gap()
        raise error("producer failed")

    with pytest.raises(error):
        journal.append(
            broken() if which == "events" else [event("new")], broken() if which == "gaps" else ()
        )
    assert journal.path.read_bytes() == before
    assert journal.append([event("new")], [gap()]) == {"events": 1, "gaps": 1}
    assert [e.source_id for e in reopen(journal).read().events] == ["existing", "new"]


@pytest.mark.parametrize("operation", ["write", "flush", "fsync"])
def test_persistence_failure_is_retryable_after_durable_rollback(tmp_path, monkeypatch, operation):
    journal = EventJournal.create(tmp_path / "events.jsonl", manifest())
    original_open = Path.open
    original_fsync = os.fsync
    failed = False

    def once():
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("once")

    class FileProxy:
        def __init__(self, handle):
            self.handle = handle

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

        def write(self, data):
            if operation == "write":
                self.handle.write(data[:3])
                once()
            return self.handle.write(data)

        def flush(self):
            if operation == "flush":
                once()
            self.handle.flush()

    def opened(path, *args, **kwargs):
        handle = original_open(path, *args, **kwargs)
        return FileProxy(handle) if path == journal.path and args[0] == "r+b" else handle

    def fsync(fd):
        once()
        original_fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", opened)
        if operation == "fsync":
            patch.setattr(os, "fsync", fsync)
        with pytest.raises(OSError, match="once"):
            journal.append([event("a")], [gap()])
    assert journal.read().events == ()
    assert journal.read().gaps == ()
    assert journal.append([event("a")], [gap()]) == {"events": 1, "gaps": 1}
    assert reopen(journal).read().events == (event("a"),)


def test_failed_rollback_poisoning_requires_explicit_inspection(tmp_path, monkeypatch):
    journal = EventJournal.create(tmp_path / "events.jsonl", manifest())
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk failed")))
        with pytest.raises(JournalMismatch, match="rollback failed"):
            journal.append([event("a")])
    with pytest.raises(JournalMismatch, match="inspection/reopen"):
        journal.append([event("a")])
    assert reopen(journal).append([event("a")]) == {"events": 1, "gaps": 0}


@pytest.mark.parametrize("change", ["rewrite", "replace", "truncate", "symlink"])
def test_external_changes_fail_before_consuming_input(tmp_path, change):
    journal = EventJournal.create(tmp_path / "events.jsonl", manifest())
    journal.append([event("a")])
    content = journal.path.read_bytes()
    if change == "rewrite":
        info = journal.path.stat()
        journal.path.write_bytes(content.replace(b'"source_id":"a"', b'"source_id":"z"'))
        os.utime(journal.path, ns=(info.st_atime_ns, info.st_mtime_ns))
        assert journal.path.stat().st_size == len(content)
    elif change in {"replace", "symlink"}:
        other = tmp_path / "other.jsonl"
        other.write_bytes(content)
        if change == "replace":
            other.replace(journal.path)
        else:
            journal.path.unlink()
            journal.path.symlink_to(other)
    else:
        journal.path.write_bytes(content[:20])

    def never_consume():
        pytest.fail("consumed input after external modification")
        yield

    with pytest.raises(JournalMismatch):
        journal.append(never_consume())


def test_short_writes_are_completed(tmp_path, monkeypatch):
    journal = EventJournal.create(tmp_path / "events.jsonl", manifest())
    original = EventJournal._append_record

    class ShortWriter:
        def __init__(self, handle):
            self.handle = handle

        def write(self, data):
            return self.handle.write(data[:5])

    def short(handle, record):
        original(ShortWriter(handle), record)

    monkeypatch.setattr(EventJournal, "_append_record", staticmethod(short))
    assert journal.append([event("a"), event("a")]) == {"events": 1, "gaps": 0}
    assert journal.read().events == (event("a"),)


def test_zero_progress_write_fails(tmp_path):
    class ZeroWriter:
        def write(self, data):
            return 0

    with pytest.raises(OSError, match="no progress"):
        EventJournal._append_record(ZeroWriter(), {"record": "event"})


def test_crash_partial_tail_is_not_silently_recovered(tmp_path):
    journal = EventJournal.create(tmp_path / "events.jsonl", manifest())
    with journal.path.open("ab") as handle:
        handle.write(b'{"record":"event"}')
    with pytest.raises(JournalCorrupted, match="incomplete final record"):
        reopen(journal)
