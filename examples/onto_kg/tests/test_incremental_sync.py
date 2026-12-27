"""Example regression: S7 incremental GestaltDB/LanceDB sync and reopen."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.onto_kg.incremental_sync import main  # noqa: E402


def test_incremental_sync_example(tmp_path: Path):
    result = main(tmp_path)
    assert result["initial_mode"] == "full-rebuild"
    assert result["initial_embedded"] == 5
    assert result["incremental_mode"] == "incremental"
    assert result["incremental_reused"] == 4
    assert result["incremental_embedded"] == 1
    assert result["reopened_ready"] is True
    assert "OIDC tokens via Keycloak" in result["top_passage"]
