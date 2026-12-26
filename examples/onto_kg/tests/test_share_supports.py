"""Example regression: shared supports survive one withdrawal and retire with the last."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.onto_kg.share_supports import run  # noqa: E402


def test_shared_fact_keeps_one_row_until_its_last_support_withdraws(tmp_path):
    supported, shared, reinforced, retired = run(tmp_path / "graph")
    assert supported == 3
    assert (shared, reinforced, retired) == (2, 1, 0)
