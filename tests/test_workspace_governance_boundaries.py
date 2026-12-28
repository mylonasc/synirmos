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
from synirmos import governance as gov
from synirmos.core.budgets import BudgetLedger
from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus
from synirmos.core.models import Budgets
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.simple import extract
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.resolution.linking import ExactNameEntityLinker, apply_link_proposals
from synirmos.retrieval.graph_hybrid import GraphHybridIndexer
from synirmos.retrieval.local import _embedder_config, _load_pins, _local_scope, resolve_read_point
from synirmos.storage.hybrid import HybridVectorGraphStore, StaleIndexError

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
        assert getattr(gov, name) is not None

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


def test_governance_namespace_isolated_from_local_workspace(tmp_path: Path) -> None:
    """synirmos.governance exposes explicit governed & queue APIs and isolates store formats."""
    assert {"Synirmos", "SqliteJobQueue", "JobDispatcher", "StagingStore"} <= set(dir(gov))
    with pytest.raises(AttributeError):
        _ = gov.NoSuchGovernanceExport

    governed_dir = tmp_path / "governed-store"
    source = "documents:governed"
    collections = gov.KnowledgeStore.collections_for(source, include_resolved=True)
    policy = gov.WritePolicy(
        principal_id="gov-writer",
        authorization_fingerprint=json_fingerprint("gov-write"),
        source_instances=("ontology:releases", source, "resolution:canonical"),
        collection_ids=collections,
        approvals=(ApprovalStatus.APPROVED,),
    )
    access = gov.TrustedAccess(
        principal_id="gov-reader",
        authorization_fingerprint=json_fingerprint("gov-read"),
        source_instances=("ontology:releases", source, "resolution:canonical"),
        collection_ids=collections,
    )
    point = ReadPoint(valid_time=AT, info_horizon=AT)
    timing = RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT)

    with gov.Synirmos.open(governed_dir, run_id="gov-store") as kg:
        reg = kg.ontologies.blank(at=AT)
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
        release = kg.ontologies.publish(
            OntologyDocument.from_registry(reg, version="v1"), at=AT, policy=policy
        )
        doc = kg.ingest_document(
            "note-1",
            "Note 1",
            "Harbor employs Ada.",
            source_instance=source,
            policy=policy,
            timing=timing,
            approval=ApprovalStatus.APPROVED,
            media_type="text/plain",
        )
        publisher = kg.publisher(
            ontology=release, policy=policy, staging_path=tmp_path / "staging.jsonl"
        )
        with kg.session(ontology=release, access=access, known_at=point) as before:
            proposal = publisher.propose(
                doc, CapitalizedMentionFake(publisher.schema), session=before
            )
            assert not proposal.gaps
            trace = publisher.publish(
                proposal,
                decision=gov.ReviewDecision(
                    decision_id="rev:1",
                    actor_id="reviewer:1",
                    decided_at=AT,
                    status=ApprovalStatus.APPROVED,
                    rationale="Verified against note.",
                ),
            )
            assert trace.decision_id == "rev:1" and not before.retrieve("Harbor")["traversed"]

        with kg.session(ontology=release, access=access, known_at=point) as after:
            approved = after.retrieve("Harbor")
            assert approved["status"] == "complete"
            assert any(pred == "onto:employs" for _, pred, _ in approved["traversed"])

    with pytest.raises(ValueError, match="local workspace"):
        with KnowledgeBase.open(governed_dir):
            pass

    queue = gov.SqliteJobQueue(tmp_path / "jobs.sqlite3")
    queue.submit(gov.JobSpec(job_id="j1", tasks=(gov.TaskSpec(task_id="t1", kind="extract"),)))
    claim = queue.claim()
    assert claim is not None and claim.spec.task_id == "t1"
    queue.finish(claim, gov.TaskResult(output_ref="ok"))
    assert queue.snapshot("j1").tasks[0].status == "succeeded"


def test_incompatible_and_corrupted_stores_refused_without_destructive_upgrade(
    tmp_path: Path,
) -> None:
    """Incompatible governed stores, user directories, and corrupt markers fail closed safely."""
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
    with gov.Synirmos.open(governed_dir) as reopened_gov:
        assert reopened_gov is not None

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
    for location in (corrupt_dir, corrupt_dir / "graph"):
        with pytest.raises(ValueError, match="local workspace as a governed store"):
            with gov.Synirmos.open(location):
                pass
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
        scope_b = _local_scope(
            kb._graph, kb._storage_scope, point_b, through_commit=pin_entry["commit_horizon"]
        )
        cfg = _embedder_config(embedder, fallback_dimension=32)
        owner = HybridVectorGraphStore(
            kb._graph,
            kb._index_dir,
            GraphHybridIndexer(cfg, LanceDBHybridIndex, embedder, allow_proposed=True),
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
