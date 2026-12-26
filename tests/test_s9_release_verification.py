"""S9 release verification: retired exports, safe store refusal, and ergonomics checks."""

from __future__ import annotations

import importlib
import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import synirmos
from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos import governance as gov
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.storage.hybrid import StaleIndexError

HAS_LANCEDB = importlib.util.find_spec("lancedb") is not None
AT = datetime(2026, 3, 1, tzinfo=UTC)

RETIRED_TOP_LEVEL = (
    "IngestedDocument",
    "KnowledgePublisher",
    "KnowledgeStore",
    "OntologyGateway",
    "PublicationTrace",
    "PublishedRelease",
    "Session",
    "Synirmos",
    "TrustedAccess",
    "ValidatedProposal",
)


def test_top_level_synirmos_retires_governed_exports() -> None:
    """Governed facade names are retired from top-level synirmos and live in synirmos.governance."""
    for name in ("KnowledgeBase", "Ontology", "Pipeline", "RetrievalContext"):
        assert name in synirmos.__all__
        assert getattr(synirmos, name) is not None

    for name in RETIRED_TOP_LEVEL:
        assert name not in synirmos.__all__
        assert name not in dir(synirmos)
        with pytest.raises(AttributeError):
            getattr(synirmos, name)
        assert getattr(gov, name) is not None


def test_incompatible_and_corrupted_stores_refused_without_destructive_upgrade(
    tmp_path: Path,
) -> None:
    """Incompatible governed stores, user directories, and corrupt markers fail closed safely."""
    # 1. Existing governed store is refused by KnowledgeBase.open and remains intact.
    governed_dir = tmp_path / "governed"
    source = "documents:existing"
    collections = gov.KnowledgeStore.collections_for(source)
    policy = gov.WritePolicy(
        principal_id="owner",
        authorization_fingerprint=json_fingerprint("owner-write"),
        source_instances=("ontology:releases", source),
        collection_ids=collections,
        approvals=(ApprovalStatus.APPROVED,),
    )
    with gov.Synirmos.open(governed_dir, run_id="existing") as kg:
        kg.ingest_text(
            "existing-note",
            "Existing",
            "Existing governed data.",
            source_instance=source,
            policy=policy,
            timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
            approval=ApprovalStatus.APPROVED,
        )

    before_files = sorted(
        (p.relative_to(governed_dir).as_posix(), p.stat().st_size)
        for p in governed_dir.rglob("*")
        if p.is_file()
    )
    with pytest.raises(ValueError, match="local workspace"):
        with KnowledgeBase.open(governed_dir):
            pass
    after_files = sorted(
        (p.relative_to(governed_dir).as_posix(), p.stat().st_size)
        for p in governed_dir.rglob("*")
        if p.is_file()
    )
    assert before_files == after_files
    # Governed store still opens cleanly afterward.
    with gov.Synirmos.open(governed_dir) as reopened_gov:
        assert reopened_gov is not None

    # 2. Arbitrary non-empty user directory is refused untouched.
    user_dir = tmp_path / "user-data"
    user_dir.mkdir()
    sentinel = user_dir / "important.txt"
    sentinel.write_text("do not touch", encoding="utf-8")
    with pytest.raises(ValueError, match="local workspace"):
        with KnowledgeBase.open(user_dir):
            pass
    assert sentinel.read_text(encoding="utf-8") == "do not touch"

    # 3. Corrupted local workspace marker fails closed without overwriting.
    corrupt_dir = tmp_path / "corrupt-kb"
    with KnowledgeBase.open(corrupt_dir) as kb:
        kb.ingest_text("Original content.", key="k1")
    marker = corrupt_dir / ".synirmos-local-v1"
    marker.write_text("0" * 32, encoding="ascii")
    with pytest.raises(ValueError, match="local workspace"):
        with KnowledgeBase.open(corrupt_dir):
            pass
    assert marker.read_text(encoding="ascii") == "0" * 32


@pytest.mark.skipif(not HAS_LANCEDB, reason="rag extra not installed")
def test_existing_local_workspace_reopens_and_mismatched_index_fails_closed(
    tmp_path: Path,
) -> None:
    """Reopening preserves data/readiness; incompatible index pins require explicit rebuild."""
    ontology = Ontology.from_dict(
        {
            "entities": ["Service"],
            "relations": {"DEPENDS_ON": {"domain": "Service", "range": "Service"}},
        }
    )
    embedder = HashEmbeddings(dimension=32)
    kb_dir = tmp_path / "local-kb"

    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        first = kb.ingest_text("Gateway depends on Keycloak.", key="guide")
        gen1 = kb.sync_index()
        assert gen1 and kb.index_ready

    # Clean reopen preserves document and index readiness without rebuilding.
    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        doc = kb.document("guide")
        assert doc is not None and doc.revision_id == first.document.revision_id
        assert kb.index_ready
        ctx = kb.retrieve("Gateway Keycloak", mode="hybrid", top_k=2)
        assert any(c.quote and "Gateway depends on Keycloak" in c.quote for c in ctx.citations)

    # Simulate an older/mismatched ontology or index pin on disk -> reader fails closed.
    pins_path = kb_dir / "index" / "pins.json"
    pins = json.loads(pins_path.read_text(encoding="utf-8"))
    pins["current"]["ontology_fingerprint"] = "legacy-incompatible-fingerprint"
    pins_path.write_text(json.dumps(pins), encoding="utf-8")

    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        assert not kb.index_ready
        with pytest.raises(StaleIndexError):
            kb.retrieve("Gateway Keycloak", mode="hybrid")
        # Explicit force_rebuild repairs cleanly from authoritative GestaltDB graph.
        rebuilt = kb.sync_index(force_rebuild=True)
        assert rebuilt and kb.index_ready
        repaired = kb.retrieve("Gateway Keycloak", mode="hybrid", top_k=2)
        assert any(c.quote and "Gateway depends on Keycloak" in c.quote for c in repaired.citations)


def test_ordinary_api_ergonomics_and_zero_governance_boilerplate(tmp_path: Path) -> None:
    """Verify S9B targets: <=3 lines ontology, <=10 ingest/retrieve, 1 context option, 0 gov objects."""
    # <= 3 lines to define an ontology
    ontology = Ontology.from_dict(
        {"entities": ["Service"], "relations": {"CALLS": {"domain": "Service", "range": "Service"}}}
    )
    assert "onto:service" in ontology.schema.allowed_classes

    # Single option for context reuse + zero governance objects
    pipe = Pipeline(
        extractor=lambda p, s, context=None: {"entities": [], "relations": []}, context="hybrid"
    )
    assert pipe.context == "hybrid"

    # <= 10 lines for local open + ingest + retrieve (graph mode)
    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        report = kb.ingest_text("Gateway calls Keycloak.", key="arch")
        assert report.chunks == 1
        assert kb.document("arch") is not None

    # Verify canonical ordinary API has no governance imports in top-level __init__
    init_mod = importlib.import_module("synirmos")
    for forbidden in ("Synirmos", "WritePolicy", "TrustedAccess", "StagingStore", "SqliteJobQueue"):
        assert not hasattr(init_mod, forbidden)
