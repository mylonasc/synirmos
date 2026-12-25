"""Example regression: S5 metadata filters and bounded ontology reasoning."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.onto_kg.filtered_reasoning import main  # noqa: E402


def test_filtered_reasoning_example(tmp_path: Path):
    result = main(tmp_path)
    assert result["status"] == "complete"
    assert ("property_chain", "REACHES_PROTOCOL") in result["inferences"]
    assert ("inverse", "DEPENDED_ON_BY") in result["inferences"]
    assert "## Inferences" in result["markdown"]
