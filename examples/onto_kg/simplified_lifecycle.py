"""Governed end-to-end flow: author, publish, ingest, retrieve with citations.

Offline demonstration of the governed ``synirmos.governance`` API: no models,
no network, no user data. The host supplies every trust input; the facade only
composes. For ordinary local ingestion without write policies or release
administration, use ``KnowledgeBase`` (see ``local_workspace.py`` and
``s0_migrated.py``).
"""

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos.core.contracts import json_fingerprint
from synirmos.core.graph import ApprovalStatus
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.governance import KnowledgeStore, Synirmos, TrustedAccess, WritePolicy
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyClass

AT = datetime(2026, 11, 30, tzinfo=UTC)


def seed(path: str | Path):
    """Publish a small ontology and ingest one approved document."""
    point = ReadPoint(valid_time=AT, info_horizon=AT)
    collections = KnowledgeStore.collections_for("documents:demo")
    policy = WritePolicy(
        principal_id="demo",
        authorization_fingerprint=json_fingerprint("demo-write"),
        source_instances=("ontology:releases", "documents:demo"),
        collection_ids=collections,
        approvals=(ApprovalStatus.APPROVED,),
    )
    access = TrustedAccess(
        principal_id="demo",
        authorization_fingerprint=json_fingerprint("demo-read"),
        source_instances=("ontology:releases", "documents:demo"),
        collection_ids=collections,
    )
    with Synirmos.open(path, run_id="demo") as kg:
        registry = kg.ontologies.blank(at=AT)
        registry, _ = registry.register_class(
            OntologyClass(class_id="onto:artifact", name="Artifact"), at=AT
        )
        document = kg.ontologies.export(
            OntologyDocument.from_registry(registry, version="v1"),
            path,
            "demo",
        )
        loaded = kg.ontologies.load(path, "demo")
        published = kg.ontologies.publish(loaded, at=AT, policy=policy, run_id="demo")
        assert document[0].exists() and document[1].exists()
        kg.ingest_text(
            "guide",
            "Guide",
            "Ada holds the artifact.",
            source_instance="documents:demo",
            policy=policy,
            run_id="demo",
            timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
            approval=ApprovalStatus.APPROVED,
        )
    return published, access, point


def main(path: str | Path) -> dict:
    """Run author → publish → ingest → retrieve; return the cited outcome."""
    published, access, point = seed(path)
    with Synirmos.open(path) as kg:
        selected = kg.select_release(
            activation_id=published.activation_id, access=access, known_at=point
        )
        assert selected == published
        with kg.session(ontology=selected, access=access, known_at=point) as session:
            result = session.retrieve("Ada holds")
    assert result["status"] == "complete" and not result["uncited_record_ids"]
    [citation] = result["citations"]
    return {
        "release_fingerprint": published.release.fingerprint,
        "chunk_ids": result["chunk_ids"],
        "quote": citation["quote"],
        "evidence_id": citation["evidence_id"],
    }


if __name__ == "__main__":
    with TemporaryDirectory(prefix="synirmos-simplified-lifecycle-") as tmp:
        outcome = main(tmp)
    for key, value in outcome.items():
        print(f"{key}: {value}")
