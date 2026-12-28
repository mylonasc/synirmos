"""Thematic tests for KnowledgeBase/synirmos.governance boundaries, store isolation, and lifecycle recovery."""

from __future__ import annotations

import importlib
import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import synirmos
from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.budgets import BudgetLedger
from synirmos.core.extraction import ReviewDecision
from synirmos.core.graph import ApprovalStatus
from synirmos.core.models import Budgets
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.simple import extract
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.resolution.linking import ExactNameEntityLinker, apply_link_proposals
from synirmos.retrieval.graph_hybrid import GraphHybridIndexer
from synirmos.retrieval.local import _embedder_config, _load_pins, _local_view, resolve_read_point
from synirmos.retrieval.retriever import retrieve
from synirmos.storage.composition import open_graph_store
from synirmos.storage.document import document_profile
from synirmos.storage.hybrid import HybridVectorGraphStore, StaleIndexError
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider

HAS_LANCEDB = importlib.util.find_spec("lancedb") is not None
AT = datetime(2026, 2, 1, tzinfo=UTC)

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


def _employment_ontology() -> Ontology:
    return Ontology.from_dict(
        {
            "entities": ["Organization", "Person", "Service"],
            "relations": {
                "EMPLOYS": {"domain": "Organization", "range": "Person"},
                "DEPENDS_ON": {"domain": "Service", "range": "Service"},
            },
        }
    )


def _alias_extractor(passage, schema, context=None):
    del schema, context
    entities: list[dict] = []
    relations: list[dict] = []
    text = passage.text
    if "John Smith" in text:
        entities.append(
            {
                "key": "person:john-smith",
                "name": "John Smith",
                "label": "Person",
                "aliases": ["JSmith"] if "JSmith" in text else [],
                "quote": "John Smith",
            }
        )
    if "Smith introduced the gateway" in text:
        entities.append(
            {"key": "mention:smith", "name": "Smith", "label": "Person", "quote": "Smith"}
        )
    if "JSmith patched the proxy" in text:
        entities.append(
            {"key": "mention:jsmith", "name": "JSmith", "label": "Person", "quote": "JSmith"}
        )
    if "Gateway depends on Keycloak" in text:
        entities.extend(
            [
                {"key": "svc:gw", "name": "Gateway", "label": "Service", "quote": "Gateway"},
                {"key": "svc:kc", "name": "Keycloak", "label": "Service", "quote": "Keycloak"},
            ]
        )
        relations.append(
            {
                "subject": "svc:gw",
                "predicate": "DEPENDS_ON",
                "object": "svc:kc",
                "quote": "Gateway depends on Keycloak",
            }
        )
    return {"entities": entities, "relations": relations}


def test_top_level_synirmos_retires_governed_exports_and_ergonomics(tmp_path: Path) -> None:
    """Top-level synirmos omits governance/queue boilerplate while exposing concise local ergonomics."""
    for name in ("KnowledgeBase", "Ontology", "Pipeline", "RetrievalContext"):
        assert name in synirmos.__all__
        assert getattr(synirmos, name) is not None

    for name in RETIRED_TOP_LEVEL:
        assert name not in synirmos.__all__
        assert name not in dir(synirmos)
        with pytest.raises(AttributeError):
            getattr(synirmos, name)

    init_mod = importlib.import_module("synirmos")
    for forbidden in ("Synirmos", "WritePolicy", "TrustedAccess", "StagingStore", "SqliteJobQueue"):
        assert not hasattr(init_mod, forbidden)

    ontology = Ontology.from_dict(
        {"entities": ["Service"], "relations": {"CALLS": {"domain": "Service", "range": "Service"}}}
    )
    assert "onto:service" in ontology.schema.allowed_classes
    pipe = Pipeline(
        extractor=lambda p, s, context=None: {"entities": [], "relations": []}, context="hybrid"
    )
    assert pipe.context == "hybrid"

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        report = kb.ingest_text("Gateway calls Keycloak.", key="arch")
        assert report.chunks == 1 and kb.document("arch") is not None


def test_ordinary_kb_creates_no_governance_artifacts(tmp_path: Path) -> None:
    """Ordinary KnowledgeBase workflows create no job queue, staging journal, or release exports."""
    ontology = _employment_ontology()
    embedder = HashEmbeddings(dimension=32) if HAS_LANCEDB else None
    kb_dir = tmp_path / "workspace"

    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        report = kb.ingest_text(
            "Harbor employs Ada.",
            key="staff-note",
            pipeline=Pipeline(extractor=CapitalizedMentionFake(ontology.schema)),
        )
        assert report.chunks == 1 and report.document.approval == ApprovalStatus.PROPOSED
        ctx = kb.retrieve(mode="graph", labels=("Organization",), hops=1)
        assert any(rel.predicate == "EMPLOYS" for rel in ctx.relations)
        if HAS_LANCEDB:
            kb.sync_index()
            assert kb.retrieve("Harbor Ada", mode="hybrid", top_k=2, hops=1).citations

    files = [path for path in kb_dir.rglob("*") if path.is_file()]
    assert files
    assert not [
        path for path in files if path.suffix in {".sqlite", ".sqlite3", ".db", ".jsonl", ".ttl"}
    ]
    assert not [path for path in files if path.name.endswith(".policy.json")]
    assert not any("staging" in path.parts for path in files)


