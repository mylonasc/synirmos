"""Durable per-attempt diagnostics for JERE runs, with resumable budgets.

``BasicJereProvider`` (``basic_jere_provider.py``) already caches successful
proposals in an ``AgentCache``, but the cache alone cannot answer an
operator's questions after the process exits: which attempts ran, why an
attempt abstained, how many tool steps and budget units each attempt spent,
or whether a run may resume without spending twice. This module records
exactly that, one immutable ``JereAttemptRecord`` per attempt, in an
append-only ``AttemptJournal``.

Why a dedicated journal instead of the runtime ``EventJournal``
(``runtime/orchestration.py``): that log is typed for ``IngestEvent`` and
``CoverageGap`` records and its ``read()`` rejects unknown record kinds, so
storing attempt diagnostics there would corrupt ingest replay. The journal
here mirrors the same durability pattern (canonical JSON lines,
flush+fsync per append, single writer) without sharing the ingest stream.
Budget continuity mirrors ``Checkpoint.restore_ledger`` via
``restore_ledger`` below: a resumed run continues spending from recorded
counters, never from a silent reset.

Resume semantics, which matter because the provider cache does *not* store
abstentions (see ``_run_proposal``: the abstain path breaks before
``cache.store``):

- A recorded ``completed`` attempt resumes through the provider cache: the
  rerun is a guaranteed cache hit with zero new model spend and identical
  candidates. If the cache file was lost meanwhile, the rerun spends fresh
  and supersedes the record with a new attempt.
- A recorded ``abstained`` attempt resumes *without* re-invoking the model:
  re-proposing an abstention would spend budget only to reproduce the same
  empty answer, so the recorded outcome stands and fresh empty candidates
  with the new run lineage are returned.
- ``failed`` attempts never resume silently: they are diagnostics for the
  operator, and the caller decides whether to retry.

The journal never stages, resolves, or publishes anything; it only observes.
Storage mappings stay outside the agent, and all configuration is explicit
constructor arguments — no new TOML surface.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from ...core.budgets import BudgetLedger
from ...core.contracts import json_fingerprint
from ...core.extraction import ExtractionOperation
from ...core.models import Budgets, FrozenModel, ensure_utc
from .limits import JereLimits

__all__ = [
    "ATTEMPT_RECORD_VERSION",
    "AttemptJournal",
    "AttemptOutcome",
    "JereAttemptRecord",
    "attempt_fingerprint",
    "restore_ledger",
]

ATTEMPT_RECORD_VERSION = 1

AttemptOutcome = Literal["completed", "abstained", "failed"]

#: Ledger counter fields carried across a resume. ``exhausted`` travels
#: separately because it is a mapping, not a counter.
_COUNTER_FIELDS = (
    "commits",
    "work_items",
    "api_requests",
    "text_bytes",
    "llm_requests",
    "llm_input_tokens",
    "llm_output_tokens",
    "estimated_input_tokens",
    "estimated_output_tokens",
)


class JereAttemptRecord(FrozenModel):
    """Immutable diagnostics for one JERE proposal attempt.

    Identity fields (``operation_fingerprint`` plus ``run_id``) decide
    whether a later run may resume from this record; measurement fields
    (tool steps, cache hit, budget deltas, outcome) describe what actually
    happened. ``ledger_counters`` holds the *cumulative* ledger state after
    the attempt, so a resumed run continues shared budgets instead of
    resetting them. Wall-clock timestamps are diagnostics only and never
    participate in identity.
    """

    record_version: int = ATTEMPT_RECORD_VERSION
    operation_id: str
    operation_fingerprint: str
    run_id: str
    method: str = "jere-basic"
    method_version: str = "2"
    prompt_version: str
    model_id: str
    vocabulary_fingerprint: str
    limits: JereLimits = JereLimits()
    tool_steps: int = 0
    cached: bool = False
    abstained: bool = False
    reason: str | None = None
    outcome: AttemptOutcome
    gap_codes: tuple[str, ...] = ()
    llm_requests: int = 0
    estimated_input_tokens: int = 0
    estimated_output_tokens: int = 0
    ledger_counters: dict[str, int] = {}
    ledger_exhausted: dict[str, str] = {}
    started_at: datetime
    finished_at: datetime

    @property
    def budget_delta(self) -> dict[str, int]:
        """Model spend attributable to this attempt alone."""

        return {
            "llm_requests": self.llm_requests,
            "estimated_input_tokens": self.estimated_input_tokens,
            "estimated_output_tokens": self.estimated_output_tokens,
        }


def attempt_fingerprint(
    operation: ExtractionOperation,
    *,
    model_id: str,
    prompt_version: str,
    vocabulary_fingerprint: str,
    limits: JereLimits,
    max_attempts: int,
) -> str:
    """Identify one attempt's lineage with the provider's cache identity.

    The inputs mirror exactly what ``BasicJereProvider.propose`` binds into
    its ``AgentCache`` key (model, prompt version, vocabulary fingerprint,
    operation, effective limits, retry allowance): two attempts share a
    fingerprint only if a cache hit would serve identical candidates. Any
    release, vocabulary, prompt, limit, or subject change is a different
    fingerprint and can never resume from — or be confused with — another
    attempt's record.
    """

    return json_fingerprint(
        {
            "method": "jere-basic",
            "model_id": model_id,
            "prompt_version": prompt_version,
            "vocabulary_fingerprint": vocabulary_fingerprint,
            "operation_id": operation.operation_id,
            "subject_text": operation.subject.text,
            "schema_fingerprint": operation.profile.schema_fingerprint,
            "limits": limits.model_dump(mode="json"),
            "max_attempts": max_attempts,
        }
    )


def restore_ledger(
    limits: Budgets,
    *,
    counters: dict[str, int],
    exhausted: dict[str, str] | None = None,
) -> BudgetLedger:
    """Rebuild a ledger that continues spending from recorded counters.

    This is the attempt-journal analogue of ``Checkpoint.restore_ledger``
    (``runtime/orchestration.py``): every known counter is carried over, so
    a resumed run fails closed against the same limits instead of silently
    restarting from zero. Unknown counter names are ignored; missing ones
    stay at zero. Use it with a ``JereAttemptRecord.ledger_counters``
    snapshot, or with a worker job's embedded budget snapshot.
    """

    ledger = BudgetLedger(limits)
    for field in _COUNTER_FIELDS:
        value = counters.get(field, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"invalid recorded counter {field!r}: {value!r}")
        setattr(ledger, field, value)
    ledger.exhausted = dict(exhausted or {})
    return ledger


class AttemptJournal:
    """Append-only JSONL log of ``JereAttemptRecord`` entries.

    One canonical JSON object per line, flushed and fsynced on every
    append. This is a trusted local, single-writer log for one run's
    diagnostics — concurrent writers from separate processes must use
    separate journal files (the worker hands each job its own attempt
    journal path for exactly this reason). Reading never mutates state,
    so attempt records stay inspectable after the proposing process exits.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def record(self, record: JereAttemptRecord) -> JereAttemptRecord:
        """Durably append one attempt record; returns it unchanged."""

        if record.record_version != ATTEMPT_RECORD_VERSION:
            raise ValueError(
                f"Refusing attempt record v{record.record_version}; "
                f"this journal writes v{ATTEMPT_RECORD_VERSION}"
            )
        self._path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return record

    def read_all(self) -> tuple[JereAttemptRecord, ...]:
        """Return every well-formed record in append order.

        A missing file means no attempts have been recorded yet and reads
        as empty; a malformed line raises, since a half-written journal
        must be inspected rather than silently skipped.
        """

        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ()
        records = []
        for lineno, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                records.append(JereAttemptRecord.model_validate(json.loads(line)))
            except ValueError as exc:
                raise ValueError(
                    f"attempt journal {self._path} line {lineno} is corrupted: {exc}"
                ) from exc
        return tuple(records)

    def attempts_for(self, operation_id: str) -> tuple[JereAttemptRecord, ...]:
        """Return all records for one operation, in append order."""

        return tuple(r for r in self.read_all() if r.operation_id == operation_id)

    def completed_attempt(
        self, operation_fingerprint: str, run_id: str
    ) -> JereAttemptRecord | None:
        """Return the latest resumable record for this fingerprint and run.

        Only ``completed`` and ``abstained`` attempts are resumable: both
        are definitive answers whose lineage the journal can vouch for.
        ``failed`` attempts are diagnostics for the operator, never an
        implicit retry — the caller must start a new attempt explicitly.
        """

        matches = [
            record
            for record in self.read_all()
            if record.operation_fingerprint == operation_fingerprint
            and record.run_id == run_id
            and record.outcome in ("completed", "abstained")
        ]
        return matches[-1] if matches else None

    def latest_for_run(self, run_id: str) -> JereAttemptRecord | None:
        """Return the latest record of any outcome for budget restoration."""

        matches = [record for record in self.read_all() if record.run_id == run_id]
        return matches[-1] if matches else None


