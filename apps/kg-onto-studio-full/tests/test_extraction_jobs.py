"""Studio queue acceptance: independent work, progress, dependency and recovery."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event, Lock
from time import monotonic, sleep

from fastapi.testclient import TestClient
from kg_onto_studio_full import queued_passages, workspace
from kg_onto_studio_full.job_runtime import TaskProgress
from kg_onto_studio_full.main import create_app
from kg_onto_studio_full.workspace import Workbench

JOBS = "/api/jobs"
SUBMIT = JOBS + "/extract"


def client(root):
    return TestClient(create_app(root, env={}), base_url="http://localhost")


def get(c, path):
    result = c.get(path)
    assert result.status_code == 200, result.text
    return result.json()


def post(c, path, body=None, expected=(200, 201)):
    result = c.post(path, json=body or {})
    assert result.status_code in expected, result.text
    return result.json()


def wait(c, path, check):
    end = monotonic() + 20
    while monotonic() < end:
        value = get(c, path)
        if check(value):
            return value
        sleep(0.05)
    raise AssertionError(value)


def prepared(c):
    template = get(c, "/api/state")["turtle_template"]
    post(c, "/api/ontology/turtle", {**template, "version": "jobs-v1"})
    return post(c, "/api/samples/field-report")["id"]


def start(c, source, chunks=None, **kwargs):
    return post(c, SUBMIT, {"source_id": source, "engine": "lexical", "chunks": chunks, **kwargs})


def test_state_waits_for_short_workspace_write_but_jobs_do_not(tmp_path, monkeypatch):
    contended = Event()
    original = workspace.flock

    def observe_lock(*args):
        try:
            original(*args)
        except BlockingIOError:
            contended.set()
            raise

    with client(tmp_path) as c, ThreadPoolExecutor(max_workers=1) as calls:
        monkeypatch.setattr(workspace, "flock", observe_lock)
        with workspace.Workspace(tmp_path).transaction():
            state = calls.submit(get, c, "/api/state")
            assert contended.wait(5)
            assert not state.done()
            assert get(c, JOBS)["jobs"] == []
        assert state.result(timeout=5)["jobs"]["jobs"] == []


def test_hold_parallel_jobs_and_dependency_without_locking_studio(tmp_path, monkeypatch):
    entered, release = Event(), Event()
    guard = Lock()
    running = []
    original = queued_passages.compute

    def slow(ctx, *args, **kwargs):
        ctx.report(TaskProgress(stage="jere-model-wait", attempt_index=1, attempt_limit=2))
        with guard:
            running.append(ctx.claim.job_id)
            if len(running) == 2:
                entered.set()
        assert release.wait(15)
        return original(ctx, *args, **kwargs)

    monkeypatch.setattr(queued_passages, "compute", slow)
    with client(tmp_path) as c:
        source = prepared(c)
        try:
            a = start(c, source, [0, 1])
            b = start(c, source, [2])
            assert entered.wait(10)
            dependent = start(c, source, [3], depends_on=[{"job_id": a["id"], "chunk": 1}])
            assert dependent["status"] == "blocked"
            assert set(running) == {a["id"], b["id"]}
            overview = get(c, JOBS)
            assert overview["workers"] == overview["active"] == 2
            assert get(c, "/api/state")["sources"]  # No lock held across slow inference.
            progress = get(c, f"{JOBS}/{a['id']}/events")["events"]
            assert any(
                (event["progress"] or {}).get("stage") == "jere-model-wait" for event in progress
            )
            assert post(c, f"{JOBS}/{a['id']}/stop")["status"] == "stopping"
            assert post(c, f"{JOBS}/{b['id']}/abort")["status"] == "aborting"
            post(c, "/api/workspace/reset", {"confirm": True}, expected=(400,))
        finally:
            release.set()
        paused = wait(c, f"{JOBS}/{a['id']}", lambda j: j["status"] == "stopped")
        assert paused["processed"] == paused["staged"] == 1
        aborted = wait(c, f"{JOBS}/{b['id']}", lambda j: j["status"] == "aborted")
        assert aborted["staged"] == 0
        assert get(c, f"{JOBS}/{dependent['id']}")["status"] == "blocked"
        post(c, f"{JOBS}/{a['id']}/resume")
        assert (
            wait(c, f"{JOBS}/{dependent['id']}", lambda j: j["status"] == "completed")["staged"]
            == 1
        )


def test_budget_and_resume_persist_across_app_lifetimes(tmp_path):
    with client(tmp_path) as c:
        source = prepared(c)
        job = start(c, source, budget=1)
        path = f"{JOBS}/{job['id']}"
        first = wait(c, path, lambda j: j["status"] == "stopped")
        assert first["processed"] == 1 and "budget" in first["note"]
        assert first["pending"] == [1, 2, 3]
    with client(tmp_path) as reopened:
        before = get(reopened, path)
        assert before["results"] == first["results"]
        start_cursor = before["event_cursor"]
        post(reopened, path + "/resume", {"budget": 3})
        done = wait(reopened, path, lambda j: j["status"] == "completed")
        assert done["processed"] == done["staged"] == 4
        tail = get(reopened, path + f"/events?after={start_cursor}")["events"]
        assert [e["task_id"] for e in tail if e["kind"] == "started"] == [
            "passage:1",
            "passage:2",
            "passage:3",
        ]


def test_legacy_history_is_read_only_and_not_rewritten(tmp_path):
    with client(tmp_path) as c:
        source = prepared(c)
        record = {
            "id": "legacy",
            "source_id": source,
            "source_title": "Old chapter",
            "status": "running",
            "created_at": "2026-01-01",
            "chunks": [0],
            "results": [],
        }
        payload = json.dumps(record)
        with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db, db:
            db.execute(
                "INSERT INTO catalog(kind, id, data) VALUES ('job', 'legacy', ?)", (payload,)
            )
        view = get(c, JOBS + "/legacy")
        assert view["legacy"] and view["status"] == "stopped"
        post(c, JOBS + "/legacy/resume", expected=(400,))
        with closing(sqlite3.connect(tmp_path / "catalog.sqlite3")) as db:
            assert (
                db.execute("SELECT data FROM catalog WHERE kind='job' AND id='legacy'").fetchone()[
                    0
                ]
                == payload
            )


def test_resume_after_ledger_before_catalog_reuses_candidates_and_publishes(tmp_path, monkeypatch):
    original_put, original_compute = Workbench.put, queued_passages.compute
    calls = []

    def put(w, kind, handle, data):
        if kind == "proposal" and len(calls) == 1:
            calls.append("catalog gap")
            raise ValueError("simulate loss after ledger write")
        return original_put(w, kind, handle, data)

    def compute(*args, **kwargs):
        calls.append("inference")
        return original_compute(*args, **kwargs)

    monkeypatch.setattr(Workbench, "put", put)
    monkeypatch.setattr(queued_passages, "compute", compute)
    with client(tmp_path) as c:
        job = start(c, prepared(c), [0], auto_approve=True)
        path = f"{JOBS}/{job['id']}"
        assert wait(c, path, lambda j: j["status"] == "stopped")["failed"] == 1
        (staged,) = get(c, "/api/state")["proposals"]
        post(c, path + "/resume")
        done = wait(c, path, lambda j: j["status"] == "completed")
        assert done["published"] == 1 and done["results"][0]["id"] == staged["id"]
        assert len(get(c, "/api/state")["proposals"]) == 1
        assert calls == ["inference", "catalog gap"]


def test_live_resume_requires_fresh_consent_and_refuses_changed_target(tmp_path):
    with client(tmp_path) as c:
        source = prepared(c)
        post(c, "/api/models", {"ollama_port": 39124, "ollama_model": "studio-none"})
        refused = post(c, SUBMIT, {"source_id": source, "engine": "ollama"}, expected=(400,))
        assert "passages" in refused["detail"]
        job = post(
            c, SUBMIT, {"source_id": source, "engine": "ollama", "chunks": [0], "consent": True}
        )
        path = f"{JOBS}/{job['id']}"
        assert wait(c, path, lambda j: j["status"] == "stopped")["failed"] == 1
        assert "Confirm sharing" in post(c, path + "/resume", expected=(400,))["detail"]
        post(c, "/api/models", {"ollama_port": 39124, "ollama_model": "studio-changed"})
        assert "changed" in post(c, path + "/resume", {"consent": True}, expected=(400,))["detail"]