def test_synchronous_extraction_and_linking_without_job_queue() -> None:
    ontology = _employment_ontology()
    result = extract(
        "Harbor employs Ada.", ontology.schema, extractor=CapitalizedMentionFake(ontology.schema)
    )
    assert len(result.entities) == 2 and len(result.relations) == 1
    assert callable(apply_link_proposals) and ExactNameEntityLinker is not None


def test_opt_in_staging_workflow_over_knowledge_base(tmp_path: Path) -> None:
    """Opt-in KnowledgeBase staging isolates unapproved proposals until explicitly applied."""
    kb_dir = tmp_path / "staged-kb"
    timing = RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT)

    with KnowledgeBase.open(kb_dir, run_id="staged-store") as kb:
        from synirmos.processing.ontology.registry import OntologyRegistry

        reg = OntologyRegistry(updated_at=AT)
        reg, _ = reg.register_class(OntologyClass(class_id="onto:org", name="Organization"), at=AT)
        reg, _ = reg.register_class(OntologyClass(class_id="onto:person", name="Person"), at=AT)
        reg, _ = reg.register_property(
            OntologyProperty(
                property_id="onto:employs",
                name="employs",
                domains=("onto:org",),
                ranges=("onto:person",),
                contextualizing=True,
            ),
            at=AT,
        )
        release = kb.publish_ontology(OntologyDocument.from_registry(reg, version="v1"), at=AT)
        doc = kb.ingest_document(
            "note-1",
            "Note 1",
            "Harbor employs Ada.",
            timing=timing,
            approval=ApprovalStatus.APPROVED,
            media_type="text/plain",
        )
        staging = kb.staging(tmp_path / "staging.jsonl", release=release)
        with kb.read_view(as_of=AT, ontology_release=release.activation_id) as before:
            proposal = staging.propose(
                doc, CapitalizedMentionFake(staging.schema), scope=before.scope
            )
            assert not proposal.gaps
            staged_id = staging.stage(proposal)
            # Staged proposals live outside the graph until explicitly applied.
            before_result = retrieve(
                "Harbor",
                before.scope,
                reader=before.reader,
                ontology=GraphOntologyContextProvider(),
            )
            assert not before_result["traversed"]

        receipt = staging.apply(
            staged_id,
            decision=ReviewDecision(
                decision_id="rev:1",
                actor_id="reviewer:1",
                decided_at=AT,
                status=ApprovalStatus.APPROVED,
                rationale="Verified against note.",
            ),
        )
        assert receipt.decision_id == "rev:1"

        with kb.read_view(as_of=AT, ontology_release=release.activation_id) as after:
            approved = retrieve(
                "Harbor",
                after.scope,
                reader=after.reader,
                ontology=GraphOntologyContextProvider(),
            )
            assert approved["status"] == "complete"
            assert any(pred == "onto:employs" for _, pred, _ in approved["traversed"])


def test_incompatible_and_corrupted_stores_refused_without_destructive_upgrade(
    tmp_path: Path,
) -> None:
    """Incompatible unmarked stores, user directories, and corrupt markers fail closed safely."""
    unmarked_dir = tmp_path / "unmarked"
    with open_graph_store(unmarked_dir, profile=document_profile(), run_id="existing"):
        pass

    before_files = sorted(
        (p.relative_to(unmarked_dir).as_posix(), p.stat().st_size)
        for p in unmarked_dir.rglob("*")
        if p.is_file()
    )
    with pytest.raises(ValueError, match="local workspace"):
        with KnowledgeBase.open(unmarked_dir):
            pass
    after_files = sorted(
        (p.relative_to(unmarked_dir).as_posix(), p.stat().st_size)
        for p in unmarked_dir.rglob("*")
        if p.is_file()
    )
    assert before_files == after_files

    user_dir = tmp_path / "user-data"
    user_dir.mkdir()
    sentinel = user_dir / "important.txt"
    sentinel.write_text("do not touch", encoding="utf-8")
    with pytest.raises(ValueError, match="local workspace"):
        with KnowledgeBase.open(user_dir):
            pass
    assert sentinel.read_text(encoding="utf-8") == "do not touch"

    corrupt_dir = tmp_path / "corrupt-kb"
    with KnowledgeBase.open(corrupt_dir) as kb:
        kb.ingest_text("Original content.", key="k1")
    marker = corrupt_dir / ".synirmos-local-v2"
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
        assert kb.sync_index() and kb.index_ready

    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        doc = kb.document("guide")
        assert doc is not None and doc.revision_id == first.document.revision_id and kb.index_ready
        ctx = kb.retrieve("Gateway Keycloak", mode="hybrid", top_k=2)
        assert any(c.quote and "Gateway depends on Keycloak" in c.quote for c in ctx.citations)

    pins_path = kb_dir / "index" / "pins.json"
    pins = json.loads(pins_path.read_text(encoding="utf-8"))
    pins["current"]["ontology_fingerprint"] = "legacy-incompatible-fingerprint"
    pins_path.write_text(json.dumps(pins), encoding="utf-8")

    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        assert not kb.index_ready
        with pytest.raises(StaleIndexError):
            kb.retrieve("Gateway Keycloak", mode="hybrid")
        assert kb.sync_index(force_rebuild=True) and kb.index_ready
        repaired = kb.retrieve("Gateway Keycloak", mode="hybrid", top_k=2)
        assert any(c.quote and "Gateway depends on Keycloak" in c.quote for c in repaired.citations)


