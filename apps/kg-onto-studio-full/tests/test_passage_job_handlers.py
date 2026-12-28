"""Passage workers reuse neutral extraction and linking, and reopen real local receipts."""

import json
import os
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from multiprocessing import get_context
from sqlite3 import connect
from threading import Event
from time import monotonic, sleep

import pytest
from kg_onto_studio_full.job_runtime.extraction_jobs import (
    EXTRACT,
    LINK,
    STAGE,
    PassageArtifacts,
    PassageJobHandlers,
    PreparedExtraction,
    PreparedLinking,
    extraction_input_ref,
    linking_input_ref,
)
from kg_onto_studio_full.job_runtime.job_worker import JobDispatcher
from kg_onto_studio_full.job_runtime.jobs import Dependency, JobSpec, SqliteJobQueue, TaskSpec
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from synirmos.core.context import ExposureSet
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import ContentReference, DocumentRevision, SourceSpan, TextDocument
from synirmos.core.extraction import ExtractionOperation, ExtractionSubject
from synirmos.core.graph import (
    ApprovalStatus,
    EntityRecord,
    Properties,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    Visibility,
)
from synirmos.core.linking import LinkingContext
from synirmos.core.models import LLMSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.agentic import JereExtractor
from synirmos.extraction.fakes import (
    CapitalizedMentionFake,
    FakeChatMessage,
    FakeToolCall,
    scripted_chat_model,
)
from synirmos.extraction.gliner import GlinerExtractor
from synirmos.extraction.profiles import profile_for_extractor
from synirmos.extraction.schema import ExtractionSchema
from synirmos.processing.agentic import AgentCache, JereLimits, ProposerVocabulary
from synirmos.resolution.linking import ExactNameEntityLinker
from synirmos.staging.store import StagingStore

FINGERPRINT = json_fingerprint("local:authorized-config-v1")


class RecordingExtractor(CapitalizedMentionFake):
    def __init__(self, schema, path):
        super().__init__(schema)
        self.path = path

    def propose(self, operation, *, run_id):
        with self.path.open("a", encoding="utf-8") as f:
            f.write("called\n")
        return super().propose(operation, run_id=run_id)


class LocalNerStub:
    def create_schema(self):
        return self

    def entities(self, _):
        return self

    def relations(self, _):
        return self

    def extract(self, text, schema, **kwargs):
        pos = text.index("Ada")
        return {
            "entities": {
                "person": [{"text": "Ada", "start": pos, "end": pos + 3, "confidence": 0.9}]
            }
        }


def _jere(path, model, *, attempts=1, steps=0, timeout=None):
    return JereExtractor(
        model,
        LLMSettings(provider="fixture", model="script", max_attempts=attempts),
        cache=AgentCache(path / "cache.json"),
        limits=JereLimits(max_tool_steps=steps, request_timeout_seconds=timeout),
        vocabulary=ProposerVocabulary(allowed_classes=("onto:person",)),
    )


def _extractor(path, schema, engine):
    if engine == "jere":
        model = scripted_chat_model(
            (
                FakeChatMessage(
                    content=json.dumps(
                        {
                            "entities": [
                                {
                                    "key": "e1",
                                    "name": "Ada",
                                    "class_id": "onto:person",
                                    "evidence_quotes": ["Ada"],
                                }
                            ],
                            "relations": [],
                        }
                    )
                ),
            )
        )
        return _jere(path, model)
    if engine == "gliner":
        return GlinerExtractor(schema, backend=LocalNerStub(), device="cpu")
    return RecordingExtractor(schema, path / "model-calls.txt")


