"""S8B migrated S0 reference workloads on the ordinary KnowledgeBase API.

Ports all three offline S0 workloads (repository, technical Apollo/Hermes
corpus, and growing corpus with S6 context-assisted ingestion + S7 incremental
index sync) to ``KnowledgeBase``, ``Ontology``, ``Pipeline``, ``kb.cypher``,
``kb.sync_index``, and ``kb.retrieve`` with zero governance boilerplate.

Run with: ``uv run --extra rag python -m examples.onto_kg.s0_migrated``
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.parsing.git import enrich_git_changes
from synirmos.sources.git import FileChangeRecord
from synirmos.sources.text_document import capture_bytes

from . import reference_workloads as s0

AT = datetime(2026, 1, 1, tzinfo=UTC)


def _service_ontology() -> Ontology:
    return Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": {
                    "Component": {},
                    "Service": {"parents": ["Component"]},
                    "Person": {},
                },
                "relations": {
                    "REQUIRES": {
                        "domain": "Component",
                        "range": "Component",
                        "inverse_of": "SUPPORTS",
                    },
                    "SUPPORTS": {"domain": "Component", "range": "Component"},
                    "MAINTAINS": {"domain": "Person", "range": "Component"},
                },
            }
        ),
    )


def _technical_extractor(passage, schema, context=None):
    entities: list[dict] = []
    relations: list[dict] = []
    text = passage.text
    if "Gateway" in text and "Keycloak" in text and "no longer" not in text:
        entities.extend(
            [
                {
                    "key": "svc:gateway",
                    "name": "Gateway",
                    "label": "Service",
                    "aliases": ["GW"],
                    "quote": "Gateway",
                },
                {
                    "key": "svc:keycloak",
                    "name": "Keycloak",
                    "label": "Service",
                    "quote": "Keycloak",
                },
            ]
        )
        relations.append(
            {
                "subject": "svc:gateway",
                "predicate": "REQUIRES",
                "object": "svc:keycloak",
                "quote": "Gateway (GW) depends on Keycloak"
                if "Gateway (GW)" in text
                else "Gateway depends on Keycloak",
            }
        )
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
        if "maintains GW" in text:
            relations.append(
                {
                    "subject": "person:john-smith",
                    "predicate": "MAINTAINS",
                    "object": "svc:gateway",
                    "quote": "John Smith maintains GW",
                }
            )
    if "Jane Smith" in text:
        entities.append(
            {
                "key": "person:jane-smith",
                "name": "Jane Smith",
                "label": "Person",
                "quote": "Jane Smith",
            }
        )
    if "Smith introduced the gateway" in text:
        entities.append(
            {
                "key": "mention:smith",
                "name": "Smith",
                "label": "Person",
                "quote": "Smith",
            }
        )
    return {"entities": entities, "relations": relations}


def repository(root: Path) -> dict:
    """S0 workload 1: two-parent Git merge + Python AST + Markdown + Cypher."""
    git_data = s0.repository(root / "repo.git")
    ontology = _service_ontology()
    changes = (FileChangeRecord.model_validate(item) for item in git_data["changes"])
    timing = RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT)
    renamed = next(item for item in git_data["changes"] if item["status"] == "renamed")
    py_doc = capture_bytes(
        git_data["source"].encode(),
        document=TextDocument(
            key=SourceKey(source_instance="repository:apollo", native_key=renamed["path"])
        ),
        native_revision=git_data["merge"],
        timing=timing,
    )
    md_doc = capture_bytes(
        f"# Authentication\n\n{s0.GUIDE}\n".encode(),
        document=TextDocument(
            key=SourceKey(source_instance="repository:apollo", native_key="docs/guide.md")
        ),
        native_revision=git_data["merge"],
        timing=timing,
        media_type="text/markdown",
    )
    pipeline = Pipeline(extractor=_technical_extractor, context="structural")
    with KnowledgeBase.open(root / "kb", ontology=ontology) as kb:
        kb.ingest(
            changes,
            parser=enrich_git_changes,
            source_instance="repository:apollo",
            revision_id=git_data["merge"],
            observed_at=AT,
        )
        kb.ingest_many([py_doc, md_doc], pipeline=pipeline)
        path_rows = kb.cypher(
            "MATCH (c:Commit {sha: $sha})-[:HAS_CHANGE]->(ch:Change {status: 'renamed'})"
            "-[:NEW_VERSION]->(fv:FileVersion)-[:DEFINES]->(cls:Class) "
            "RETURN ch.old_path AS old_path, ch.path AS path, cls.name AS symbol",
            params={"sha": git_data["merge"]},
        ).records
        dep_rows = kb.cypher(
            "MATCH (s:Service)-[:REQUIRES]->(t:Service) "
            "RETURN s.name AS service, t.name AS dependency"
        ).records
        deleted_rows = kb.cypher(
            "MATCH (c:Commit {sha: $sha})-[:HAS_CHANGE]->(ch:Change {status: 'deleted'}) "
            "RETURN ch.path AS path, ch.comparison AS comparison",
            params={"sha": git_data["merge"]},
        ).records
    return {
        "merge_to_symbol": path_rows,
        "service_dependencies": dep_rows,
        "deleted": deleted_rows,
    }


def technical(root: Path) -> dict:
    """S0 workload 2: Apollo/Hermes filtering, subclass selection, and inverse reasoning."""
    ontology = _service_ontology()
    embedder = HashEmbeddings(dimension=32)
    pipeline = Pipeline(extractor=_technical_extractor, context="structural")
    with KnowledgeBase.open(root / "kb", ontology=ontology, embeddings=embedder) as kb:
        kb.ingest_text(
            s0.GUIDE, key="apollo-guide", metadata={"project": "Apollo"}, pipeline=pipeline
        )
        kb.ingest_text(
            "Jane Smith maintains the scheduler.",
            key="apollo-other",
            metadata={"project": "Apollo"},
            pipeline=pipeline,
        )
        kb.ingest_text(
            "Gateway Keycloak Gateway Keycloak. Gateway no longer uses Keycloak.",
            key="hermes-guide",
            metadata={"project": "Hermes"},
            pipeline=pipeline,
        )
        kb.sync_index()
        apollo_ctx = kb.retrieve(
            s0.QUERY,
            mode="hybrid",
            top_k=2,
            hops=1,
            filters={"project": "Apollo"},
            entity_types=["Component"],
            include_subclasses=True,
            reasoning=True,
        )
        people = kb.cypher("MATCH (p:Person) RETURN p.name AS name ORDER BY p.name").records
    return {
        "status": apollo_ctx.status,
        "quotes": [c.quote for c in apollo_ctx.citations if c.quote],
        "entities": [e.name for e in apollo_ctx.entities],
        "relations": [(r.predicate, r.status) for r in apollo_ctx.relations],
        "inferences": [
            {
                "predicate": inf.predicate,
                "derivation": inf.derivation,
                "citations": list(inf.citation_ids),
            }
            for inf in apollo_ctx.inferences
        ],
        "people": [row["name"] for row in people],
    }


def growing(root: Path) -> dict:
    """S0 workload 3: A -> sync -> B (context='hybrid') -> replace A -> sync -> reopen -> replay."""
    ontology = _service_ontology()
    embedder = HashEmbeddings(dimension=32)
    kb_path = root / "kb"

    # Batch A: ingest initial alias note + sync index.
    with KnowledgeBase.open(kb_path, ontology=ontology, embeddings=embedder) as kb:
        first = kb.ingest_text(
            s0.ALIAS,
            key="maintainers",
            metadata={"project": "Apollo"},
            pipeline=Pipeline(extractor=_technical_extractor, context="structural"),
        )
        kb.sync_index()
        assert kb.index_ready

    # Reopen and ingest Batch B with context="hybrid" (S6) against synced index (S7).
    with KnowledgeBase.open(kb_path, ontology=ontology, embeddings=embedder) as kb:
        batch_b = kb.ingest_text(
            "Smith introduced the gateway.",
            key="notes",
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=_technical_extractor,
                context="hybrid",
                context_filters={"project": "Apollo"},
            ),
        )
        kb.sync_index()
        before_replace = kb.retrieve("JSmith", mode="hybrid", top_k=2, hops=1)

    # Reopen and replace maintainers note, withdrawing old alias from current reads.
    with KnowledgeBase.open(kb_path, ontology=ontology, embeddings=embedder) as kb:
        replaced = kb.replace_text(
            s0.CORRECTION,
            key="maintainers",
            replacing=first.document.revision_id,
        )
        ready_before_sync = kb.index_ready
        kb.sync_index()
        replay = kb.replace_text(
            s0.CORRECTION,
            key="maintainers",
            replacing=first.document.revision_id,
        )
        kb.sync_index()
        replay_sync = kb.last_sync

    # Reopen and verify current search, subsequent ingestion context, and historical lookup.
    with KnowledgeBase.open(kb_path, ontology=ontology, embeddings=embedder) as kb:
        after_replace = kb.retrieve("JSmith", mode="hybrid", top_k=2, hops=1)
        correction_hit = kb.retrieve("withdrew", mode="hybrid", top_k=2, hops=1)
        historical_doc = kb.document("maintainers", at=first.document.observed_at)
        current_doc = kb.document("maintainers")

    return {
        "batch_b_context": batch_b.effective_context,
        "batch_b_links": [
            {"mention": cand.mention_name, "decision": cand.status}
            for cand in batch_b.link_candidates
        ],
        "before_quotes": [c.quote for c in before_replace.citations if c.quote],
        "ready_before_sync": ready_before_sync,
        "after_jsmith_quotes": [
            c.quote for c in after_replace.citations if c.quote and "JSmith" in c.quote
        ],
        "correction_quotes": [c.quote for c in correction_hit.citations if c.quote],
        "historical_revision_id": historical_doc.revision_id if historical_doc else None,
        "current_revision_id": current_doc.revision_id if current_doc else None,
        "initial_revision_id": first.document.revision_id,
        "replaced_revision_id": replaced.document.revision_id,
        "replayed_revision_id": replay.document.revision_id,
        "replay_embedded_rows": replay_sync.embedded_items if replay_sync else -1,
    }


def main(root: Path) -> dict:
    return {
        "repository": repository(root / "repository"),
        "technical": technical(root / "technical"),
        "growing": growing(root / "growing"),
    }


if __name__ == "__main__":
    with TemporaryDirectory(prefix="synirmos-s0-migrated-") as tmp:
        print(json.dumps(main(Path(tmp)), indent=2))
