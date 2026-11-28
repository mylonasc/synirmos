"""File-backed staging for proposed candidates; never auto-publishes."""

from __future__ import annotations

import json
from pathlib import Path

from ..core.contracts import json_fingerprint
from ..core.extraction import ExtractionCandidates
from ..core.models import CoverageGap


class StagingStore:
    """Append-only JSONL for PROPOSED results plus explicit gaps.

    Autonomy defaults to Observe/Suggest: stage logs and persists, Guarded/Policy
    modes are parsed but refuse to auto-publish without human review.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            self._path.write_text("", encoding="utf-8")

    @property
    def path(self) -> Path:
        return self._path

    def stage(self, candidates: ExtractionCandidates, gaps: tuple[CoverageGap, ...] = ()) -> str:
        record = {
            "candidates": candidates.model_dump(mode="json"),
            "gaps": [g.model_dump(mode="json") for g in gaps],
        }
        staged_id = json_fingerprint(record)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"staged_id": staged_id, **record}, sort_keys=True) + "\n")
        return staged_id

    def list(self) -> list[dict]:
        items = []
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                items.append(json.loads(line))
        return items
