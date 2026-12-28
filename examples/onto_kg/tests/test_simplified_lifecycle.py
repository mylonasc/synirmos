"""Exercise the simplified lifecycle example offline; no models or network."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


def _demo_module():
    script = Path(__file__).resolve().parents[1] / "simplified_lifecycle.py"
    spec = spec_from_file_location("simplified_lifecycle", script)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_simplified_lifecycle_is_deterministic(tmp_path):
    demo = _demo_module()
    first = demo.main(tmp_path / "one")
    second = demo.main(tmp_path / "two")
    assert first == second
    assert first["release_fingerprint"]
    assert first["chunk_ids"] and first["quote"] == "Ada holds the artifact."
    assert first["staged_entities"] == 2 and first["staged_relations"] == 1
    assert "onto:held_by" in first["inferred_predicates"]
