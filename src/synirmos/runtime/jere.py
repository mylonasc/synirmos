"""Opt-in durable JERE attempts: recorded proposals with resumable budgets.

The agent (``processing/agentic``) proposes; this module composes one
proposal run with durability. :func:`run_recorded_attempt` executes a
``BasicJereProvider`` against an ``ExtractionOperation`` — optionally
through the ``propose_and_validate`` trust boundary
(``extraction/profiles.py``) — and appends one ``JereAttemptRecord`` per
fresh attempt to an ``AttemptJournal``. A later call with the same
operation fingerprint and run id resumes from the record instead of
spending model budget twice.

Resume relies on two independent guarantees that compose rather than
duplicate each other:

- The provider's ``AgentCache`` serves byte-identical candidates for a
  completed attempt, so the resumed rerun spends nothing and its lineage
  is identical by construction.
- The journal record carries cumulative ledger counters, so the resumed
  run continues shared budgets instead of resetting them. Restore with
  ``AttemptJournal.latest_for_run`` plus ``restore_ledger``.

Abstentions are *not* cached by the provider, so a recorded abstention
resumes without re-invoking the model at all. Failures are recorded and
re-raised: they are diagnostics, never silent retries.

Nothing here stages, resolves, publishes, or maps storage. All inputs are
explicit constructor-style arguments; there is no new configuration
surface.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..core.budgets import BudgetLedger
from ..core.extraction import ExtractionCandidates
from ..core.models import CoverageGap
from ..extraction.profiles import propose_and_validate
from ..extraction.schema import ExtractionSchema
from ..processing.agentic.attempts import (
    AttemptJournal,
    AttemptOutcome,
    JereAttemptRecord,
    _counters_of,
    _record_from_run,
    _spent_since,
    _utcnow,
    attempt_fingerprint,
)
from ..processing.agentic.basic_jere_provider import BasicJereProvider

if TYPE_CHECKING:
    from ..core.extraction import ExtractionOperation

__all__ = ["run_recorded_attempt"]


def run_recorded_attempt(
    provider: BasicJereProvider,
    operation: ExtractionOperation,
    *,
    run_id: str,
    ledger: BudgetLedger,
    journal: AttemptJournal | None,
    schema: ExtractionSchema | None = None,
    original: bytes | None = None,
    source: str = "extraction",
) -> tuple[ExtractionCandidates, tuple[CoverageGap, ...], JereAttemptRecord | None]:
    """Propose (and optionally validate) with durable per-attempt diagnostics.

    When ``journal`` holds a resumable record for this exact attempt
    identity — same operation fingerprint and same ``run_id`` — the call
    resumes: a recorded ``completed`` attempt re-runs through the provider
    cache (a hit spends nothing; a lost cache spends fresh and supersedes
    the record), while a recorded ``abstained`` attempt returns fresh empty
    candidates without touching the model, since abstentions are never
    cached. Without a prior record the provider runs once and the outcome
    is journaled, including budget deltas and cumulative counters.

    Args:
        provider: Configured ``BasicJereProvider``. Must have been built
            with ``ledger``; the same ledger object must be passed here so
            spend attribution is exact.
        operation: The extraction run to propose for.
        run_id: Nonblank identifier threading this attempt through
            candidates, provider cache, journal, and any persisted
            staging record.
        ledger: The shared ledger the provider spends from. Restored via
            ``restore_ledger`` when resuming across processes.
        journal: Durable attempt log, or ``None`` to run unrecorded
            (identical proposals, no diagnostics, no resume).
        schema: Optional compiled schema; when given together with
            ``original``, the run goes through ``propose_and_validate``
            and schema exclusions are recorded as gap codes. When
            omitted, only ``provider.propose`` runs and gaps are empty.
        original: The exact captured source bytes evidence is verified
            against. Required together with ``schema``.
        source: Gap-source label forwarded to validation.

    Returns:
        ``(candidates, gaps, record)`` where ``record`` is the journaled
        attempt, the resumed prior record, or ``None`` when ``journal``
        is ``None``.
    """

    if (schema is None) != (original is None):
        raise ValueError("schema and original must be given together")
    fingerprint = attempt_fingerprint(
        operation,
        model_id=provider.model_id,
        prompt_version=provider.prompt_version,
        vocabulary_fingerprint=provider.vocabulary.fingerprint,
        limits=provider.limits,
        max_attempts=provider.max_attempts,
    )
    prior = journal.completed_attempt(fingerprint, run_id) if journal is not None else None
    if prior is not None and prior.outcome == "abstained":
        return (
            ExtractionCandidates(operation=operation, run_id=run_id),
            (),
            prior,
        )

    before = _counters_of(ledger)
    started_at = _utcnow()
    try:
        if schema is not None and original is not None:
            candidates, gaps = propose_and_validate(
                operation, provider, schema, original, run_id=run_id, source=source
            )
        else:
            candidates, gaps = provider.propose(operation, run_id=run_id), ()
    except Exception as exc:
        if journal is not None:
            journal.record(
                _record_from_run(
                    operation=operation,
                    operation_fingerprint=fingerprint,
                    run_id=run_id,
                    prompt_version=provider.prompt_version,
                    model_id=provider.model_id,
                    vocabulary_fingerprint=provider.vocabulary.fingerprint,
                    limits=provider.limits,
                    tool_steps=provider.report.tool_steps,
                    cached=False,
                    abstained=False,
                    reason=f"{type(exc).__name__}: {exc}",
                    outcome="failed",
                    gap_codes=(),
                    spent=_spent_since(ledger, before),
                    ledger=ledger,
                    started_at=started_at,
                    finished_at=_utcnow(),
                )
            )
        raise

    report = provider.report
    outcome: AttemptOutcome = "abstained" if report.abstained else "completed"
    if prior is not None and report.cached:
        return candidates, gaps, prior
    record: JereAttemptRecord | None = None
    if journal is not None:
        record = journal.record(
            _record_from_run(
                operation=operation,
                operation_fingerprint=fingerprint,
                run_id=run_id,
                prompt_version=provider.prompt_version,
                model_id=provider.model_id,
                vocabulary_fingerprint=provider.vocabulary.fingerprint,
                limits=provider.limits,
                tool_steps=report.tool_steps,
                cached=report.cached,
                abstained=report.abstained,
                reason=report.reason,
                outcome=outcome,
                gap_codes=tuple(sorted({gap.code for gap in gaps})),
                spent=_spent_since(ledger, before),
                ledger=ledger,
                started_at=started_at,
                finished_at=_utcnow(),
            )
        )
    return candidates, gaps, record
