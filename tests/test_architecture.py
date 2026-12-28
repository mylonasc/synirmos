"""Guard the package boundaries and compatibility of the modular layout."""

import ast
import importlib
import os
import subprocess
import sys
from importlib.util import resolve_name
from pathlib import Path

import pytest

from scripts.metrics import measure

MODULES = {
    "analysis": "core",
    "budgets": "core",
    "config": "core",
    "documents": "core",
    "events": "core",
    "graph": "core",
    "ids": "core",
    "models": "core",
    "paging": "core",
    "parsing": "core",
    "primitives": "core",
    "temporal": "core",
    "context": "core",
    "limits": "core",
    "extraction": "core",
    "ports.documents": "core",
    "ports.graph": "core",
    "ports.knowledge": "core",
    "ports.extraction": "core",
    "git": "sources",
    "text_document": "sources",
    "chunking": "parsing",
    "enrichment": "parsing",
    "markdown": "parsing",
    "python": "parsing",
    "registry": "parsing",
    "structural": "parsing",
    "text": "parsing",
    "typescript": "parsing",
    "providers": "context",
    "fakes": "extraction",
    "prior_context": "extraction",
    "subjects": "extraction",
    "schema": "extraction",
    "simple": "extraction",
    "validation": "extraction",
    "linking": "processing",
    "document": "storage",
    "mappings.document": "storage",
    "mappings.enrichment": "storage",
    "evidence": "storage",
    "index_sync": "storage",
    "mappings.evidence": "storage",
    "readers": "storage",
    "backends.gestaltdb": "storage",
    "ontology": "storage",
    "mappings.ontology": "storage",
    "compiler": "processing.ontology",
    "native": "processing.ontology",
    "ontology.context": "processing",
    "artifacts": "processing.ontology",
    "store": "staging",
    "map": "resolution",
    "resolved": "storage.mappings",
    "common": "retrieval",
    "filters": "retrieval",
    "local": "retrieval",
    "reasoning": "retrieval",
    "retriever": "retrieval",
    "hash": "embeddings",
    "index": "embeddings",
    "amendments": "runtime",
    "publication": "runtime",
}
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(("module", "package"), MODULES.items())
def test_domain_modules_use_the_synirmos_namespace(module, package):
    name = f"synirmos.{package}.{module}"
    assert importlib.import_module(name).__name__ == name


def test_library_has_no_example_paths_or_repository_defaults():
    for path in (ROOT / "src/synirmos").rglob("*.py"):
        source = path.read_text()
        assert "tf_gnns" not in source, path
        assert "/tmp/opencode" not in source, path
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = (
                    [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else [alias.name for alias in node.names]
                )
                assert not any(name.startswith("examples") for name in names), path


def _assert_core_imports(source: str, package: str) -> None:
    forbidden = {
        "gestaltdb",
        "pygit2",
        "httpx",
        "markdown_it",
        "sklearn",
        "langchain",
        "langchain_core",
        "langchain_community",
        "langchain_text_splitters",
    }
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = [resolve_name("." * node.level + module, package) if node.level else module]
        elif isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        else:
            continue
        for name in names:
            assert name.split(".")[0] not in forbidden, name
            if name == "synirmos" or name.startswith("synirmos."):
                assert name == "synirmos.core" or name.startswith("synirmos.core."), name


def test_core_does_not_import_outer_layers():
    for path in (ROOT / "src/synirmos/core").rglob("*.py"):
        package = ".".join(path.parent.relative_to(ROOT / "src").parts)
        _assert_core_imports(path.read_text(), package)


def test_processing_does_not_construct_concrete_storage_writes():
    for path in (ROOT / "src/synirmos/processing").rglob("*.py"):
        package = ".".join(path.parent.relative_to(ROOT / "src").parts)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                names = [resolve_name("." * node.level + module, package) if node.level else module]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            assert not any(name.startswith("synirmos.storage") for name in names), path


@pytest.mark.parametrize(
    "source",
    [
        "from ...storage import graph",
        "import synirmos.sources.git",
        "from langchain_core.documents import Document",
        "import gestaltdb",
        "from synirmos import load_config",
    ],
)
def test_recursive_core_boundary_rejects_relative_and_absolute_escapes(source):
    with pytest.raises(AssertionError):
        _assert_core_imports(source, "synirmos.core.ports")


def test_document_contract_imports_do_not_load_implementation_dependencies(tmp_path):
    code = """
import sys
import synirmos.core.contracts
import synirmos.core.documents
import synirmos.core.temporal
import synirmos.core.graph
import synirmos.core.limits
import synirmos.core.ports.documents
import synirmos.core.ports.graph
import synirmos.core.context
import synirmos.core.extraction
import synirmos.core.ports.knowledge
import synirmos.core.ports.extraction
for name in sys.modules:
    assert not name.startswith((
        'gestaltdb', 'pygit2', 'langchain', 'synirmos.storage', 'synirmos.sources',
        'synirmos.processing',
    )), name
"""
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        check=True,
    )


