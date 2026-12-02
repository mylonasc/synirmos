"""Durable JERE attempts: journaling, resume, budgets, and worker execution.

Offline throughout: every model is an in-process scripted chat model (or a
JSON-embedded script rebuilt in the worker child), so attempt records,
resume, budget restoration, and the JERE job envelope are reproducible
without credentials. These tests prove the stage-6 wiring, not
real-model quality.
"""

from __future__ import annotations

import base64
import json

import pytest
from langchain_core.messages import AIMessage

from synirmos.core.budgets import BudgetExceeded, BudgetLedger
from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.documents import ContentMismatchError
from synirmos.core.extraction import ExtractionOperation
from synirmos.core.models import Budgets, LLMSettings
from synirmos.extraction.profiles import profile_for_schema
from synirmos.extraction.schema import ExtractionSchema
from synirmos.processing.agentic import (
    AttemptJournal,
    JereAttemptRecord,
    attempt_fingerprint,
    restore_ledger,
)
from synirmos.processing.labeling import ContentFeatures, TopicRegistry
from synirmos.runtime.jere import run_recorded_attempt
from synirmos.runtime.worker import (
    FakeChatMessage,
    FakeToolCall,
    JereJobSpec,
    JobQueue,
    WorkJob,
    charge_jere_usage,
    collect_results,
    run_job_file,
)
from tests.test_jere_basic import (
    NOW,
    fake_tool_model,
    operation_for,
    provider,
    tool_call,
    valid_proposal,
    vocabulary,
)

SCHEMA = ExtractionSchema(
    allowed_classes=("Person", "Organization"),
    allowed_predicates=("worksFor", "relatedTo"),
)


def _spec(name: str) -> ArtifactSpec:
    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )


def schema_operation() -> tuple[ExtractionOperation, bytes]:
    base, data = operation_for()
    profile = profile_for_schema(
        SCHEMA,
        ontology_release="release:one",
        task=_spec("task"),
        model=_spec("model"),
        prompt=_spec("prompt"),
        tools=_spec("tools"),
    )
    return base.model_copy(update={"profile": profile}), data


def success_model():
    return fake_tool_model(
        tool_call("search_entities", {"query": "Ada"}),
        AIMessage(content=valid_proposal()),
    )


def script_messages() -> tuple[FakeChatMessage, ...]:
    return (
        FakeChatMessage(
            content="",
            tool_calls=(FakeToolCall(name="search_entities", args={"query": "Ada"}),),
        ),
        FakeChatMessage(content=valid_proposal()),
    )


def recorded_run(tmp_path, *, run_id="run:jere:1", journal_name="attempts.jsonl"):
    operation, data = schema_operation()
    agent, ledger = provider(success_model(), tmp_path)
    journal = AttemptJournal(tmp_path / journal_name)
    candidates, gaps, record = run_recorded_attempt(
        agent,
        operation,
        run_id=run_id,
        ledger=ledger,
        journal=journal,
        schema=SCHEMA,
        original=data,
    )
    return operation, data, agent, ledger, journal, candidates, gaps, record


def test_recorded_attempt_journals_full_diagnostics(tmp_path):
    operation, _, agent, ledger, journal, candidates, gaps, record = recorded_run(tmp_path)

    assert [entity.name for entity in candidates.entities] == ["Ada", "Acme"]
    assert gaps == ()
    assert record is not None
    assert record.outcome == "completed"
    assert not record.abstained and not record.cached
    assert record.tool_steps == agent.report.tool_steps >= 1
    assert record.prompt_version == agent.prompt_version
    assert record.model_id == agent.model_id
    assert record.vocabulary_fingerprint == vocabulary().fingerprint
    assert record.operation_fingerprint == attempt_fingerprint(
        operation,
        model_id=agent.model_id,
        prompt_version=agent.prompt_version,
        vocabulary_fingerprint=agent.vocabulary.fingerprint,
        limits=agent.limits,
        max_attempts=agent.max_attempts,
    )
    assert record.llm_requests == ledger.llm_requests > 0
    assert record.ledger_counters["llm_requests"] == ledger.llm_requests
    assert journal.read_all() == (record,)
    assert journal.attempts_for(operation.operation_id) == (record,)


