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
from datetime import UTC, datetime
from importlib.metadata import version
from importlib.util import find_spec
import synirmos
from synirmos import Ontology, load_config
from synirmos.core.models import RuntimeConfig
from synirmos.core.contracts import ArtifactSpec, SourceKey, json_fingerprint
from synirmos.core.documents import ContentReference, DocumentRevision, TextDocument
from synirmos.core.ports.documents import ContentReader, DocumentSource
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.core.graph import (
    EntityWrite, GraphProfile, GraphWriteBatch, Properties, ScopeGrant,
    VersionIntent, Visibility, WriteContext,
)
from synirmos.core.context import ContextResult, ExposureSet
from synirmos.core.extraction import ExtractionOperation
from synirmos.core.ports.knowledge import ReadSession
from synirmos.core.ports.extraction import Extractor
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.write_policy import WritePolicy
from synirmos.sources.git import GitHistory
from synirmos.sources.text_document import capture_text
from synirmos.parsing.chunking import LangChainChunker
assert version("synirmos") == EXPECTED_VERSION
assert "site-packages" in synirmos.__file__
assert find_spec("repo_history") is None
ontology = Ontology.from_dict({
    "entities": ["Person", "Organization"],
    "relations": {"worksFor": {"domain": "Person", "range": "Organization"}},
})
ontology.schema.check_predicate("onto:works_for", "onto:person", "onto:organization")
assert ontology.compiled is ontology.compiled
assert ontology.vocabulary.relation_labels() == {"onto:works_for": "works for"}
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
    mapping = ArtifactSpec(
        implementation="wheel:mapper", implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )
    profile = GraphProfile(
        profile_id="wheel:profile", version="1", mapping=mapping,
        identity_version="wheel-v1", labels=("Document",),
    )
    policy = WritePolicy(
        principal_id="wheel:application", authorization_fingerprint=json_fingerprint({}),
        source_instances=("wheel:smoke",), collection_ids=("wheel:collection",),
    )
    now = datetime(2026, 11, 28, tzinfo=UTC)
    captured = capture_text("Installed standalone text", document=document,
        timing=RevisionTiming(valid=ValidInterval(start=now), observed_at=now, info_horizon=now))
    chunk = next(LangChainChunker().chunk(captured.revision, captured.data))
    assert chunk.span.extract(captured.data) == captured.data
    assert find_spec("synirmos.storage.graph") is None
    write = EntityWrite(
        entity_id=document.document_id, labels=("Document",),
        properties=Properties({"title": "Installed neutral batch"}),
        visibility=Visibility(
            source_instance="wheel:smoke", collection_ids=("wheel:collection",),
            timing=RevisionTiming(valid=ValidInterval(start=now), observed_at=now, info_horizon=now),
        ),
        intent=VersionIntent(version_key="wheel:document-v1"),
    )
    context = WriteContext(
        run_id="wheel", operation_id="wheel:operation", mapping=profile.mapping,
        profile_fingerprint=profile.fingerprint,
    )
    batch = GraphWriteBatch(context=context, entities=(write,))
    writer = store.writer(profile=profile, policy=policy)
    assert writer.write(batch) == writer.write(batch)
    assert store.label_counts(("Document",)) == {"Document": 1}
assert store.is_closed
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
