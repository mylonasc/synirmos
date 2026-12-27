"""Example regression: S6 context-assisted ingestion and conservative linking."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.onto_kg.context_ingestion import main  # noqa: E402


def test_context_ingestion_example(tmp_path: Path):
    result = main(tmp_path)
    assert result["first_effective_context"] == "empty"
    assert result["second_effective_context"] == "hybrid"
    assert result["exposure_fingerprint"] is not None
    smith = next(item for item in result["link_candidates"] if item["mention"] == "Smith")
    assert smith["status"] == "candidate"
    assert smith["candidates"][0][0] == "John Smith"
    assert "surname_token_match" in smith["candidates"][0][2]