@pytest.mark.skipif(not HAS_LANCEDB, reason="rag extra not installed")
def test_local_sync_lifecycle_crash_old_reader_and_withdrawal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end lifecycle: A -> sync -> B(hybrid) -> replace A -> crash -> old reader -> resume."""
    ontology = _employment_ontology()
    embedder = HashEmbeddings(dimension=32)
    kb_dir = tmp_path / "integrated-kb"

    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        first = kb.ingest_text(
            "John Smith uses the alias JSmith.",
            key="maintainers",
            metadata={"project": "Apollo"},
            pipeline=Pipeline(extractor=_alias_extractor, context="structural"),
        )
        kb.ingest_text(
            "Gateway depends on Keycloak.",
            key="arch",
            metadata={"project": "Apollo"},
            pipeline=Pipeline(extractor=_alias_extractor, context="structural"),
        )
        gen_a = kb.sync_index()
        assert gen_a and kb.index_ready

    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        batch_b = kb.ingest_text(
            "Smith introduced the gateway.",
            key="notes",
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=_alias_extractor,
                context="hybrid",
                context_filters={"project": "Apollo"},
            ),
        )
        assert batch_b.effective_context == "hybrid"
        assert any(c.status == "candidate" for c in batch_b.link_candidates)
        gen_b = kb.sync_index()
        assert gen_b != gen_a and kb.index_ready

    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        pin_entry = _load_pins(kb._index_dir)["current"]
        assert pin_entry["generation_id"] == gen_b
        point_b = resolve_read_point(as_of=datetime.fromisoformat(pin_entry["valid_time"])).point
        scope_b = _local_view(kb._graph, point_b, through_commit=pin_entry["commit_horizon"])
        cfg = _embedder_config(embedder, fallback_dimension=32)
        owner = HybridVectorGraphStore(
            kb._graph,
            kb._index_dir,
            GraphHybridIndexer(cfg, LanceDBHybridIndex, embedder),
        )
        with owner.open_candidates(scope_b, gen_b, ledger=BudgetLedger(Budgets())) as old_view:
            replaced = kb.replace_text(
                "John Smith withdrew the previous alias.",
                key="maintainers",
                replacing=first.document.revision_id,
            )
            assert not kb.index_ready
            assert old_view.search("JSmith", kind="chunk", mode="hybrid", top_k=2)

            with pytest.raises(StaleIndexError):
                kb.retrieve("JSmith", mode="hybrid")

            real_embed = embedder.embed_documents
            failed_once = {"hit": False}

            def flaky_embed(texts):
                if not failed_once["hit"]:
                    failed_once["hit"] = True
                    raise RuntimeError("simulated crash during LanceDB sync")
                return real_embed(texts)

            monkeypatch.setattr(embedder, "embed_documents", flaky_embed)
            with pytest.raises(RuntimeError, match="simulated crash"):
                kb.sync_index()
            assert not kb.index_ready
            assert old_view.search("JSmith", kind="chunk", mode="hybrid", top_k=2)

            gen_c = kb.sync_index()
            assert gen_c != gen_b and kb.index_ready

    with KnowledgeBase.open(kb_dir, ontology=ontology, embeddings=embedder) as kb:
        after = kb.retrieve("JSmith", mode="hybrid", top_k=5, hops=1)
        assert not any(c.quote and "JSmith" in c.quote for c in after.citations)
        assert not any("JSmith" in str(ent.properties.get("aliases", "")) for ent in after.entities)

        followup = kb.ingest_text(
            "JSmith patched the proxy.",
            key="followup",
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=_alias_extractor,
                context="hybrid",
                context_filters={"project": "Apollo"},
            ),
        )
        assert followup.effective_context == "hybrid"
        assert not any(
            c.status in {"candidate", "reused_exact_id"}
            and any(m.name == "John Smith" for m in c.candidates)
            for c in followup.link_candidates
        )

        kb.sync_index()
        replay = kb.replace_text(
            "John Smith withdrew the previous alias.",
            key="maintainers",
            replacing=first.document.revision_id,
        )
        assert replay.document.revision_id == replaced.document.revision_id
        kb.sync_index()
        assert kb.last_sync is not None and kb.last_sync.embedded_items == 0

        historical = kb.document("maintainers", at=first.document.observed_at)
        assert historical is not None and historical.revision_id == first.document.revision_id