def build(path, *, drift=None, engine=None, extractor=None):
    timing = RevisionTiming(
        valid=ValidInterval(start=datetime(2026, 11, 1, tzinfo=UTC)),
        observed_at=datetime(2026, 11, 1, tzinfo=UTC),
        info_horizon=datetime(2026, 11, 1, tzinfo=UTC),
    )
    raw = "Élan met Ada.".encode()
    revision = DocumentRevision(
        document=TextDocument(key=SourceKey(source_instance="demo", native_key="p1")),
        content=ContentReference.from_bytes(raw),
        timing=timing,
        encoding="utf-8",
        media_type="text/plain",
    )
    visible = Visibility(
        source_instance="demo",
        collection_ids=("passages",),
        approval=ApprovalStatus.APPROVED,
        timing=timing,
    )
    point = ReadPoint(valid_time=timing.observed_at, info_horizon=timing.info_horizon)
    pin = SnapshotPin(
        database_id="demo-db",
        snapshot_id="pinned",
        provenance_fingerprint=FINGERPRINT,
        graph_profile_fingerprint=FINGERPRINT,
        point=point,
        ontology_release="release:v1",
    )
    scope = ScopeGrant(
        principal_id="test",
        authorization_fingerprint=FINGERPRINT,
        snapshot=pin,
        source_instances=("demo",),
        collection_ids=("passages",),
    ).restrict(ScopeRequest(point=point))
    subject = ExtractionSubject(
        revision=revision,
        text=raw.decode(),
        visibility=visible,
        span=SourceSpan(
            revision_id=revision.revision_id, content=revision.content, start=0, end=len(raw)
        ),
    )
    schema = ExtractionSchema(allowed_classes=("onto:person",))
    if extractor is None:
        extractor = _extractor(path, schema, engine)
    operation = ExtractionOperation(
        profile=profile_for_extractor(extractor, schema, ontology_release="release:v1"),
        subject=subject,
        exposure=ExposureSet(scope=scope),
    )
    extraction = PreparedExtraction(operation, schema, raw, extractor, FINGERPRINT)
    link_ref = linking_input_ref(scope, FINGERPRINT)
    entity = EntityRecord(
        entity_id="known:ada",
        version_id="known:ada:v1",
        labels=("onto:person",),
        properties=Properties({"name": "Ada", "class_id": "onto:person"}),
        visibility=visible,
    )
    staging = StagingStore(path / "proposals.jsonl")
    artifacts = PassageArtifacts(path / "artifacts.sqlite3")

    def link(_ref, candidates):
        targets = (entity,)
        if drift == "visibility":
            targets = (
                entity.model_copy(
                    update={
                        "visibility": visible.model_copy(
                            update={"approval": ApprovalStatus.PROPOSED}
                        )
                    }
                ),
            )
        linked = PreparedLinking(
            scope,
            LinkingContext(candidates=candidates, known_entities=targets),
            ExactNameEntityLinker(),
            FINGERPRINT,
        )
        return nullcontext(linked)

    prepared = extraction
    if drift == "consent":
        prepared = replace(prepared, execution_fingerprint=json_fingerprint("changed-config"))
    elif drift == "profile":
        prepared = replace(prepared, schema=ExtractionSchema(allowed_classes=("onto:other",)))
    elif drift == "bytes":
        prepared = replace(prepared, original=b"changed bytes")
    pipeline = PassageJobHandlers(
        artifacts,
        prepare_extraction=lambda _: nullcontext(prepared),
        prepare_linking=link,
        open_staging=lambda: nullcontext(staging),
    )
    job = JobSpec(
        job_id="passage",
        tasks=(
            TaskSpec(
                task_id="extract",
                kind=EXTRACT,
                input_ref=extraction_input_ref(operation, FINGERPRINT),
            ),
            TaskSpec(
                task_id="link",
                kind=LINK,
                input_ref=link_ref,
                depends_on=(Dependency(task_id="extract", requires_output=True),),
            ),
            TaskSpec(
                task_id="stage",
                kind=STAGE,
                depends_on=(Dependency(task_id="link", requires_output=True),),
            ),
        ),
    )
    return pipeline, job, staging, artifacts, raw


def _worker_crash(path, kind):
    pipeline, job, _, _, _ = build(path)
    queue = SqliteJobQueue(path / "queue.sqlite3")
    queue.submit(job)
    handlers = pipeline.handlers()
    execute = handlers[kind]

    def run_then_exit(ctx):
        result = execute(ctx)
        os._exit(37 if result.output_ref is not None else 2)

    handlers[kind] = run_then_exit
    JobDispatcher(queue, handlers, recovery=pipeline.recovery(), poll_interval=0.01).start()
    Event().wait(10)  # Keep the process main thread alive until the simulated crash.


