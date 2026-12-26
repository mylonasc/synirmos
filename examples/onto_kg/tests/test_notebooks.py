"""Execute shipped plain-Python notebook cells, offline, without a Jupyter extra.

Notebooks run from the repository root with a Jupyter-like ``sys.argv`` so that
path assumptions fail here instead of in a user's kernel.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
NOTEBOOKS = sorted((ROOT / "examples/onto_kg/notebooks").glob("*.ipynb"))


def test_expected_notebooks_exist():
    assert {
        "00_ontology_registry.ipynb",
        "00_quickstart.ipynb",
        "01_ontology_in_graph.ipynb",
        "02_lexical_embeddings.ipynb",
        "03_guided_extraction.ipynb",
        "04_resolution.ipynb",
        "05_dynamic_retrieval.ipynb",
        "06_final_demo.ipynb",
        "07_jere_to_kg.ipynb",
        "08_gliner_extractor.ipynb",
        "09_ontology_induction.ipynb",
        "10_reviewed_identity.ipynb",
        "11_inferred_retrieval.ipynb",
        "12_reviewed_synthesis.ipynb",
        "13_discourse_context.ipynb",
        "14_local_support_lifecycle.ipynb",
        "D0_contracts.ipynb",
        "D1_graph_profiles.ipynb",
        "D2_text_sources.ipynb",
        "D3_context_providers.ipynb",
        "D4_extraction_profiles.ipynb",
        "D5_standalone_and_composed.ipynb",
        "D6_integration.ipynb",
        "custom_parser.ipynb",
    } == {path.name for path in NOTEBOOKS}


@pytest.mark.parametrize("notebook", NOTEBOOKS, ids=lambda path: path.stem)
def test_notebook_code_cells_execute_in_order(notebook):
    code = """
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
sys.argv = ["/venv/bin/ipykernel_launcher.py", "-f", "/tmp/kernel.json"]
notebook = json.loads(path.read_text(encoding="utf-8"))
namespace = {"__name__": "__main__"}
count = 0
for index, cell in enumerate(notebook["cells"], start=1):
    if cell["cell_type"] == "code":
        source = cell["source"]
        if isinstance(source, list):
            source = "".join(source)
        exec(compile(source, f"{path}:cell-{index}", "exec"), namespace)
        count += 1
assert count > 0, "a shipped notebook must exercise code"
print(f"Executed {count} cells: {path.name}")
"""
    subprocess.run(
        [sys.executable, "-c", code, str(notebook)],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        check=True,
        timeout=60,
    )
