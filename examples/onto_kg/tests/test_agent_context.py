"""Example regression: S4 unified hybrid and graph agent context retrieval."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.onto_kg.agent_context import main  # noqa: E402


def test_agent_context_example(tmp_path: Path):
    output = main(tmp_path)
    payload = json.loads(output["json"])
    assert payload["status"] == "complete"
    assert payload["mode"] == "hybrid"
    assert payload["diagnostics"]["embed_calls"] == 1
    assert any(r["predicate"] == "DEPENDS_ON" for r in payload["relations"])
    assert payload["citations"]
    assert "## Citations" in output["markdown"]
    assert "DEPENDS_ON" in output["graph_markdown"]
