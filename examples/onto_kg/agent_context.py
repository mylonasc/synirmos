"""Build a local dataset and retrieve cited agent context, without an access policy."""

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
from synirmos.sources.text_document import capture_text

AT = datetime(2026, 1, 15, tzinfo=UTC)


def _extract_services(passage, schema, context=None):
    if "Gateway" not in passage.text or "Keycloak" not in passage.text:
        return {"entities": [], "relations": []}
    return {
        "entities": [
            {"key": "svc:gw", "name": "Gateway", "label": "Service", "quote": "Gateway"},
            {"key": "svc:kc", "name": "Keycloak", "label": "Service", "quote": "Keycloak"},
        ],
        "relations": [
            {
                "subject": "svc:gw",
                "predicate": "DEPENDS_ON",
                "object": "svc:kc",
                "quote": "Gateway depends on Keycloak",
            }
        ],
    }


def main(root: Path) -> dict[str, str]:
    ontology = Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": ["Service"],
                "relations": {"DEPENDS_ON": {"domain": "Service", "range": "Service"}},
            }
        ),
    )
    code_doc = capture_text(
        'class Gateway:\n    """Gateway depends on Keycloak for OIDC token validation."""\n',
        document=TextDocument(key=SourceKey(source_instance="repo:apollo", native_key="src/gw.py")),
        timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
    )
    with KnowledgeBase.open(
        root / "knowledge", ontology=ontology, embeddings=HashEmbeddings(dimension=32)
    ) as kb:
        kb.ingest(
            code_doc,
            parser=enrich_python,
            pipeline=Pipeline(extractor=_extract_services, context="structural"),
        )
        kb.sync_index()
        # The workspace has already selected the dataset; these options select
        # and bound query results, not who is allowed to query the workspace.
        hybrid = kb.retrieve(
            "How does Gateway validate tokens with Keycloak?",
            mode="hybrid",
            top_k=3,
            hops=1,
            max_tokens=600,
        )
        graph = kb.retrieve(mode="graph", labels=("Service",), hops=1)
        return {
            "markdown": hybrid.to_markdown(),
            "json": hybrid.to_json(indent=2),
            "graph_markdown": graph.to_markdown(),
        }


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        print(main(Path(temp))["markdown"])