def test_local_workflow_does_not_load_governance_implementations(tmp_path):
    code = """
import sys
from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.graph import ApprovalStatus
from synirmos.extraction.fakes import CapitalizedMentionFake

ontology = Ontology.from_dict({'entities': ['Component']})
with KnowledgeBase.open('kb', ontology=ontology) as kb:
    report = kb.ingest_text('Gateway', key='note', pipeline=Pipeline(
        extractor=CapitalizedMentionFake(ontology.schema), context='structural',
    ))
    assert kb.document('note') == report.document
    assert report.document.approval == ApprovalStatus.PROPOSED
    assert kb.retrieve(mode='graph', labels=('Component',)).citations
    kb.replace_text('Proxy', key='note', replacing=report.document.revision_id)

for name in sys.modules:
    assert not name.startswith((
        'synirmos.facade', 'synirmos.governance', 'synirmos.staging', 'synirmos.runtime',
        'synirmos.storage.write_policy', 'synirmos.storage.mappings.ontology_bundle',
        'synirmos.storage.mappings.equality', 'synirmos.storage.identity_resolution',
        'synirmos.resolution.map',
    )), name
"""
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        check=True,
    )


def test_implementations_use_domain_packages_not_flat_aliases():
    aliases = {f"synirmos.{module}" for module in MODULES}
    source_root = ROOT / "src"
    package_root = source_root / "synirmos"
    for path in package_root.rglob("*.py"):
        if path.parent == package_root:
            continue
        package = ".".join(path.parent.relative_to(source_root).parts)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if node.level:
                    module = resolve_name("." * node.level + module, package)
                targets = {module, *(f"{module}.{alias.name}" for alias in node.names)}
            elif isinstance(node, ast.Import):
                targets = {alias.name for alias in node.names}
            else:
                continue
            assert not targets & aliases, path


def test_agent_model_factory_has_a_single_shared_owner():
    owners = []
    for path in (ROOT / "src/synirmos").rglob("*.py"):
        package = ".".join(path.parent.relative_to(ROOT / "src").parts)
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.FunctionDef) or node.name != "build_chat_model":
                continue
            first = node.args.args[0] if node.args.args else None
            annotation = ast.unparse(first.annotation) if first and first.annotation else ""
            if annotation.endswith("LLMSettings"):
                owners.append((path.relative_to(ROOT).as_posix(), package))
    assert owners == [("src/synirmos/processing/agentic/models.py", "synirmos.processing.agentic")]


def test_agent_model_factory_is_importable():
    assert importlib.import_module("synirmos.processing.agentic").build_chat_model is not None


