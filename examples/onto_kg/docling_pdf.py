"""Ingest a PDF converted by Docling into a Synirmos KnowledgeBase.

Runs offline by default using a mocked ``docling-serve`` transport so it can be
verified in CI without Docker. Pass ``--live path/to/file.pdf`` while
``docker run -p 5001:5001 ghcr.io/docling-project/docling-serve-cpu`` is
running to execute against a local CPU Docling server.
"""

from __future__ import annotations

import argparse
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import httpx

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.integrations.docling import (
    DoclingConvertOptions,
    DoclingServeClient,
    DoclingServeConfig,
    docling_parser,
)
from synirmos.sources.text_document import capture_bytes

SAMPLE_PDF_BYTES = b"%PDF-1.7\n% Synthetic paper fixture for offline Docling example\n%%EOF\n"

SAMPLE_DOCLING_RESPONSE = {
    "status": "success",
    "processing_time": 0.42,
    "errors": [],
    "document": {
        "filename": "graph_rag_2026.pdf",
        "md_content": (
            "# Ontology-Guided Retrieval\n\n"
            "GraphRAG-X is evaluated on BioBench and achieves 91.4 F1.\n\n"
            "## Evaluation\n\n"
            "| Method | Dataset | F1 |\n"
            "| --- | --- | --- |\n"
            "| GraphRAG-X | BioBench | 91.4 |\n"
        ),
        "json_content": {
            "schema_version": "1.2.0",
            "name": "graph_rag_2026",
            "pages": {"1": {"page_no": 1, "size": {"width": 612.0, "height": 792.0}}},
            "texts": [
                {
                    "self_ref": "#/texts/0",
                    "label": "title",
                    "text": "Ontology-Guided Retrieval",
                    "prov": [
                        {
                            "page_no": 1,
                            "bbox": {
                                "l": 72,
                                "t": 700,
                                "r": 540,
                                "b": 670,
                                "coord_origin": "BOTTOMLEFT",
                            },
                        }
                    ],
                },
                {
                    "self_ref": "#/texts/1",
                    "label": "text",
                    "text": "GraphRAG-X is evaluated on BioBench and achieves 91.4 F1.",
                    "prov": [
                        {
                            "page_no": 1,
                            "bbox": {
                                "l": 72,
                                "t": 650,
                                "r": 540,
                                "b": 620,
                                "coord_origin": "BOTTOMLEFT",
                            },
                        }
                    ],
                },
                {
                    "self_ref": "#/texts/2",
                    "label": "caption",
                    "text": "Table 1: Benchmark results on BioBench.",
                    "prov": [{"page_no": 1, "bbox": {"l": 72, "t": 540, "r": 540, "b": 525}}],
                },
                {
                    "self_ref": "#/texts/3",
                    "label": "caption",
                    "text": "Figure 1: Hybrid retrieval architecture.",
                    "prov": [{"page_no": 1, "bbox": {"l": 72, "t": 320, "r": 540, "b": 305}}],
                },
            ],
            "tables": [
                {
                    "self_ref": "#/tables/0",
                    "captions": [{"$ref": "#/texts/2"}],
                    "prov": [{"page_no": 1, "bbox": {"l": 72, "t": 520, "r": 540, "b": 440}}],
                    "data": {
                        "grid": [
                            [
                                {"text": "Method", "column_header": True},
                                {"text": "Dataset", "column_header": True},
                                {"text": "F1", "column_header": True},
                            ],
                            [
                                {"text": "GraphRAG-X", "column_header": False},
                                {"text": "BioBench", "column_header": False},
                                {"text": "91.4", "column_header": False},
                            ],
                        ]
                    },
                }
            ],
            "pictures": [
                {
                    "self_ref": "#/pictures/0",
                    "captions": [{"$ref": "#/texts/3"}],
                    "prov": [{"page_no": 1, "bbox": {"l": 72, "t": 420, "r": 540, "b": 330}}],
                }
            ],
        },
    },
}


def research_ontology() -> Ontology:
    return Ontology.from_dict(
        {
            "entities": {"Method": {}, "Dataset": {}},
            "relations": {"EVALUATED_ON": {"domain": "Method", "range": "Dataset"}},
        }
    )


def demo_extractor(passage, _schema, _context):
    text = passage.text
    entities = []
    relations = []
    if "GraphRAG-X" in text:
        entities.append({"name": "GraphRAG-X", "label": "Method", "quote": "GraphRAG-X"})
    if "BioBench" in text:
        entities.append({"name": "BioBench", "label": "Dataset", "quote": "BioBench"})
    if "GraphRAG-X" in text and "BioBench" in text:
        relations.append(
            {
                "subject": "GraphRAG-X",
                "predicate": "EVALUATED_ON",
                "object": "BioBench",
                "quote": text.splitlines()[0],
            }
        )
    return {"entities": entities, "relations": relations}


def _mock_transport() -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v1/convert/file":
            return httpx.Response(200, json=SAMPLE_DOCLING_RESPONSE)
        return httpx.Response(404, json={"detail": f"Unexpected path {request.url.path}"})

    return httpx.MockTransport(_handler)


def run_example(
    *,
    pdf_path: Path | None = None,
    live: bool = False,
    base_url: str = "http://127.0.0.1:5001",
) -> dict[str, object]:
    """Run the Docling → Synirmos KnowledgeBase workflow and return a summary."""
    at = datetime(2026, 2, 1, tzinfo=UTC)
    config = DoclingServeConfig(base_url=base_url)
    transport = None if live else _mock_transport()
    raw_bytes = pdf_path.read_bytes() if pdf_path is not None else SAMPLE_PDF_BYTES
    native_key = pdf_path.name if pdf_path is not None else "graph_rag_2026.pdf"
    captured = capture_bytes(
        raw_bytes,
        document=TextDocument(key=SourceKey(source_instance="papers", native_key=native_key)),
        media_type="application/pdf",
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )

    with (
        DoclingServeClient(config, transport=transport) as docling,
        tempfile.TemporaryDirectory() as tmp,
        KnowledgeBase.open(Path(tmp) / "kb", ontology=research_ontology()) as kb,
    ):
        report = kb.ingest(
            captured,
            parser=docling_parser(
                docling, options=DoclingConvertOptions(to_formats=("md", "json"))
            ),
            pipeline=Pipeline(extractor=demo_extractor),
            metadata={"corpus": "papers"},
        )
        rows = kb.cypher(
            "MATCH (d:Document)-[r]->(child) RETURN labels(child) AS kind, type(r) AS rel"
        )
        answer = kb.retrieve("BioBench", mode="graph")
        return {
            "entities": report.entities,
            "relationships": report.relationships,
            "passages": report.passages,
            "structural_links": len(rows),
            "retrieved_passages": len(answer.passages),
            "retrieved_entities": len(answer.entities),
            "markdown": answer.to_markdown(),
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        type=Path,
        default=None,
        help="Path to a local PDF to convert via live docling-serve-cpu",
    )
    parser.add_argument("--url", default="http://127.0.0.1:5001", help="docling-serve base URL")
    args = parser.parse_args()
    summary = run_example(pdf_path=args.live, live=args.live is not None, base_url=args.url)
    print(
        f"Ingested entities={summary['entities']} relationships={summary['relationships']} "
        f"passages={summary['passages']} structural_links={summary['structural_links']}"
    )
    print(summary["markdown"])


if __name__ == "__main__":
    main()