def test_resume_completed_attempt_spends_nothing(tmp_path):
    operation, data, agent, ledger, journal, candidates, gaps, first = recorded_run(
        tmp_path, run_id="run:resume"
    )
    invocations = agent.invocations
    counters = dict(first.ledger_counters)

    rerun, rerun_gaps, second = run_recorded_attempt(
        agent,
        operation,
        run_id="run:resume",
        ledger=ledger,
        journal=journal,
        schema=SCHEMA,
        original=data,
    )

    assert second == first
    assert [entity.name for entity in rerun.entities] == ["Ada", "Acme"]
    assert rerun_gaps == gaps
    assert agent.report.cached
    assert agent.invocations == invocations
    assert ledger.llm_requests == counters["llm_requests"]
    assert len(journal.read_all()) == 1


def test_superseded_record_after_cache_loss(tmp_path):
    operation, data, agent, ledger, journal, _, _, first = recorded_run(
        tmp_path, run_id="run:cache-loss"
    )
    (tmp_path / "jere-cache.json").unlink()
    fresh, fresh_ledger = provider(success_model(), tmp_path)

    _, _, second = run_recorded_attempt(
        fresh,
        operation,
        run_id="run:cache-loss",
        ledger=fresh_ledger,
        journal=journal,
        schema=SCHEMA,
        original=data,
    )

    assert second is not None and second != first
    assert not second.cached and second.outcome == "completed"
    assert [record.outcome for record in journal.read_all()] == ["completed"] * 2
    assert fresh_ledger.llm_requests > 0


def test_resume_abstained_attempt_skips_the_model(tmp_path):
    operation, data = schema_operation()
    abstaining = fake_tool_model(
        AIMessage(
            content=json.dumps(
                {
                    "entities": [],
                    "relations": [],
                    "abstained": True,
                    "rationale": "nothing usable",
                }
            )
        )
    )
    agent, ledger = provider(abstaining, tmp_path)
    journal = AttemptJournal(tmp_path / "attempts.jsonl")

    empty, _, first = run_recorded_attempt(
        agent,
        operation,
        run_id="run:abstain",
        ledger=ledger,
        journal=journal,
        schema=SCHEMA,
        original=data,
    )

    assert empty.entities == () and empty.relations == ()
    assert first is not None and first.outcome == "abstained"

    never_called, quiet_ledger = provider(fake_tool_model(), tmp_path)
    rerun, _, second = run_recorded_attempt(
        never_called,
        operation,
        run_id="run:abstain",
        ledger=quiet_ledger,
        journal=journal,
        schema=SCHEMA,
        original=data,
    )

    assert rerun.entities == () and second == first
    assert never_called.invocations == 0
    assert quiet_ledger.llm_requests == 0
    assert len(journal.read_all()) == 1


def test_failed_attempt_is_recorded_and_reraised(tmp_path):
    operation, data = schema_operation()
    agent, ledger = provider(success_model(), tmp_path)
    journal = AttemptJournal(tmp_path / "attempts.jsonl")
    tampered = bytearray(data)
    tampered[0] ^= 1

    with pytest.raises(ContentMismatchError):
        run_recorded_attempt(
            agent,
            operation,
            run_id="run:tampered",
            ledger=ledger,
            journal=journal,
            schema=SCHEMA,
            original=bytes(tampered),
        )

    (record,) = journal.read_all()
    assert record.outcome == "failed"
    assert "ContentMismatchError" in (record.reason or "")
    assert journal.completed_attempt(record.operation_fingerprint, "run:tampered") is None

    with pytest.raises(ContentMismatchError):
        run_recorded_attempt(
            agent,
            operation,
            run_id="run:tampered-bare",
            ledger=ledger,
            journal=None,
            schema=SCHEMA,
            original=bytes(tampered),
        )


def test_run_without_journal_returns_no_record(tmp_path):
    operation, data = schema_operation()
    agent, ledger = provider(success_model(), tmp_path)

    candidates, gaps, record = run_recorded_attempt(
        agent,
        operation,
        run_id="run:bare",
        ledger=ledger,
        journal=None,
        schema=SCHEMA,
        original=data,
    )

    assert [entity.name for entity in candidates.entities] == ["Ada", "Acme"]
    assert gaps == () and record is None

    unvalidated, no_gaps, no_record = run_recorded_attempt(
        agent,
        operation,
        run_id="run:bare-unvalidated",
        ledger=ledger,
        journal=None,
    )
    assert [entity.name for entity in unvalidated.entities] == ["Ada", "Acme"]
    assert no_gaps == () and no_record is None


