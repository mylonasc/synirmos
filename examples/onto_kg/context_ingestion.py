"""Offline S6 walkthrough: context-assisted ingestion and conservative entity linking."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.parsing.enrichment import Enricher

T1 = datetime(2026, 1, 10, tzinfo=UTC)
T2 = datetime(2026, 1, 12, tzinfo=UTC)


def _note_parser(payload: tuple[str, str], out: Enricher) -> None:
    key, text = payload
    owner = out.entity("Note", key=key, evidence=f"note:{key}", metadata={"key": key})
    out.native_passage(text, owner=owner, locator=f"note:{key}")


def _extractor(passage, schema, context=None):
    text = passage.text
    if "John Smith leads Apollo" in text:
        return {
            "entities": [
                {"key": "p1", "name": "John Smith", "label": "Person", "quote": "John Smith"},
                {"key": "pr1", "name": "Apollo", "label": "Project", "quote": "Apollo"},
            ],
            "relations": [
                {
                    "subject": "p1",
                    "predicate": "LEADS",
                    "object": "pr1",
                    "quote": "John Smith leads Apollo",
                }
            ],
        }
    if "Smith introduced the gateway" in text:
        return {
            "entities": [
                {"key": "m1", "name": "Smith", "label": "Person", "quote": "Smith"},
                {"key": "s1", "name": "gateway", "label": "Service", "quote": "gateway"},
            ],
            "relations": [
                {
                    "subject": "m1",
                    "predicate": "INTRODUCED",
                    "object": "s1",
                    "quote": "Smith introduced the gateway",
                }
            ],
        }
    return {"entities": [], "relations": []}


def main(root: Path) -> dict:
    ontology = Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": ["Person", "Project", "Service"],
                "relations": {
                    "LEADS": {"domain": "Person", "range": "Project"},
                    "INTRODUCED": {"domain": "Person", "range": "Service"},
                },
            }
        ),
    )
    with KnowledgeBase.open(
        root / "knowledge", ontology=ontology, embeddings=HashEmbeddings(dimension=32)
    ) as kb:
        first = kb.ingest(
            ("note-1", "John Smith leads Apollo."),
            parser=_note_parser,
            source_instance="apollo:notes",
            revision_id="r1",
            observed_at=T1,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=_extractor,
                context="hybrid",
                context_filters={"project": "Apollo"},
            ),
        )
        kb.sync_index()
        second = kb.ingest(
            ("note-2", "Smith introduced the gateway."),
            parser=_note_parser,
            source_instance="apollo:notes",
            revision_id="r2",
            observed_at=T2,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=_extractor,
                context="hybrid",
                context_filters={"project": "Apollo"},
            ),
        )
        return {
            "first_effective_context": first.effective_context,
            "second_effective_context": second.effective_context,
            "exposure_fingerprint": second.exposure_fingerprint,
            "link_candidates": [
                {
                    "mention": s.mention_name,
                    "status": s.status,
                    "candidates": [(c.name, c.score, list(c.features)) for c in s.candidates],
                }
                for s in second.link_candidates
            ],
        }


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        print(main(Path(temp)))