def test_reasoning_helpers_and_adapters_do_not_import_session():
    storage = Path(__file__).parents[1] / "src/synirmos/storage"
    for module in (
        "range_reasoning",
        "signed_reasoning",
        "epistemic_reasoning",
        "identity_resolution",
        "positive_projection",
        "reasoning_support",
    ):
        tree = ast.parse((storage / f"{module}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                assert "point_reasoning" not in ast.unparse(node), module


def test_metrics_count_methods_once(tmp_path):
    module = tmp_path / "src/synirmos/core/example.py"
    module.parent.mkdir(parents=True)
    module.write_text("def top():\n    pass\nclass A:\n    def method(self):\n        pass\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_example.py").write_text("def test_ok():\n    assert True\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/NOTE.md").write_text("# Note\n\nBody.\n")
    report = measure(tmp_path)
    assert report["summary"]["functions"] == 2
    assert report["summary"]["maximum_complexity"] == 1
    assert report["summary"]["physical_source_lines"] == 5
    assert report["summary"]["test_lines"] == 2
    assert report["summary"]["docs_markdown_lines"] == 3


def test_metrics_include_nested_integrations(tmp_path):
    module = tmp_path / "src/synirmos/platform_integrations/example/normalizer.py"
    module.parent.mkdir(parents=True)
    module.write_text("def normalize():\n    return ()\n")
    report = measure(tmp_path)
    assert report["summary"]["functions"] == 1
    assert str(module.relative_to(tmp_path)) in report["modules"]


def test_project_name_matches_the_default_uv_module_layout():
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert project["project"]["name"] == "synirmos"
    assert project["build-system"]["build-backend"] == "uv_build"
    assert "module-name" not in project.get("tool", {}).get("uv", {}).get("build-backend", {})
    assert (ROOT / "src/synirmos/__init__.py").is_file()
    assert not (ROOT / "src/repo_history").exists()


def test_top_level_package_lazily_exports_ordinary_api_and_retires_governance(tmp_path):
    code = """
import sys
import synirmos
for name in sys.modules:
    assert not name.startswith((
        'gestaltdb', 'lancedb', 'pyarrow', 'pygit2', 'langchain',
        'synirmos.storage', 'synirmos.facade', 'synirmos.governance',
        'synirmos.staging', 'synirmos.runtime',
    )), name
assert {'KnowledgeBase', 'Ontology', 'Pipeline', 'RetrievalContext'} <= set(synirmos.__all__)
assert 'Synirmos' not in synirmos.__all__
assert 'TrustedAccess' not in dir(synirmos)
from synirmos.governance import (
    KnowledgeStore,
    OntologyGateway,
    PublishedRelease,
    Session,
    Synirmos,
    TrustedAccess,
)
from synirmos.facade import Synirmos as FacadeSynirmos
assert Synirmos is FacadeSynirmos
assert all(
    cls is not None
    for cls in (KnowledgeStore, OntologyGateway, PublishedRelease, Session, TrustedAccess)
)
"""
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        check=True,
    )
    with pytest.raises(AttributeError):
        _ = importlib.import_module("synirmos").Synirmos
    with pytest.raises(AttributeError):
        _ = importlib.import_module("synirmos").NoSuchExport
    report = measure(ROOT)
    assert "src/synirmos/resolution/map.py" in report["modules"]


def test_ordinary_workspace_and_governance_queue_have_clean_import_boundaries(tmp_path):
    ordinary_code = """
import sys
from synirmos import KnowledgeBase, Ontology, Pipeline, RetrievalContext
from synirmos.enrichment import parse_enriched
for name in sys.modules:
    assert not name.startswith((
        'lancedb', 'pyarrow', 'synirmos.governance', 'synirmos.staging',
        'synirmos.runtime.jobs', 'synirmos.runtime.job_worker',
        'synirmos.runtime.extraction_jobs',
    )), name
assert all(obj is not None for obj in (KnowledgeBase, Ontology, Pipeline, RetrievalContext, parse_enriched))
"""
    queue_code = """
import sys
from synirmos.governance import JobDispatcher, SqliteJobQueue, TaskSpec
for name in sys.modules:
    assert not name.startswith(('gestaltdb', 'lancedb', 'pyarrow', 'synirmos.facade')), name
assert all(obj is not None for obj in (JobDispatcher, SqliteJobQueue, TaskSpec))
"""
    for script in (ordinary_code, queue_code):
        subprocess.run(
            [sys.executable, "-c", script],
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            check=True,
        )


def test_storage_does_not_import_context_providers():
    for path in (ROOT / "src/synirmos/storage").rglob("*.py"):
        package = ".".join(path.parent.relative_to(ROOT / "src").parts)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                names = [resolve_name("." * node.level + module, package) if node.level else module]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            assert not any(
                name == "synirmos.context" or name.startswith("synirmos.context.") for name in names
            ), path


def test_runtime_and_retrieval_avoid_cross_module_private_imports_and_reader_store():
    for subdir in ("runtime", "retrieval"):
        for path in (ROOT / "src/synirmos" / subdir).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        assert not alias.name.startswith("_"), (path, alias.name)
                if isinstance(node, ast.Attribute) and node.attr == "_store":
                    assert not (isinstance(node.value, ast.Name) and node.value.id == "reader"), (
                        path
                    )
    facade_tree = ast.parse((ROOT / "src/synirmos/facade.py").read_text(encoding="utf-8"))
    for node in ast.walk(facade_tree):
        if isinstance(node, ast.Attribute) and node.attr == "_store":
            assert not (isinstance(node.value, ast.Name) and node.value.id == "reader")


def test_neutral_core_contracts_do_not_import_legacy_repository_models():
    neutral_modules = (
        "attributes.py",
        "context.py",
        "contracts.py",
        "documents.py",
        "extraction.py",
        "graph.py",
        "limits.py",
        "paging.py",
        "parsing.py",
        "primitives.py",
        "reasoning.py",
        "supports.py",
        "synthesis.py",
        "temporal.py",
    )
    for filename in neutral_modules:
        path = ROOT / "src/synirmos/core" / filename
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                resolved = (
                    resolve_name("." * node.level + module, "synirmos.core")
                    if node.level
                    else module
                )
                assert resolved != "synirmos.core.models", path
