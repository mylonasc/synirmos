"""The example resumes graph publication from bounded frozen captures, not live re-reads."""

import json
import runpy
from datetime import UTC, datetime
from pathlib import Path

import pytest

API = runpy.run_path(str(Path(__file__).resolve().parents[1] / "evaluate.py"))


def test_capture_identity_integrity_bounds_and_non_overwrite(tmp_path):
    path = tmp_path / "capture.json"
    identity = "fixture:identity"
    API["save_graph_capture"](
        path,
        identity=identity,
        captured_at=datetime(2026, 11, 28, tzinfo=UTC),
        payload={"branch": "frozen-tip"},
    )
    assert API["load_graph_capture"](path, identity=identity)["payload"] == {"branch": "frozen-tip"}
    with pytest.raises(FileExistsError):
        API["save_graph_capture"](
            path, identity=identity, captured_at=datetime.now(UTC), payload={}
        )
    with pytest.raises(ValueError, match="mismatch"):
        API["load_graph_capture"](path, identity="wrong")
    original = path.read_bytes()
    content = json.loads(original)
    content["payload"]["branch"] = "changed-tip"
    path.write_text(json.dumps(content))
    with pytest.raises(ValueError, match="mismatch"):
        API["load_graph_capture"](path, identity=identity)
    with pytest.raises(ValueError, match="Missing"):
        API["load_graph_capture"](tmp_path / "missing", identity=identity)


def test_capture_rejects_oversized_and_malformed_inputs(tmp_path):
    path = tmp_path / "capture.json"
    path.write_text("[]")
    with pytest.raises(ValueError, match="object"):
        API["load_graph_capture"](path, identity="fixture")
    path.write_bytes(b"x" * (API["GRAPH_CAPTURE_LIMIT"] + 1))
    with pytest.raises(ValueError, match="16 MiB"):
        API["load_graph_capture"](path, identity="fixture")
    with pytest.raises(ValueError, match="16 MiB"):
        API["save_graph_capture"](
            tmp_path / "oversize.json",
            identity="fixture",
            captured_at=datetime.now(UTC),
            payload={"large": "x" * API["GRAPH_CAPTURE_LIMIT"]},
        )
