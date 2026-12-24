"""File-backed staging with operation/payload identity and durable review.

Breaking v2: staged identity excludes incidental run IDs. The same operation
redelivered under a retry run returns the same staged ID without duplicating
rows; run lineage is merged into the single row. Reviews are durable
transitions (PROPOSED -> APPROVED/REJECTED, APPROVED -> RETRACTED,
REJECTED -> APPROVED); duplicates and illegal transitions fail.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..core.contracts import json_fingerprint
from ..core.extraction import ExtractionCandidates, ReviewDecision
from ..core.graph import ApprovalStatus
from ..core.models import CoverageGap

FORMAT = "staging-v2"
_MAX_BYTES = 64 * 1024 * 1024
_MAX_RECORDS = 10_000
_PAGE_LIMIT = 1_000


class StagingError(ValueError):
    pass


def _staged_id(candidates: ExtractionCandidates, gaps: tuple[CoverageGap, ...]) -> str:
    payload = candidates.model_dump(mode="json", exclude={"run_id"})
    return json_fingerprint(
        {
            "format": FORMAT,
            "operation": payload["operation"],
            "entities": payload["entities"],
            "relations": payload["relations"],
            "gaps": [g.model_dump(mode="json") for g in gaps],
        }
    )


def _check_record(record: dict) -> dict:
    try:
        if record["format"] != FORMAT:
            raise ValueError("unsupported staging format")
        candidates = ExtractionCandidates.model_validate(record["candidates"])
        gaps = tuple(CoverageGap.model_validate(g) for g in record.get("gaps", ()))
        reviews = tuple(ReviewDecision.model_validate(r) for r in record.get("reviews", ()))
        run_ids = tuple(record.get("run_ids", ()))
        if not run_ids or any(not isinstance(r, str) or not r.strip() for r in run_ids):
            raise ValueError("staging run lineage must be nonblank")
        if len(set(run_ids)) != len(run_ids):
            raise ValueError("staging run lineage contains duplicates")
        seen = set()
        for review in reviews:
            if review.decision_id in seen:
                raise ValueError("duplicate review decision")
            seen.add(review.decision_id)
        if _staged_id(candidates, gaps) != record["staged_id"]:
            raise ValueError("staging identity does not match payload")
    except (KeyError, TypeError, ValueError) as exc:
        raise StagingError(f"invalid staging record: {exc}") from exc
    return {
        "staged_id": record["staged_id"],
        "candidates": candidates,
        "gaps": gaps,
        "run_ids": run_ids,
        "reviews": reviews,
    }


class StagingStore:
    """Append-by-identity JSONL with atomic run-lineage/review updates."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        if self._path.is_symlink():
            raise StagingError("staging path must not be a symlink")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.is_symlink():
            raise StagingError("staging path must not be a symlink")
        if not self._path.exists():
            self._path.write_text("", encoding="utf-8")

    @property
    def path(self) -> Path:
        return self._path

    def stage(self, candidates: ExtractionCandidates, gaps: tuple[CoverageGap, ...] = ()) -> str:
        staged_id = _staged_id(candidates, gaps)
        records = self._read_all()
        for record in records:
            if record["staged_id"] == staged_id:
                if candidates.run_id not in record["run_ids"]:
                    self._rewrite(
                        staged_id,
                        {
                            **record,
                            "run_ids": (*record["run_ids"], candidates.run_id),
                        },
                        records=records,
                    )
                return staged_id
        row = {
            "format": FORMAT,
            "staged_id": staged_id,
            "candidates": candidates.model_dump(mode="json"),
            "gaps": [g.model_dump(mode="json") for g in gaps],
            "run_ids": [candidates.run_id],
            "reviews": [],
        }
        _check_record(row)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return staged_id

    @staticmethod
    def proposal_id(candidates: ExtractionCandidates, gaps: tuple[CoverageGap, ...] = ()) -> str:
        """Compute the receipt key without writing or scanning the ledger."""
        return _staged_id(candidates, gaps)

    def find(self, staged_id: str) -> dict | None:
        """Look for a receipt; malformed storage is an error, not a miss."""
        for record in self._read_all():
            if record["staged_id"] == staged_id:
                return record
        return None

    def get(self, staged_id: str) -> dict:
        record = self.find(staged_id)
        if record is None:
            raise StagingError("unknown staged ID")
        return record

    def list(self, *, limit: int = 100, offset: int = 0) -> tuple[tuple[dict, ...], int | None]:
        """Bounded paging over validated records; continuation is an offset."""

        if type(limit) is not int or type(offset) is not int:
            raise StagingError("paging requires integer limit/offset")
        if not 1 <= limit <= _PAGE_LIMIT or offset < 0:
            raise StagingError("paging offset/limit out of bounds")
        records = self._read_all()
        page = tuple(records[offset : offset + limit])
        continuation = offset + len(page) if offset + len(page) < len(records) else None
        return page, continuation

    def review(self, staged_id: str, decision: ReviewDecision) -> dict:
        if not isinstance(decision, ReviewDecision):
            raise StagingError("review requires a ReviewDecision")
        records = self._read_all()
        target = next((r for r in records if r["staged_id"] == staged_id), None)
        if target is None:
            raise StagingError("unknown staged ID")
        if any(r.decision_id == decision.decision_id for r in target["reviews"]):
            raise StagingError("duplicate review decision")
        current = ApprovalStatus.PROPOSED if not target["reviews"] else target["reviews"][-1].status
        allowed = {
            ApprovalStatus.PROPOSED: (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED),
            ApprovalStatus.APPROVED: (ApprovalStatus.RETRACTED,),
            ApprovalStatus.REJECTED: (ApprovalStatus.APPROVED,),
            ApprovalStatus.RETRACTED: (),
        }[current]
        if decision.status not in allowed:
            raise StagingError(f"review transition {current} -> {decision.status} is not allowed")
        updated = {**target, "reviews": (*target["reviews"], decision)}
        return self._rewrite(staged_id, updated, records=records)

    def _read_all(self) -> list[dict]:
        try:
            if self._path.is_symlink():
                raise StagingError("staging path must not be a symlink")
            data = self._path.read_bytes()
        except OSError as exc:
            raise StagingError(f"staging read failed: {exc}") from exc
        if len(data) > _MAX_BYTES:
            raise StagingError("staging file exceeds byte budget")
        records = []
        for lineno, line in enumerate(data.decode("utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            if len(records) >= _MAX_RECORDS:
                raise StagingError("staging file exceeds record budget")
            try:
                raw = json.loads(line)
            except ValueError as exc:
                raise StagingError(f"staging line {lineno} is not JSON: {exc}") from exc
            records.append(_check_record(raw))
        staged_ids = [r["staged_id"] for r in records]
        if len(set(staged_ids)) != len(staged_ids):
            raise StagingError("staging file contains duplicate staged IDs")
        return records

    def _rewrite(self, staged_id: str, updated: dict, *, records: list[dict] | None = None) -> dict:
        records = self._read_all() if records is None else records
        found = False
        rows = []
        validated_target: dict | None = None
        for record in records:
            if record["staged_id"] == staged_id:
                found = True
                row = {
                    "format": FORMAT,
                    "staged_id": staged_id,
                    "candidates": record["candidates"].model_dump(mode="json"),
                    "gaps": [g.model_dump(mode="json") for g in record["gaps"]],
                    "run_ids": list(updated["run_ids"]),
                    "reviews": [r.model_dump(mode="json") for r in updated["reviews"]],
                }
                validated_target = _check_record(row)
                rows.append(row)
            else:
                row = {
                    "format": FORMAT,
                    "staged_id": record["staged_id"],
                    "candidates": record["candidates"].model_dump(mode="json"),
                    "gaps": [g.model_dump(mode="json") for g in record["gaps"]],
                    "run_ids": list(record["run_ids"]),
                    "reviews": [r.model_dump(mode="json") for r in record["reviews"]],
                }
                rows.append(row)
        if not found or validated_target is None:
            raise StagingError("unknown staged ID")
        temporary = self._path.with_name(f".{self._path.name}.{os.getpid()}.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self._path)
        directory = os.open(self._path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return validated_target
