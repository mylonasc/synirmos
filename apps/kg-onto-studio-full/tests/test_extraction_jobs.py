"""Resumable extraction jobs: budgeted segments, stop/resume, gaps and recovery."""

import json
import sqlite3
import time
from threading import Event

from fastapi.testclient import TestClient
from kg_onto_studio_full import jobs as jobs_module
from kg_onto_studio_full.main import create_app
from kg_onto_studio_full.workspace import Workbench

PARAGRAPH = (
    "Ada Vale checked the northern beacon and recorded the calibration drift of the sensor. "
    "Mira Chen repaired the coastal beacon before the storm arrived at the station. "
)


def client(root):
    return TestClient(create_app(root, env={}), base_url="http://localhost")


def get(c, path, expected=200):
    response = c.get(path)
    assert response.status_code == expected, response.text
    return response.json()


def post(c, path, body=None, expected=None):
    response = c.post(path, json={} if body is None else body)
    assert response.status_code in ((expected,) if expected else (200, 201)), response.text
    return response.json()


def wait_job(c, job_id, *, timeout=90.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = get(c, f"/api/extract/jobs/{job_id}")
        if job["status"] in ("stopped", "completed", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} never settled: {job['status']}")


def prepared(tmp_path, *, sections=8):
    """Workspace with a published release and one synthetic multi-section source."""

    c = client(tmp_path)
    template = get(c, "/api/state")["turtle_template"]
    post(c, "/api/ontology/turtle", {**template, "version": "jobs-v1"})
    text = "\n\n".join(f"## Section {index}\n\n{PARAGRAPH}{PARAGRAPH}" for index in range(sections))
    source = post(
        c,
        "/api/sources",
        {"title": "Long field log.md", "text": text, "media_type": "text/markdown"},
    )
    return c, source


def staged_handles(c):
    return [row["id"] for row in get(c, "/api/state")["proposals"]]


def test_budgeted_segments_resume_exactly_and_stage_each_chunk_once(tmp_path):
    c, source = prepared(tmp_path, sections=40)
    assert 30 <= len(source["chunks"]) <= 65

    started = post(
        c, "/api/extract/jobs", {"source_id": source["id"], "engine": "lexical", "budget": 5}
    )
    assert started["total"] == len(source["chunks"]) and started["chunks"] == list(
        range(started["total"])
    )
    first = wait_job(c, started["id"])
    assert first["status"] == "stopped"
    assert [row["chunk"] for row in first["results"]] == [0, 1, 2, 3, 4]
    assert first["pending"] == list(range(5, first["total"]))
    assert "budget" in (first["note"] or "")
    assert len(staged_handles(c)) == first["staged"]

    resumed = post(c, f"/api/extract/jobs/{started['id']}/resume", {"budget": 20})
    assert resumed["budget"] == 20
    second = wait_job(c, started["id"])
    assert second["status"] == "stopped"
    assert sorted(row["chunk"] for row in second["results"]) == list(range(25))
    assert second["processed"] == 25
    assert len(staged_handles(c)) == second["staged"]

    post(c, f"/api/extract/jobs/{started['id']}/resume", {})
    final = wait_job(c, started["id"])
    assert final["status"] == "completed"
    assert final["pending"] == []
    chunks = [row["chunk"] for row in final["results"]]
    assert sorted(chunks) == list(range(final["total"])) and len(chunks) == final["total"]
    assert len(staged_handles(c)) == final["staged"]
    assert final["staged"] + final["empty"] == final["total"]
    assert get(c, "/api/extract/jobs")["live"] is False


def test_stop_between_chunks_then_resume_retries_the_failed_gap(tmp_path, monkeypatch):
    c, source = prepared(tmp_path, sections=8)
    original = jobs_module.Jobs._one_chunk
    fail_once = {2}

    def patched(self, record, chunk, recovered):
        if chunk in fail_once:
            fail_once.remove(chunk)
            return {
                "chunk": chunk,
                "id": None,
                "engine": record["engine"],
                "failed": True,
                "report": {"reason": "simulated job outage"},
            }
        result = original(self, record, chunk, recovered)
        if chunk == 3:
            self._stop[record["id"]].set()  # requested after the in-flight passage
        return result

    monkeypatch.setattr(jobs_module.Jobs, "_one_chunk", patched)
    started = post(
        c, "/api/extract/jobs", {"source_id": source["id"], "engine": "lexical", "budget": 40}
    )
    paused = wait_job(c, started["id"])
    assert paused["status"] == "stopped"
    assert [row["chunk"] for row in paused["results"]] == [0, 1, 2, 3]
    assert "Stopped by request" in paused["note"]
    gaps = [row for row in paused["results"] if row.get("failed")]
    assert len(gaps) == 1 and gaps[0]["chunk"] == 2
    assert "simulated job outage" in gaps[0]["report"]["reason"]
    assert paused["failed"] == 1 and paused["staged"] + paused["empty"] == 3

    post(c, f"/api/extract/jobs/{started['id']}/resume", {})
    final = wait_job(c, started["id"])
    assert final["status"] == "completed"
    attempts = [row for row in final["results"] if row["chunk"] == 2]
    assert len(attempts) == 2  # the gap was retried first on resume
    assert attempts[0].get("failed") and not attempts[1].get("failed")
    assert final["failed"] == 0 and final["pending"] == []
    handles = [row["id"] for row in final["results"] if row.get("id")]
    assert len(handles) == len(set(handles)) == final["staged"]
    assert final["staged"] == len(staged_handles(c))


def test_resume_reuses_staging_journal_entries_instead_of_re_extracting(tmp_path):
    c, source = prepared(tmp_path, sections=4)
    manual = post(c, "/api/proposals", {"source_id": source["id"], "chunk": 1, "engine": "lexical"})
    assert manual["id"]
    before = staged_handles(c)

    started = post(
        c, "/api/extract/jobs", {"source_id": source["id"], "engine": "lexical", "chunks": [1, 2]}
    )
    done = wait_job(c, started["id"])
    assert done["status"] == "completed"
    recovered = [row for row in done["results"] if row.get("recovered")]
    assert len(recovered) == 1 and recovered[0]["chunk"] == 1 and recovered[0]["id"] == manual["id"]
    after = staged_handles(c)
    assert manual["id"] in after
    assert len(after) == len(before) + 1  # only chunk 2 added a proposal; chunk 1 was reused
    handles = [row["id"] for row in done["results"] if row.get("id")]
    assert handles.count(manual["id"]) == 1 and len(handles) == len(set(handles))


def test_orphan_running_record_is_reconciled_and_resumed(tmp_path):
    c, source = prepared(tmp_path, sections=4)
    started = post(c, "/api/extract/jobs", {"source_id": source["id"], "engine": "lexical"})
    done = wait_job(c, started["id"])
    assert done["status"] == "completed"

    # Simulate a process restart that left the record mid-run.
    database = sqlite3.connect(tmp_path / "catalog.sqlite3")
    row = database.execute(
        "SELECT data FROM catalog WHERE kind = 'job' AND id = ?", (started["id"],)
    ).fetchone()
    record = json.loads(row[0])
    record["status"] = "running"
    database.execute(
        "INSERT OR REPLACE INTO catalog (kind, id, data) VALUES ('job', ?, ?)",
        (started["id"], json.dumps(record)),
    )
    database.commit()
    database.close()

    reconciled = get(c, f"/api/extract/jobs/{started['id']}")
    assert reconciled["status"] == "stopped"
    assert "restart" in reconciled["note"]
    assert c.post(f"/api/extract/jobs/{started['id']}/stop", json={}).status_code == 400

    post(c, f"/api/extract/jobs/{started['id']}/resume", {})
    done = wait_job(c, started["id"])
    assert done["status"] == "completed"
    assert done["processed"] == done["total"]
    assert len(staged_handles(c)) == done["staged"]  # replay from persisted state added nothing


def test_live_engines_need_fresh_consent_on_every_run(tmp_path):
    c, source = prepared(tmp_path, sections=4)
    # Nothing listens on this closed port: extractions fail per chunk but the job stays resumable.
    post(
        c,
        "/api/models",
        {
            "ollama_port": 39124,
            "ollama_model": "studio-none",
            "ollama": {"temperature": 0.2, "num_predict": 512},
        },
    )
    refused = post(
        c, "/api/extract/jobs", {"source_id": source["id"], "engine": "ollama"}, expected=400
    )
    assert "passages" in refused["detail"]

    started = post(
        c,
        "/api/extract/jobs",
        {"source_id": source["id"], "engine": "ollama", "consent": True, "budget": 1},
    )
    assert started["consent_target"] == "the local Ollama server" and started["consent_at"]
    paused = wait_job(c, started["id"])
    assert paused["status"] == "stopped"
    assert paused["results"][0]["failed"]

    again = post(c, f"/api/extract/jobs/{started['id']}/resume", {}, expected=400)
    assert "Confirm sharing" in again["detail"]
    resumed = post(c, f"/api/extract/jobs/{started['id']}/resume", {"consent": True, "budget": 2})
    assert resumed["budget"] == 2
    done = wait_job(c, started["id"])
    assert done["status"] == "stopped" and done["processed"] == 2
    assert done["failed"] == 2  # the retryable gap was retried before moving on


def test_only_one_extraction_job_may_run_at_a_time(tmp_path):
    c, source = prepared(tmp_path, sections=40)
    started = post(
        c, "/api/extract/jobs", {"source_id": source["id"], "engine": "lexical", "budget": 40}
    )
    busy = post(
        c, "/api/extract/jobs", {"source_id": source["id"], "engine": "lexical"}, expected=400
    )
    assert "already running" in busy["detail"]
    stopped = post(c, f"/api/extract/jobs/{started['id']}/stop", {})
    assert stopped["status"] in ("stopping", "stopped")
    paused = wait_job(c, started["id"])
    assert paused["status"] == "stopped"
    again = post(
        c, "/api/extract/jobs", {"source_id": source["id"], "engine": "lexical", "budget": 1}
    )
    wait_job(c, again["id"])


def test_job_records_survive_a_new_app_on_the_same_workspace(tmp_path):
    c, source = prepared(tmp_path, sections=4)
    started = post(
        c, "/api/extract/jobs", {"source_id": source["id"], "engine": "lexical", "budget": 2}
    )
    wait_job(c, started["id"])

    # A fresh application instance on the same root recovers the durable record.
    reopened = client(tmp_path)
    jobs = get(reopened, "/api/extract/jobs")["jobs"]
    assert [row["id"] for row in jobs] == [started["id"]]
    assert jobs[0]["status"] == "stopped"
    post(reopened, f"/api/extract/jobs/{started['id']}/resume", {})
    done = wait_job(reopened, started["id"])
    assert done["status"] == "completed"
    assert sorted(row["chunk"] for row in done["results"])[-1] == done["total"] - 1


def test_real_stop_keeps_the_in_flight_checkpoint(tmp_path, monkeypatch):
    c, source = prepared(tmp_path, sections=36)
    entered, finish = Event(), Event()
    stage = jobs_module.workflow.stage_one_chunk

    def held(*args, **kwargs):
        entered.set()
        assert finish.wait(10)
        return stage(*args, **kwargs)

    monkeypatch.setattr(jobs_module.workflow, "stage_one_chunk", held)
    job = post(c, "/api/extract/jobs", {"source_id": source["id"], "engine": "lexical"})
    path = f"/api/extract/jobs/{job['id']}"
    try:
        assert entered.wait(10)
        assert get(c, path)["current_chunk"] == 0
        assert post(c, path + "/stop")["status"] == "stopping"
        assert get(c, path)["status"] == "stopping"
        post(c, "/api/workspace/reset", {"confirm": True}, expected=400)
    finally:
        finish.set()
    stopped = wait_job(c, job["id"])
    assert stopped["status"] == "stopped"
    assert stopped["staged"] == stopped["processed"] == 1
    assert stopped["results"][0]["id"] in staged_handles(c)


def test_resume_recovers_journal_before_catalog_and_finishes_auto_publication(
    tmp_path, monkeypatch
):
    c, source = prepared(tmp_path)
    original = Workbench.put
    interrupted = False

    def put(w, kind, handle, data):
        nonlocal interrupted
        if kind == "proposal" and not interrupted:
            interrupted = True
            raise ValueError("Stopped after durable staging, before catalog checkpoint")
        return original(w, kind, handle, data)

    monkeypatch.setattr(Workbench, "put", put)
    job = post(
        c,
        "/api/extract/jobs",
        {
            "source_id": source["id"],
            "engine": "lexical",
            "chunks": [0],
            "auto_approve": True,
        },
    )
    failed = wait_job(c, job["id"])
    assert failed["failed"] == 1 and failed["published"] == 0
    (staged,) = staged_handles(c)
    post(c, f"/api/extract/jobs/{job['id']}/resume")
    done = wait_job(c, job["id"])
    assert done["status"] == "completed" and done["published"] == 1
    assert done["results"][-1]["id"] == staged
    assert done["results"][-1]["recovered"]
    assert staged_handles(c) == [staged]
