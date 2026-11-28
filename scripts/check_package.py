"""Smoke-test an installed wheel outside the source tree, without examples."""

import os
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    version = project["version"]
    wheel = ROOT / f"dist/synirmos-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as archive:
        assert not any("examples/" in name or "tf_gnns" in name for name in archive.namelist())
        assert not any(name.startswith("repo_history/") for name in archive.namelist())
    with tarfile.open(ROOT / f"dist/synirmos-{version}.tar.gz") as archive:
        assert not any("/examples/" in name or "tf_gnns" in name for name in archive.getnames())
        assert f"synirmos-{version}/CHANGELOG.md" in archive.getnames()
    code = '''
from pathlib import Path
from importlib.metadata import version
from importlib.util import find_spec
import synirmos
from synirmos import load_config
from synirmos.core.models import RuntimeConfig
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import ContentReference, DocumentRevision, TextDocument
from synirmos.core.ports.documents import ContentReader, DocumentSource
from synirmos.core.temporal import ReadPoint
from synirmos.core.graph import Properties, ScopeGrant
from synirmos.core.context import ContextResult, ExposureSet
from synirmos.core.extraction import ExtractionOperation
from synirmos.core.ports.knowledge import ReadSession
from synirmos.core.ports.extraction import Extractor
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.graph import GraphSink
from synirmos.storage.records import EntityWrite
from synirmos.sources.git import GitHistory
assert version("synirmos") == EXPECTED_VERSION
assert "site-packages" in synirmos.__file__
assert find_spec("repo_history") is None
document = TextDocument(key=SourceKey(source_instance="wheel:smoke", native_key="text"))
assert document.document_id.startswith("document:")
content = ContentReference.from_bytes(b"installed wheel")
ContentReference.model_validate_json(content.model_dump_json()).verify(b"installed wheel")
properties = Properties({"nested": {"values": [1, True, None]}})
assert Properties.model_validate_json(properties.model_dump_json()) == properties
properties.to_dict()["nested"]["values"].append("changed copy")
assert len(properties.to_dict()["nested"]["values"]) == 3
from synirmos.core.models import GraphSettings
with GestaltGraphStore.create(
    GraphSettings(path="documents"), run_id="wheel", node_indexes=("title",)
) as store:
    store.prepare_reads()
    assert store.label_counts(("Document",)) == {"Document": 0}
assert store.is_closed
from synirmos.storage.graph import EntityWrite as CompatibilityEntityWrite
assert CompatibilityEntityWrite is EntityWrite
assert GraphSink.__module__ == "synirmos.storage.graph"
assert all(value.__module__.startswith("synirmos.core.") for value in (
    DocumentRevision, ContentReader, DocumentSource, ReadPoint, ScopeGrant,
    ContextResult, ExposureSet, ExtractionOperation, ReadSession, Extractor,
))
config = Path("repository.toml")
config.write_text("""[repository]
owner = "acme"
name = "project"
url = "https://github.com/acme/project"
anchor = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
[repository.window]
start = "2026-01-01T00:00:00Z"
end = "2026-01-02T00:00:00Z"
""")
assert isinstance(load_config(config), RuntimeConfig)
assert load_config(config).repository.full_name == "acme/project"
print("Installed-wheel smoke test passed without source checkout or examples.")
'''
    code = code.replace("EXPECTED_VERSION", repr(version))
    environ = os.environ.copy()
    environ.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory(prefix="synirmos-wheel-") as directory:
        subprocess.run(
            [
                "uv",
                "run",
                "--isolated",
                "--no-project",
                "--python",
                sys.executable,
                "--with",
                str(wheel),
                "python",
                "-c",
                code,
            ],
            cwd=directory,
            env=environ,
            check=True,
        )


if __name__ == "__main__":
    main()