def test_schema_and_original_must_pair(tmp_path):
    operation, data = schema_operation()
    agent, ledger = provider(success_model(), tmp_path)

    with pytest.raises(ValueError, match="together"):
        run_recorded_attempt(
            agent,
            operation,
            run_id="run:bad",
            ledger=ledger,
            journal=None,
            schema=SCHEMA,
            original=None,
        )


def test_restore_ledger_continues_instead_of_resetting():
    spent = BudgetLedger(Budgets())
    spent.reserve_llm(input_tokens=10, output_tokens=5)
    spent.reserve_api(2)

    restored = restore_ledger(
        Budgets(),
        counters={
            "llm_requests": spent.llm_requests,
            "llm_input_tokens": spent.llm_input_tokens,
            "llm_output_tokens": spent.llm_output_tokens,
            "estimated_input_tokens": spent.estimated_input_tokens,
            "estimated_output_tokens": spent.estimated_output_tokens,
            "api_requests": spent.api_requests,
            "bogus-dimension": 99,
        },
        exhausted={"llm_requests": "earlier"},
    )

    assert restored.llm_requests == 1
    assert restored.api_requests == 2
    assert restored.exhausted == {"llm_requests": "earlier"}
    tight = restore_ledger(
        Budgets(max_llm_requests=1),
        counters={"llm_requests": 1},
    )
    with pytest.raises(BudgetExceeded):
        tight.reserve_llm(input_tokens=1, output_tokens=1)


def test_restore_ledger_rejects_invalid_counters():
    with pytest.raises(ValueError, match="llm_requests"):
        restore_ledger(Budgets(), counters={"llm_requests": -1})
    with pytest.raises(ValueError, match="llm_requests"):
        restore_ledger(Budgets(), counters={"llm_requests": True})


def test_journal_edge_cases(tmp_path):
    journal = AttemptJournal(tmp_path / "missing.jsonl")

    assert journal.read_all() == ()
    assert journal.completed_attempt("nope", "run:none") is None
    assert journal.latest_for_run("run:none") is None

    journal.path.write_text("\nnot json\n", encoding="utf-8")
    with pytest.raises(ValueError, match="corrupted"):
        journal.read_all()

    operation, _ = schema_operation()
    record = JereAttemptRecord(
        operation_id=operation.operation_id,
        operation_fingerprint="fp",
        run_id="run:version",
        prompt_version="v1",
        model_id="test:model",
        vocabulary_fingerprint="vocab",
        outcome="completed",
        started_at=NOW,
        finished_at=NOW,
    )
    with pytest.raises(ValueError, match="v99"):
        journal.record(record.model_copy(update={"record_version": 99}))


def _jere_job(tmp_path, *, job_id="jere-job-1", tampered=False, journal=True):
    operation, data = schema_operation()
    payload = bytearray(data)
    if tampered:
        payload[0] ^= 1
    spec = JereJobSpec(
        operation=operation,
        extraction_schema=SCHEMA,
        original_b64=base64.b64encode(bytes(payload)).decode("ascii"),
        llm=LLMSettings(
            enabled=True,
            privacy_consent=True,
            provider="openai",
            model="scripted",
            prompt_version="v1",
        ),
        fake_script=script_messages(),
        attempt_journal=str(tmp_path / "attempts.jsonl") if journal else None,
    )
    return (
        WorkJob(
            job_id=job_id,
            subject_id="subject:one",
            work_item_number=1,
            subject_text=operation.subject.text,
            features=ContentFeatures(subject_id="subject:one"),
            candidates=(),
            registry=TopicRegistry(version=0, updated_at=NOW),
            info_horizon=NOW,
            run_id="run:worker:1",
            method="jere",
            jere=spec,
        ),
        operation,
    )


