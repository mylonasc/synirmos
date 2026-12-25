"""Example regression: S3 ontology-guided extraction pipeline in one graph."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.onto_kg.extract_pipeline import main  # noqa: E402


def test_extract_pipeline_example(tmp_path: Path):
    result = main(tmp_path)
    assert result["mixed_code_semantic"] == [
        {"cls": "Gateway", "service": "Gateway", "dependency": "Keycloak"}
    ]
    assert result["people"] == [{"person": "Ada", "org": "Acme"}]
