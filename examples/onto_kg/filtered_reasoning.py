"""Offline S5 walkthrough: typed SQL filters, seed_filters, and bounded ontology reasoning."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.parsing.python import enrich_python
from synirmos.parsing.structural import enrich_markdown
from synirmos.sources.text_document import capture_text

AT = datetime(2026, 2, 1, tzinfo=UTC)


def _extract(passage, schema, context=None):
    text = passage.text
    entities, relations = [], []
    if "Gateway" in text and "Keycloak" in text:
        entities.extend(
            [
                {"key": "svc:gw", "name": "Gateway", "label": "AuthGateway", "quote": "Gateway"},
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
    if "Keycloak" in text and "OIDC" in text:
        entities.extend(
            [
                {"key": "svc:kc", "name": "Keycloak", "label": "Service", "quote": "Keycloak"},
                {"key": "proto:oidc", "name": "OIDC", "label": "Protocol", "quote": "OIDC"},
            ]
        )
        relations.append(
            {
                "subject": "svc:kc",
                "predicate": "USES_PROTOCOL",
                "object": "proto:oidc",
                "quote": "Keycloak uses OIDC",
            }
        )
    return {"entities": entities, "relations": relations}


def main(root: Path) -> dict:
    ontology = Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": {
                    "SoftwareComponent": {},
                    "Service": {"parents": "SoftwareComponent"},
                    "AuthGateway": {"parents": "Service"},
                    "Protocol": {},
                },
                "relations": {
                    "DEPENDS_ON": {
                        "domain": "SoftwareComponent",
                        "range": "SoftwareComponent",
                        "transitive": True,
                        "inverse_of": "DEPENDED_ON_BY",
                    },
                    "DEPENDED_ON_BY": {
                        "domain": "SoftwareComponent",
                        "range": "SoftwareComponent",
                    },
                    "USES_PROTOCOL": {"domain": "SoftwareComponent", "range": "Protocol"},
                    "REACHES_PROTOCOL": {
                        "domain": "SoftwareComponent",
                        "range": "Protocol",
                        "chains": [["DEPENDS_ON", "USES_PROTOCOL"]],
                    },
                },
            }
        ),
    )
    py_doc = capture_text(
        'class Gateway:\n    """Gateway depends on Keycloak."""\n',
        document=TextDocument(key=SourceKey(source_instance="repo:apollo", native_key="src/gw.py")),
        timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
    )
    md_doc = capture_text(
        "# Auth\n\nKeycloak uses OIDC tokens.\n",
        document=TextDocument(
            key=SourceKey(source_instance="repo:apollo", native_key="docs/auth.md")
        ),
        timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
        media_type="text/markdown",
    )
    pipeline = Pipeline(extractor=_extract, context="structural")
    with KnowledgeBase.open(
        root / "knowledge", ontology=ontology, embeddings=HashEmbeddings(dimension=32)
    ) as kb:
        kb.ingest(py_doc, parser=enrich_python, pipeline=pipeline, metadata={"project": "Apollo"})
        kb.ingest(md_doc, parser=enrich_markdown, pipeline=pipeline, metadata={"project": "Apollo"})
        kb.sync_index()
        ctx = kb.retrieve(
            "How does Gateway authenticate?",
            mode="hybrid",
            filters={"project": "Apollo"},
            seed_filters={"language": "python"},
            hops=2,
            reasoning=True,
        )
        return {
            "status": ctx.status,
            "inferences": [(i.derivation, i.predicate) for i in ctx.inferences],
            "markdown": ctx.to_markdown(),
        }


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        print(main(Path(temp))["markdown"])