def _utcnow() -> datetime:
    return ensure_utc(datetime.now(UTC))


def _counters_of(ledger: BudgetLedger) -> dict[str, int]:
    return {field: getattr(ledger, field) for field in _COUNTER_FIELDS}


def _record_from_run(
    *,
    operation: ExtractionOperation,
    operation_fingerprint: str,
    run_id: str,
    prompt_version: str,
    model_id: str,
    vocabulary_fingerprint: str,
    limits: JereLimits,
    tool_steps: int,
    cached: bool,
    abstained: bool,
    reason: str | None,
    outcome: AttemptOutcome,
    gap_codes: tuple[str, ...],
    spent: dict[str, int],
    ledger: BudgetLedger,
    started_at: datetime,
    finished_at: datetime,
) -> JereAttemptRecord:
    """Assemble one record; kept private so identity stays in one place."""

    return JereAttemptRecord(
        operation_id=operation.operation_id,
        operation_fingerprint=operation_fingerprint,
        run_id=run_id,
        prompt_version=prompt_version,
        model_id=model_id,
        vocabulary_fingerprint=vocabulary_fingerprint,
        limits=limits,
        tool_steps=tool_steps,
        cached=cached,
        abstained=abstained,
        reason=reason,
        outcome=outcome,
        gap_codes=gap_codes,
        llm_requests=spent.get("llm_requests", 0),
        estimated_input_tokens=spent.get("estimated_input_tokens", 0),
        estimated_output_tokens=spent.get("estimated_output_tokens", 0),
        ledger_counters=_counters_of(ledger),
        ledger_exhausted=dict(ledger.exhausted),
        started_at=started_at,
        finished_at=finished_at,
    )


def _spent_since(ledger: BudgetLedger, before: dict[str, Any]) -> dict[str, int]:
    return {
        "llm_requests": ledger.llm_requests - before["llm_requests"],
        "estimated_input_tokens": ledger.estimated_input_tokens - before["estimated_input_tokens"],
        "estimated_output_tokens": ledger.estimated_output_tokens
        - before["estimated_output_tokens"],
    }