def _run(queue, pipeline, expected):
    worker = JobDispatcher(
        queue, pipeline.handlers(), recovery=pipeline.recovery(), poll_interval=0.01
    )
    worker.start()
    try:
        end = monotonic() + 5
        while monotonic() < end:
            snapshot = queue.snapshot("passage")
            if tuple(task.status for task in snapshot.tasks) == expected:
                return snapshot
            sleep(0.01)
        assert tuple(task.status for task in snapshot.tasks) == expected
    finally:
        assert worker.stop(timeout=5)


@pytest.mark.parametrize("crash", [EXTRACT, STAGE])
def test_recover_real_artifact_and_staging_receipt(tmp_path, crash):
    process = get_context("spawn").Process(target=_worker_crash, args=(tmp_path, crash))
    process.start()
    try:
        process.join(10)
        assert process.exitcode == 37
    finally:
        if process.is_alive():
            process.kill()
            process.join(5)
        process.close()

    pipeline, _, staging, artifacts, raw = build(tmp_path)
    queue = SqliteJobQueue(tmp_path / "queue.sqlite3")
    before = len(staging.list()[0])
    assert before == (1 if crash == STAGE else 0)
    snapshot = _run(queue, pipeline, ("succeeded", "succeeded", "succeeded"))
    assert [task.attempt for task in snapshot.tasks] == [1, 1, 1]
    assert (tmp_path / "model-calls.txt").read_text() == "called\n"
    records, _ = staging.list()
    assert len(records) == 1 and records[0]["reviews"] == ()
    assert records[0]["staged_id"] == snapshot.tasks[2].output_ref
    linked = artifacts.find(snapshot.tasks[1].output_ref)
    assert linked.linking.linked_count == 1
    assert any(
        candidate.reuse_entity_id == "known:ada" for candidate in records[0]["candidates"].entities
    )
    for candidate in records[0]["candidates"].entities:
        for evidence in candidate.evidence:
            evidence.verify(raw)
    assert any(event.kind == "reconciled" for event in queue.events())


@pytest.mark.parametrize(
    ("drift", "error"),
    [
        ("consent", "extraction-binding-changed"),
        ("profile", "extraction-profile-changed"),
        ("bytes", "handler-error"),
        ("visibility", "handler-error"),
    ],
)
def test_refuses_changed_inputs_before_sending_or_staging(tmp_path, drift, error):
    pipeline, job, staging, _, _ = build(tmp_path, drift=drift)
    queue = SqliteJobQueue(tmp_path / "queue.sqlite3")
    queue.submit(job)
    if drift == "visibility":
        assert (
            _run(queue, pipeline, ("succeeded", "failed", "blocked")).tasks[1].error_code == error
        )
    else:
        assert _run(queue, pipeline, ("failed", "blocked", "blocked")).tasks[0].error_code == error
        assert not (tmp_path / "model-calls.txt").exists()
    assert staging.list()[0] == ()


def test_artifact_replay_conflict_integrity_and_store_identity(tmp_path):
    pipeline, job, _, artifacts, _ = build(tmp_path)
    queue = SqliteJobQueue(tmp_path / "queue.sqlite3")
    queue.submit(job)
    snapshot = _run(queue, pipeline, ("succeeded", "succeeded", "succeeded"))
    ref = snapshot.tasks[0].output_ref
    artifact = artifacts.find(ref)
    artifacts.put(ref, artifact)
    with pytest.raises(ValueError, match="different data"):
        artifacts.put(ref, artifact.model_copy(update={"phase": "linked"}))
    with pytest.raises(ValueError, match="not a supported"):
        PassageArtifacts(tmp_path / "queue.sqlite3")
    with connect(tmp_path / "artifacts.sqlite3") as db:
        db.execute("UPDATE artifacts SET payload = ? WHERE ref = ?", (b"invalid", ref))
    with pytest.raises(ValueError, match="integrity"):
        artifacts.find(ref)


@pytest.mark.parametrize("engine", ["jere", "gliner"])
def test_existing_extractors_run_through_queue_offline(tmp_path, engine):
    pipeline, job, staging, _, raw = build(tmp_path, engine=engine)
    queue = SqliteJobQueue(tmp_path / "queue.sqlite3")
    queue.submit(job)
    snapshot = _run(queue, pipeline, ("succeeded", "succeeded", "succeeded"))
    proposal = staging.get(snapshot.tasks[2].output_ref)
    assert [item.name for item in proposal["candidates"].entities] == ["Ada"]
    candidate = proposal["candidates"].entities[0]
    assert candidate.reuse_entity_id == "known:ada"
    candidate.evidence[0].verify(raw)


