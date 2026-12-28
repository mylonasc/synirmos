"""Example regression: multi-language version-addressed repo indexing."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.onto_kg.multilang_repository import main  # noqa: E402


def test_multilang_repository_example(tmp_path: Path):
    result = main(tmp_path)
    assert result["c2_symbols"] == [{"name": "Gateway", "language": "python"}]
    assert result["languages"] == ["python", "typescript"]
    assert result["markdown_sections"] == [{"heading": "Architecture"}]
    assert result["commit_author"] == "Ada"
