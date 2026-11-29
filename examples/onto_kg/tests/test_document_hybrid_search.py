"""Run the public document example from outside the repository root."""

import subprocess
import sys
from pathlib import Path

import pytest


def test_wikipedia_document_to_hybrid_search(tmp_path):
    pytest.importorskip("lancedb")  # the example also runs in the extras-enabled quality matrix
    script = Path(__file__).resolve().parents[1] / "document_hybrid_search.py"
    run = subprocess.run(
        [sys.executable, str(script)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert "Ingested Wikipedia revision 1388271822: 6 chunks" in run.stdout
    assert "Chunk hit:" in run.stdout
    assert "Relation hit: demo:enables" in run.stdout
    assert "Evidence: Wikipedia revision 1388271822, bytes [0:86]" in run.stdout