def test_jere_retry_and_tool_progress_never_contains_payloads(tmp_path):
    model = scripted_chat_model(
        (
            FakeChatMessage(content="not a final private reply"),
            FakeChatMessage(
                tool_calls=(FakeToolCall(name="search_subject_text", args={"query": "Ada"}),)
            ),
            FakeChatMessage(
                content='{"entities":[{"key":"e1","name":"Ada","class_id":"onto:person",'
                '"evidence_quotes":["Ada"]}],"relations":[]}'
            ),
        )
    )
    pipeline, job, _, _, _ = build(tmp_path, extractor=_jere(tmp_path, model, attempts=2, steps=2))
    queue = SqliteJobQueue(tmp_path / "queue.sqlite3")
    queue.submit(job)
    snapshot = _run(queue, pipeline, ("succeeded", "succeeded", "succeeded"))
    assert snapshot.tasks[0].attempt == 1  # Two JERE attempts, one queue attempt.
    events = queue.events()
    observed = [
        (e.progress.stage, e.progress.attempt_index, e.progress.attempt_limit)
        for e in events
        if e.progress and e.progress.attempt_index
    ]
    assert observed == [
        ("jere-model-wait", 1, 2),
        ("jere-validating", 1, 2),
        ("jere-model-wait", 2, 2),
        ("jere-tool-running", 2, 2),
        ("jere-model-wait", 2, 2),
        ("jere-validating", 2, 2),
    ]
    assert all(
        "Ada" not in e.model_dump_json() and "private" not in e.model_dump_json() for e in events
    )


def test_bad_jere_reply_is_not_an_empty_success(tmp_path):
    model = scripted_chat_model((FakeChatMessage(content="not a proposal"),))
    pipeline, job, staging, _, _ = build(tmp_path, extractor=_jere(tmp_path, model))
    queue = SqliteJobQueue(tmp_path / "queue.sqlite3")
    queue.submit(job)
    snapshot = _run(queue, pipeline, ("failed", "blocked", "blocked"))
    assert snapshot.tasks[0].error_code == "jere-invalid-response"
    assert staging.list()[0] == ()


class _SlowChat(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.mark.parametrize("abort", [True, False])
def test_live_jere_model_wait_and_no_late_tool_after_stop(tmp_path, abort):
    entered, release, returned = Event(), Event(), Event()
    calls = []

    def replies():
        calls.append("first")
        entered.set()
        assert release.wait(5)
        returned.set()
        yield AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "get_subject_excerpt",
                    "args": {"start": 0},
                    "id": "first",
                    "type": "tool_call",
                }
            ],
        )
        calls.append("unexpected")
        yield AIMessage(content='{"abstained":true}')

    model = _SlowChat(messages=replies())
    extractor = _jere(tmp_path, model, attempts=2, steps=2, timeout=None if abort else 1)
    pipeline, job, staging, _, _ = build(tmp_path, extractor=extractor)
    path = tmp_path / "queue.sqlite3"
    queue = SqliteJobQueue(path)
    queue.submit(job)
    worker = JobDispatcher(queue, pipeline.handlers(), recovery=pipeline.recovery())
    worker.start()
    try:
        assert entered.wait(5)
        reopened = SqliteJobQueue(path)
        assert reopened.snapshot("passage").tasks[0].progress.stage == "jere-model-wait"
        if abort:
            assert reopened.abort("passage", "extract")
            assert reopened.snapshot("passage").tasks[0].status == "abort-requested"
            assert not returned.is_set()
            release.set()
        end = monotonic() + 5
        while reopened.snapshot("passage").tasks[0].status not in {"aborted", "failed"}:
            assert monotonic() < end
            sleep(0.01)
        task = reopened.snapshot("passage").tasks[0]
        assert task.status == ("aborted" if abort else "failed")
        if not abort:
            assert task.error_code == "jere-timeout" and not returned.is_set()
            release.set()
        assert returned.wait(5)
    finally:
        release.set()
        assert worker.stop(timeout=5)
    assert calls == ["first"]
    assert staging.list()[0] == ()
    assert not any(e.progress and e.progress.stage == "jere-tool-running" for e in queue.events())