def test_jere_job_completes_with_diagnostics_and_chargeback(tmp_path):
    queue = JobQueue(tmp_path / "queue")
    job, _ = _jere_job(tmp_path)
    queue.submit(job)

    summary = run_job_file(str(tmp_path / "queue"), job.job_id, cache_dir=str(tmp_path / "cache"))

    assert summary["completed"] is True
    assert summary["outcome"] == "completed"
    assert summary["usage"]["llm_requests"] > 0
    result = queue.jere_result(job.job_id)
    assert result is not None
    assert [entity.name for entity in result.candidates.entities] == ["Ada", "Acme"]
    assert result.gaps == ()
    assert result.attempt == 1
    assert result.info_horizon == NOW
    assert result.diagnostics is not None
    assert result.diagnostics.outcome == "completed"
    assert result.usage == summary["usage"]

    journal = AttemptJournal(tmp_path / "attempts.jsonl")
    assert len(journal.read_all()) == 1

    parent = BudgetLedger(Budgets())
    charge_jere_usage(parent, result.usage)
    assert parent.llm_requests == result.usage["llm_requests"]
    assert parent.estimated_input_tokens == result.usage["estimated_input_tokens"]

    assert run_job_file(str(tmp_path / "queue"), job.job_id)["repeated"] is True


def test_interrupted_jere_job_resumes_identically(tmp_path):
    queue = JobQueue(tmp_path / "queue")
    job, _ = _jere_job(tmp_path, job_id="jere-job-2")
    queue.submit(job)
    queue.claim(job.job_id, worker_pid=111)
    queue.record_attempt(job.job_id)
    queue.reset(job.job_id)  # pool crash handling leaves the job pending
    assert queue.pending() == [job.job_id]

    summary = run_job_file(str(tmp_path / "queue"), job.job_id, cache_dir=str(tmp_path / "cache"))

    assert summary["completed"] is True
    assert queue.jere_result(job.job_id).attempt == 2
    assert queue.load(job.job_id).status == "completed"
    assert queue.pending() == []
    assert collect_results(queue) == []


def test_jere_job_failure_is_retryable_and_recorded(tmp_path):
    queue = JobQueue(tmp_path / "queue")
    bad, _ = _jere_job(tmp_path, job_id="jere-bad", tampered=True)
    queue.submit(bad)

    summary = run_job_file(str(tmp_path / "queue"), bad.job_id, cache_dir=str(tmp_path / "cache"))

    assert summary["failed"] is True
    assert queue.load(bad.job_id).status == "pending"
    (record,) = AttemptJournal(tmp_path / "attempts.jsonl").read_all()
    assert record.outcome == "failed"

    undecodable, _ = _jere_job(tmp_path, job_id="jere-undecodable")
    undecodable = undecodable.model_copy(
        update={"jere": undecodable.jere.model_copy(update={"original_b64": "!!!"})}
    )
    queue.submit(undecodable)
    summary = run_job_file(
        str(tmp_path / "queue"), undecodable.job_id, cache_dir=str(tmp_path / "cache")
    )
    assert summary["failed"] is True


def test_jere_job_without_spec_fails_closed(tmp_path):
    from tests.test_worker import job as analysis_job

    queue = JobQueue(tmp_path / "queue")
    job_id = queue.submit(analysis_job(11).model_copy(update={"method": "jere"}))

    assert run_job_file(str(tmp_path / "queue"), job_id)["failed"] is True
    assert "JereJobSpec" in run_job_file(str(tmp_path / "queue"), job_id)["error"]


def test_charge_jere_usage_bounds(tmp_path):
    spent = {"llm_requests": 2, "estimated_input_tokens": 12, "estimated_output_tokens": 4}
    ledger = BudgetLedger(Budgets())
    charge_jere_usage(ledger, spent)
    assert ledger.llm_requests == 2
    assert ledger.estimated_input_tokens == 12

    noop = BudgetLedger(Budgets())
    charge_jere_usage(noop, {"llm_requests": 0})
    assert noop.llm_requests == 0

    with pytest.raises(ValueError, match="usage"):
        charge_jere_usage(BudgetLedger(Budgets()), {"llm_requests": -1})
    with pytest.raises(BudgetExceeded):
        charge_jere_usage(BudgetLedger(Budgets(max_llm_requests=1)), spent)
