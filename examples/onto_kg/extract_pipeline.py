"""Offline: extract ontology-validated semantic facts alongside structural code facts."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.parsing.python import enrich_python
from synirmos.sources.text_document import capture_text

AT = datetime(2026, 1, 1, tzinfo=UTC)


def _service_extractor(passage, schema, context=None):
    entities = []
    relations = []
    if "Gateway" in passage.text and "Keycloak" in passage.text:
        entities = [
            {"key": "gw", "name": "Gateway", "label": "Service", "quote": "Gateway"},
            {"key": "kc", "name": "Keycloak", "label": "Service", "quote": "Keycloak"},
        ]
        relations = [
            {
                "subject": "gw",
                "predicate": "DEPENDS_ON",
                "object": "kc",
                "quote": "Gateway depends on Keycloak",
            }
        ]
    return {"entities": entities, "relations": relations}


def main(root: Path) -> dict[str, list[dict]]:
    ontology = Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": ["Person", "Organization", "Service"],
                "relations": {
                    "WORKS_FOR": {"domain": "Person", "range": "Organization"},
                    "DEPENDS_ON": {"domain": "Service", "range": "Service"},
                },
            }
        ),
    )
    code_doc = capture_text(
        'class Gateway:\n    """Gateway depends on Keycloak."""\n',
        document=TextDocument(key=SourceKey(source_instance="repo:apollo", native_key="src/gw.py")),
        timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
    )
    people_ontology = Ontology.from_dict(
        {
            "entities": ["Organization", "Person"],
            "relations": {"EMPLOYS": {"domain": "Organization", "range": "Person"}},
        }
    )
    with KnowledgeBase.open(root / "knowledge", ontology=ontology) as kb:
        kb.ingest(
            code_doc,
            parser=enrich_python,
            pipeline=Pipeline(extractor=_service_extractor, context="structural"),
        )
        kb.ingest_text(
            "Acme employs Ada.",
            key="team-note",
            pipeline=Pipeline(
                extractor=CapitalizedMentionFake(people_ontology.schema),
                ontology=people_ontology,
            ),
        )
        mixed = kb.cypher(
            "MATCH (v:FileVersion)-[:DEFINES]->(c:Class)-[:MENTIONS]->(s:Service) "
            "MATCH (s)-[:DEPENDS_ON]->(t:Service) "
            "RETURN c.name AS cls, s.name AS service, t.name AS dependency"
        ).records
        people = kb.cypher(
            "MATCH (o:Organization)-[:EMPLOYS]->(p:Person) RETURN p.name AS person, o.name AS org"
        ).records
    return {"mixed_code_semantic": mixed, "people": people}


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        print(main(Path(temp)))
