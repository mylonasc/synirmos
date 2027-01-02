"""Offline regression test for the S5 corpus linking example."""

from __future__ import annotations

from pathlib import Path

import pytest

from examples.onto_kg import corpus_linking

pytest.importorskip("lancedb")


def test_corpus_linking_example(tmp_path: Path) -> None:
    result = corpus_linking.main(tmp_path)
    assert result["observations"] == 3
    alex_a = next(
        row
        for row in result["suggestions"]
        if row["source"] == "notes/a.md"  # type: ignore[union-attr]
    )
    assert alex_a["top_candidate"] == "Alex Kim"
    assert alex_a["top_source"] == "notes/b.md"
    assert any("co_occurs_with:Apollo" in f for f in alex_a["features"])
