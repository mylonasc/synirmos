"""Offline S0 fixtures. Run with `uv run python -m examples.onto_kg.reference_workloads`."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import pygit2

from synirmos import KnowledgeBase
from synirmos.core.budgets import BudgetLedger
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.graph import ApprovalStatus
from synirmos.core.models import Budgets
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.embeddings.hybrid import IndexerConfig
from synirmos.enrichment import parse_enriched
from synirmos.parsing.git import enrich_git_changes
from synirmos.parsing.python import enrich_python
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty, PropertyEntailment
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.retrieval.graph_hybrid import DEFAULT_PROJECTION, GraphHybridIndexer
from synirmos.retrieval.indexed import retrieve_indexed
from synirmos.retrieval.retriever import retrieve
from synirmos.sources.git import FileChangeRecord, GitHistory
from synirmos.sources.text_document import capture_bytes
from synirmos.storage.hybrid import HybridVectorGraphStore
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider

AT = datetime(2026, 1, 1, tzinfo=UTC)
APOLLO = "documents:apollo"
HERMES = "documents:hermes"
GUIDE = "Gateway Keycloak integration: Gateway (GW) depends on Keycloak. John Smith maintains GW."
QUERY = "Gateway Keycloak"
ALIAS = "John Smith uses the alias JSmith."
CORRECTION = "John Smith withdrew the previous alias."


def repository(path: Path) -> dict:
    """Two branches rename and delete separate files; compare both merge parents."""
    repo = pygit2.init_repository(str(path), bare=True)
    source = 'class Gateway:\n    """Gateway depends on Keycloak."""\n'
    guide = {"docs/guide.md": f"# Authentication\n\n{GUIDE}\n"}
    old = {**guide, "src/auth/login.py": source}
    new = {**guide, "src/auth/gateway.py": source}
    obsolete = {"docs/legacy.md": "Legacy manual\n"}

    def commit(name, files, *parents):
        index = pygit2.Index()
        for filename, content in files.items():
            blob = repo.create_blob(content.encode())
            index.add(pygit2.IndexEntry(filename, blob, pygit2.enums.FileMode.BLOB))
        author = pygit2.Signature("Ada", "ada@example.test", int(AT.timestamp()) + len(parents), 0)
        return repo.create_commit(None, author, author, name, index.write_tree(repo), list(parents))

    with GitHistory(repo, "https://github.com/example/apollo") as git:
        root = commit("root", {**old, **obsolete})
        rename = commit("rename", {**new, **obsolete}, root)
        delete = commit("delete", old, root)
        merge = commit("merge", new, rename, delete)
        changes = [
            change
            for parent in (rename, delete)
            for change in git.changes(str(merge), parent_sha=str(parent))
        ]
        renamed = next(c for c in changes if c.status == "renamed")
        return {
            "merge": str(merge),
            "parents": [str(rename), str(delete)],
            "changes": [c.model_dump(mode="json") for c in changes],
            "source": git.read_blob(renamed.new_oid).decode(),
        }


def repository_ast(result: dict, *, with_capture=False):
    """Actual joint parser run against the rename fixture, not an AST oracle."""
    renamed = next(change for change in result["changes"] if change["status"] == "renamed")
    captured = capture_bytes(
        result["source"].encode(),
        document=TextDocument(
            key=SourceKey(source_instance="repository:apollo", native_key=renamed["path"])
        ),
        native_revision=result["merge"],
        timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
    )
    batch = parse_enriched(captured, enrich_python)
    return (batch, captured) if with_capture else batch


def repository_changes(result: dict):
    changes = (FileChangeRecord.model_validate(change) for change in result["changes"])
    return parse_enriched(
        changes,
        enrich_git_changes,
        source_instance="repository:apollo",
        revision_id=result["merge"],
    )


def ontology():
    registry = OntologyRegistry(updated_at=AT)
    for term in (
        OntologyClass(class_id="onto:component", name="Component"),
        OntologyClass(class_id="onto:service", name="Service", parent_ids=("onto:component",)),
    ):
        registry, _ = registry.register_class(term, at=AT)
    for name, inverse in (("requires", None), ("supports", "onto:requires")):
        registry, _ = registry.register_property(
            OntologyProperty(
                property_id=f"onto:{name}",
                name=name,
                domains=("onto:component",),
                ranges=("onto:component",),
                contextualizing=True,
                entailment=PropertyEntailment(inverse_of=inverse) if inverse else None,
            ),
            at=AT,
        )
    return OntologyDocument.from_registry(registry, version="v1")


def ingest(path, rows, *, initialize=False):
    docs = {}
    with KnowledgeBase.open(path) as kg:
        release = kg.publish_ontology(ontology(), at=AT, created_by="s0") if initialize else None
        for project, key, text, day in rows:
            observed = AT + timedelta(days=day)
            docs[project, key] = kg.ingest_document(
                key,
                key,
                text,
                source_instance=project,
                timing=RevisionTiming(
                    valid=ValidInterval(start=AT), observed_at=observed, info_horizon=observed
                ),
                approval=ApprovalStatus.APPROVED,
                media_type="text/plain",
                evidence_metadata={"project": project},
            )
    return release, docs


def search(path, release, text, day):
    now = AT + timedelta(days=day)
    with (
        KnowledgeBase.open(path) as kg,
        kg.read_view(
            valid_time=now,
            info_horizon=now,
            ontology_release=release.activation_id,
        ) as session,
    ):
        return retrieve(
            text,
            session.scope,
            reader=session.reader,
            ontology=GraphOntologyContextProvider(),
            top_k=1,
        )


def search_indexed(path, release, text, day, *projects):
    from synirmos.integrations.lancedb import LanceDBHybridIndex

    now = AT + timedelta(days=day)
    allowed = set(projects)
    config = IndexerConfig(
        provider="fixture",
        model="hash",
        model_revision="1",
        model_options_fingerprint=json_fingerprint({}),
        dimension=32,
        projection=DEFAULT_PROJECTION,
    )
    indexer = GraphHybridIndexer(config, LanceDBHybridIndex, HashEmbeddings(dimension=32))
    ledger = BudgetLedger(Budgets())
    with KnowledgeBase.open(path) as kg:
        with kg.read_view(
            valid_time=now,
            info_horizon=now,
            ontology_release=release.activation_id,
        ) as session:
            scope = session.scope
        owner = HybridVectorGraphStore(kg.graph, Path(path) / "index", indexer)
        generation = owner.build(scope, ledger)
        meta_filter = (lambda meta: meta.get("source_instance") in allowed) if allowed else None
        with owner.open_candidates(scope, generation.generation_id, ledger=ledger) as view:
            return retrieve_indexed(
                text,
                candidates=view,
                ontology=GraphOntologyContextProvider(),
                top_k=1,
                mode="lexical",
                metadata_filter=meta_filter,
            )


def seed_technical(path):
    return ingest(
        path,
        [
            (APOLLO, "guide", GUIDE, 0),
            (APOLLO, "other", "Jane Smith maintains the scheduler.", 0),
            (
                HERMES,
                "guide",
                "Gateway Keycloak Gateway Keycloak. Gateway no longer uses Keycloak.",
                0,
            ),
        ],
        initialize=True,
    )


def technical(path):
    release, _ = seed_technical(path)
    return {
        "both": search_indexed(path, release, QUERY, 0, APOLLO, HERMES),
        "apollo": search_indexed(path, release, QUERY, 0, APOLLO),
    }


def growing(path):
    release, docs = ingest(
        path,
        [
            (APOLLO, "maintainers", ALIAS, 0),
            (APOLLO, "future", "FutureOnly change.", 5),
        ],
        initialize=True,
    )
    _, batch = ingest(
        path,
        [
            (APOLLO, "duplicate", "FutureOnly change.", 1),
            (APOLLO, "notes", "Smith introduced the gateway.", 1),
        ],
    )
    before = search(path, release, "JSmith", 1)
    correction = [(APOLLO, "maintainers", CORRECTION, 2)]
    _, revised = ingest(path, correction)
    after = search(path, release, "JSmith", 2)
    _, replay = ingest(path, correction)
    return {
        "before": before,
        "after": after,
        "historical": search(path, release, "JSmith", 1),
        "replayed": search(path, release, "JSmith", 2),
        "early": search(path, release, "FutureOnly", 0),
        "one_owner": search(path, release, "FutureOnly", 1),
        "replacement": search(path, release, "withdrew", 2),
        "duplicate_ids": [
            d.chunks[0].occurrence_id for d in (docs[APOLLO, "future"], batch[APOLLO, "duplicate"])
        ],
        "revision_ids": [
            d[APOLLO, "maintainers"].revision.revision_id for d in (docs, revised, replay)
        ],
    }


def quotes(result):
    return [item["quote"] for item in result["citations"]]


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        for workload in (repository, technical, growing):
            result = workload(Path(tmp) / workload.__name__)
            summary = {k: quotes(v) if isinstance(v, dict) else v for k, v in result.items()}
            print(workload.__name__, json.dumps(summary, indent=2))
