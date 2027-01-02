"""Offline S5 example: two-pass corpus ingestion and cross-document linking."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.sources.text_document import capture_bytes

AT = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
SOURCE = "repo:github.com/example/team-notes"


def _extractor(passage, schema, context=None) -> dict:
    text = passage.text if hasattr(passage, "text") else str(passage)
    entities = []
    relations = []
    person_key = None
    for idx, name in enumerate(("Alex Kim", "Alex Jordan", "Alex"), start=1):
        if name in text:
            person_key = f"p{idx}"
            entities.append({"key": person_key, "label": "Person", "name": name, "quote": name})
            break
    for idx, project in enumerate(("Apollo", "Hermes"), start=1):
        if project in text:
            proj_key = f"proj{idx}"
            entities.append(
                {"key": proj_key, "label": "Project", "name": project, "quote": project}
            )
            if person_key:
                relations.append(
                    {
                        "subject": person_key,
                        "predicate": "LEADS" if "leads" in text else "WORKS_ON",
                        "object": proj_key,
                        "quote": project,
                    }
                )
    return {"entities": entities, "relations": relations}


def main(root: Path) -> dict[str, object]:
    ontology = Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": ["Person", "Project"],
                "relations": {
                    "LEADS": {"domain": "Person", "range": "Project"},
                    "WORKS_ON": {"domain": "Person", "range": "Project"},
                },
            }
        ),
    )
    docs = [
        ("notes/a.md", "# Note A\n\nAlex leads Apollo.\n", AT),
        ("notes/b.md", "# Note B\n\nAlex Kim works on Apollo.\n", AT + timedelta(hours=1)),
        ("notes/c.md", "# Note C\n\nAlex Jordan works on Hermes.\n", AT + timedelta(hours=2)),
    ]
    captures = [
        capture_bytes(
            body.encode("utf-8"),
            document=TextDocument(key=SourceKey(source_instance=SOURCE, native_key=path)),
            media_type="text/markdown",
            native_revision="b" * 40,
            timing=RevisionTiming(valid=ValidInterval(start=ts), observed_at=ts, info_horizon=ts),
        )
        for path, body, ts in docs
    ]
    with KnowledgeBase.open(
        root / "kb",
        ontology=ontology,
        embeddings=HashEmbeddings(dimension=32),
    ) as kb:
        report = kb.ingest_many(
            captures,
            pipeline=Pipeline(extractor=_extractor, context="structural"),
            strategy="corpus",
            workers=2,
            parallel_callbacks=True,
        )
        assert report.corpus_links is not None
        return {
            "observations": report.observations,
            "matched": report.corpus_links.matched,
            "ambiguous": report.corpus_links.ambiguous,
            "unresolved": report.corpus_links.unresolved,
            "suggestions": [
                {
                    "subject": s.subject_name,
                    "source": s.subject_source_key,
                    "status": s.status,
                    "top_candidate": s.candidates[0].name if s.candidates else None,
                    "top_source": s.candidates[0].source_key if s.candidates else None,
                    "features": list(s.candidates[0].features) if s.candidates else [],
                }
                for s in report.corpus_links.suggestions
                if s.subject_class == "onto:person"
            ],
        }


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        print(main(Path(tmp)))
