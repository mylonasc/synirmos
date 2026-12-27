"""Offline tests for the Docling integration (synirmos.integrations.docling)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey, content_digest
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.enrichment import NativePassage, parse_enriched
from synirmos.integrations.docling import (
    DOCLING_DOCKER_COMMAND,
    DoclingBoundingBox,
    DoclingChunk,
    DoclingChunkOptions,
    DoclingConnectionError,
    DoclingConversionError,
    DoclingConvertOptions,
    DoclingError,
    DoclingServeClient,
    DoclingServeConfig,
    DoclingSizeLimitError,
    docling_chunk_parser,
    docling_parser,
    enrich_docling,
    enrich_docling_chunks,
    parse_docling_document,
    render_markdown_table,
)
from synirmos.sources.text_document import capture_bytes

SAMPLE_PDF = b"%PDF-1.7\n% synthetic docling fixture\n%%EOF\n"


def _sample_docling_json() -> dict[str, Any]:
    return {
        "schema_version": "1.2.0",
        "name": "paper",
        "pages": {
            "1": {"page_no": 1, "size": {"width": 612.0, "height": 792.0}},
            "2": {"page_no": 2, "size": {"width": 612.0, "height": 792.0}},
        },
        "texts": [
            {
                "self_ref": "#/texts/0",
                "label": "title",
                "text": "Neural Knowledge Graphs",
                "prov": [
                    {
                        "page_no": 1,
                        "bbox": {
                            "l": 72.0,
                            "t": 720.0,
                            "r": 540.0,
                            "b": 690.0,
                            "coord_origin": "BOTTOMLEFT",
                        },
                    }
                ],
            },
            {
                "self_ref": "#/texts/1",
                "label": "text",
                "text": "Synirmos pairs Docling layout extraction with GestaltDB.",
                "prov": [
                    {
                        "page_no": 1,
                        "bbox": {"l": 72.0, "t": 660.0, "r": 540.0, "b": 630.0},
                    }
                ],
            },
            {
                "self_ref": "#/texts/2",
                "label": "page_footer",
                "text": "Page 1",
                "prov": [{"page_no": 1, "bbox": {"l": 280.0, "t": 40.0, "r": 320.0, "b": 28.0}}],
            },
            {
                "self_ref": "#/texts/3",
                "label": "section_header",
                "level": 2,
                "text": "Experiments",
                "prov": [{"page_no": 2, "bbox": {"l": 72.0, "t": 700.0, "r": 300.0, "b": 680.0}}],
            },
            {
                "self_ref": "#/texts/4",
                "label": "text",
                "text": "AlphaModel is evaluated on WikiBench.",
                "prov": [{"page_no": 2, "bbox": {"l": 72.0, "t": 650.0, "r": 540.0, "b": 620.0}}],
            },
            {
                "self_ref": "#/texts/5",
                "label": "caption",
                "text": "Table 1: Accuracy on WikiBench.",
                "prov": [{"page_no": 2, "bbox": {"l": 72.0, "t": 540.0, "r": 540.0, "b": 525.0}}],
            },
            {
                "self_ref": "#/texts/6",
                "label": "caption",
                "text": "Figure 1: Pipeline overview.",
                "prov": [{"page_no": 2, "bbox": {"l": 72.0, "t": 340.0, "r": 540.0, "b": 325.0}}],
            },
        ],
        "tables": [
            {
                "self_ref": "#/tables/0",
                "captions": [{"$ref": "#/texts/5"}],
                "prov": [{"page_no": 2, "bbox": {"l": 72.0, "t": 520.0, "r": 540.0, "b": 440.0}}],
                "data": {
                    "grid": [
                        [
                            {"text": "Model", "column_header": True},
                            {"text": "Score | F1", "column_header": True},
                        ],
                        [
                            {"text": "AlphaModel", "column_header": False},
                            {"text": "92.5", "column_header": False},
                        ],
                    ]
                },
            }
        ],
        "pictures": [
            {
                "self_ref": "#/pictures/0",
                "captions": [{"$ref": "#/texts/6"}],
                "prov": [{"page_no": 2, "bbox": {"l": 72.0, "t": 420.0, "r": 540.0, "b": 350.0}}],
            }
        ],
    }


def _sample_convert_payload(
    *, status: str = "success", errors: list[Any] | None = None
) -> dict[str, Any]:
    return {
        "status": status,
        "processing_time": 1.25,
        "errors": [] if errors is None else errors,
        "document": {
            "filename": "paper.pdf",
            "md_content": "# Neural Knowledge Graphs\n\nSynirmos pairs Docling layout extraction with GestaltDB.",
            "text_content": "Neural Knowledge Graphs\nSynirmos pairs Docling layout extraction with GestaltDB.",
            "html_content": "<h1>Neural Knowledge Graphs</h1>",
            "json_content": _sample_docling_json(),
        },
    }


def _captured_pdf(data: bytes = SAMPLE_PDF, name: str = "paper.pdf"):
    at = datetime(2026, 2, 1, tzinfo=UTC)
    return capture_bytes(
        data,
        document=TextDocument(key=SourceKey(source_instance="papers", native_key=name)),
        media_type="application/pdf",
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )


def test_config_from_env_and_secret_safety():
    config = DoclingServeConfig.from_env(
        env={
            "DOCLING_SERVE_URL": "http://127.0.0.1:5001/",
            "DOCLING_SERVE_API_KEY": "super-secret-docling-key",
        }
    )
    assert config.base_url == "http://127.0.0.1:5001"
    assert isinstance(config.api_key, SecretStr)
    assert "super-secret-docling-key" not in repr(config)
    assert config.auth_headers() == {"X-Api-Key": "super-secret-docling-key"}

    opts = DoclingConvertOptions()
    artifact = opts.artifact_spec()
    assert "super-secret-docling-key" not in artifact.model_dump_json()

    with pytest.raises(ValueError, match="HTTP"):
        DoclingServeConfig(base_url="ftp://localhost:5001")
    with pytest.raises(ValueError, match="to_formats"):
        DoclingConvertOptions(to_formats=())


def test_client_construction_is_lazy_and_synirmos_does_not_eager_import():
    def _must_not_call(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Unexpected network call: {request.url}")

    with DoclingServeClient(transport=httpx.MockTransport(_must_not_call)) as client:
        assert client.config.base_url == "http://127.0.0.1:5001"

    with pytest.raises(ValueError, match="either client or transport"):
        DoclingServeClient(
            client=httpx.Client(transport=httpx.MockTransport(_must_not_call)),
            transport=httpx.MockTransport(_must_not_call),
        )

    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, synirmos; assert 'synirmos.integrations.docling' not in sys.modules",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert probe.returncode == 0


def test_health_and_connection_error_guidance():
    def _ok(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health"
        return httpx.Response(200, json={"status": "healthy"})

    with DoclingServeClient(transport=httpx.MockTransport(_ok)) as client:
        assert client.health() == {"status": "healthy"}
        assert client.is_available() is True

    def _offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    with DoclingServeClient(transport=httpx.MockTransport(_offline)) as client:
        assert client.is_available() is False
        with pytest.raises(DoclingConnectionError) as exc_info:
            client.health()
        assert DOCLING_DOCKER_COMMAND in str(exc_info.value)


def test_convert_bytes_and_file_multipart_options_and_headers(tmp_path: Path):
    seen: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["api_key"] = request.headers.get("x-api-key")
        seen["body"] = request.content.decode("latin-1")
        return httpx.Response(200, json=_sample_convert_payload())

    config = DoclingServeConfig(api_key=SecretStr("tok-123"))
    options = DoclingConvertOptions(
        to_formats=("md", "json"),
        from_formats=("pdf",),
        do_ocr=False,
        force_ocr=False,
        ocr_engine="easyocr",
        ocr_lang=("en", "de"),
        pdf_backend="dlparse_v4",
        table_mode="accurate",
    )
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(SAMPLE_PDF)

    with DoclingServeClient(config, transport=httpx.MockTransport(_handler)) as client:
        result = client.convert_file(pdf_path, options=options)

    assert seen["path"] == "/v1/convert/file"
    assert seen["api_key"] == "tok-123"
    assert 'name="to_formats"\r\n\r\nmd' in seen["body"]
    assert 'name="to_formats"\r\n\r\njson' in seen["body"]
    assert 'name="table_mode"\r\n\r\naccurate' in seen["body"]
    assert 'name="ocr_engine"\r\n\r\neasyocr' in seen["body"]
    assert 'name="pdf_backend"\r\n\r\ndlparse_v4' in seen["body"]
    assert result.filename == "paper.pdf"
    assert result.content_digest == content_digest(SAMPLE_PDF)
    assert result.processing_time == 1.25
    assert len(result.pages) == 2
    assert len(result.sections) == 2
    assert result.sections[0].heading == "Neural Knowledge Graphs"
    assert "GestaltDB" in result.sections[0].text
    assert result.sections[1].heading == "Experiments"
    assert len(result.tables) == 1
    assert result.tables[0].caption == "Table 1: Accuracy on WikiBench."
    assert result.tables[0].headers == ("Model", "Score | F1")
    assert result.tables[0].rows == (("AlphaModel", "92.5"),)
    assert "Score \\| F1" in result.tables[0].markdown
    assert len(result.pictures) == 1
    assert result.pictures[0].caption == "Figure 1: Pipeline overview."
    assert result.artifact == options.artifact_spec()
    assert options.options_fingerprint() != DoclingConvertOptions().options_fingerprint()


def test_pdf_to_markdown_and_missing_md_error(tmp_path: Path):
    def _ok(request: httpx.Request) -> httpx.Response:
        assert 'name="to_formats"\r\n\r\nmd' in request.content.decode("latin-1")
        return httpx.Response(200, json=_sample_convert_payload())

    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(SAMPLE_PDF)

    with DoclingServeClient(transport=httpx.MockTransport(_ok)) as client:
        md_from_file = client.pdf_to_markdown(pdf_path)
        md_from_bytes = client.pdf_to_markdown(
            SAMPLE_PDF,
            options=DoclingConvertOptions(to_formats=("json",)),
        )
    assert md_from_file.startswith("# Neural Knowledge Graphs")
    assert md_from_bytes == md_from_file

    def _no_md(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "success", "document": {"filename": "a.pdf"}})

    with DoclingServeClient(transport=httpx.MockTransport(_no_md)) as client:
        with pytest.raises(DoclingConversionError, match="md_content"):
            client.pdf_to_markdown(SAMPLE_PDF)


def test_convert_url_fails_closed_unless_explicitly_enabled():
    seen_payload: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/convert/source"
        seen_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json=_sample_convert_payload())

    with DoclingServeClient(transport=httpx.MockTransport(_handler)) as default_client:
        with pytest.raises(DoclingError, match="allow_remote_urls"):
            default_client.convert_url("https://example.org/paper.pdf")

    opt_in = DoclingServeConfig(allow_remote_urls=True)
    with DoclingServeClient(opt_in, transport=httpx.MockTransport(_handler)) as client:
        with pytest.raises(ValueError, match="HTTP"):
            client.convert_url("file:///etc/passwd")
        result = client.convert_url("https://example.org/paper.pdf")
    assert result.content_digest is None
    assert seen_payload["sources"] == [{"kind": "http", "url": "https://example.org/paper.pdf"}]
    assert seen_payload["options"]["to_formats"] == ["md", "json"]


def test_size_limits_file_guards_and_error_responses(tmp_path: Path):
    config = DoclingServeConfig(max_file_bytes=16)
    with DoclingServeClient(
        config, transport=httpx.MockTransport(lambda _r: httpx.Response(200))
    ) as client:
        with pytest.raises(DoclingSizeLimitError):
            client.convert_bytes(b"x" * 17)
        with pytest.raises(DoclingSizeLimitError):
            client.chunk_bytes(b"x" * 17)
        with pytest.raises(ValueError, match="empty"):
            client.convert_bytes(b"")
        with pytest.raises(TypeError, match="bytes"):
            client.convert_bytes("not-bytes")  # type: ignore[arg-type]
        with pytest.raises(FileNotFoundError):
            client.convert_file(tmp_path / "missing.pdf")

        big_file = tmp_path / "big.pdf"
        big_file.write_bytes(b"x" * 20)
        with pytest.raises(DoclingSizeLimitError):
            client.convert_file(big_file)

        empty_file = tmp_path / "empty.pdf"
        empty_file.write_bytes(b"")
        with pytest.raises(ValueError, match="empty"):
            client.convert_file(empty_file)

        target = tmp_path / "real.pdf"
        target.write_bytes(b"%PDF")
        link = tmp_path / "link.pdf"
        link.symlink_to(target)
        with pytest.raises(ValueError, match="symlink"):
            client.convert_file(link)

    with DoclingServeClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(422, json={"detail": "bad form"}))
    ) as client:
        with pytest.raises(DoclingConversionError, match="bad form") as exc:
            client.convert_bytes(SAMPLE_PDF)
        assert exc.value.status_code == 422

    with DoclingServeClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="not-json"))
    ) as client:
        with pytest.raises(DoclingConversionError, match="non-JSON"):
            client.convert_bytes(SAMPLE_PDF)

    with DoclingServeClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={"status": "failure", "errors": [{"error_message": "corrupt pdf"}]},
            )
        )
    ) as client:
        with pytest.raises(DoclingConversionError, match="corrupt pdf") as exc:
            client.convert_bytes(SAMPLE_PDF)
        assert exc.value.errors == ("corrupt pdf",)


def test_parse_docling_document_table_cells_and_headingless_fallback():
    pages, sections, tables, pictures = parse_docling_document(
        {
            "texts": [
                {"self_ref": "#/texts/0", "label": "text", "text": "Standalone body paragraph."}
            ],
            "tables": [
                {
                    "self_ref": "#/tables/0",
                    "data": {
                        "num_rows": 2,
                        "num_cols": 2,
                        "table_cells": [
                            {"start_row_offset_idx": 0, "start_col_offset_idx": 0, "text": "Key"},
                            {"start_row_offset_idx": 0, "start_col_offset_idx": 1, "text": "Val"},
                            {"start_row_offset_idx": 1, "start_col_offset_idx": 0, "text": "A"},
                            {"start_row_offset_idx": 1, "start_col_offset_idx": 1, "text": "1"},
                        ],
                    },
                }
            ],
        }
    )
    assert pages == ()
    assert len(sections) == 1
    assert sections[0].heading == "Document"
    assert sections[0].text == "Standalone body paragraph."
    assert tables[0].headers == ("Key", "Val")
    assert tables[0].rows == (("A", "1"),)
    assert "| Key | Val |" in tables[0].markdown
    assert pictures == ()
    assert render_markdown_table((), ()) == ""

    box = DoclingBoundingBox(
        page=3, left=10.0, top=20.0, right=30.0, bottom=40.0, coord_origin="TOPLEFT"
    )
    assert box.locator("#/texts/0") == "#/texts/0@page:3:bbox:10.0,20.0,30.0,40.0"
    assert box.to_metadata()["page"] == 3


def test_chunk_bytes_and_chunk_file_hybrid_and_hierarchical(tmp_path: Path):
    seen_paths: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "chunks": [
                    {
                        "filename": "paper.pdf",
                        "chunk_index": 0,
                        "text": "Intro text about Synirmos.",
                        "raw_text": "Intro text about Synirmos.",
                        "num_tokens": 12,
                        "headings": ["1. Introduction"],
                        "page_numbers": [1],
                        "metadata": {"doc_items": ["#/texts/1"]},
                    },
                    {
                        "filename": "paper.pdf",
                        "chunk_index": 1,
                        "text": "More intro details.",
                        "headings": ["1. Introduction"],
                        "page_numbers": [1, 2],
                    },
                ]
            },
        )

    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(SAMPLE_PDF)
    with DoclingServeClient(transport=httpx.MockTransport(_handler)) as client:
        hybrid = client.chunk_file(
            pdf_path,
            options=DoclingChunkOptions(
                strategy="hybrid",
                max_tokens=256,
                include_raw_text=True,
                convert=DoclingConvertOptions(do_ocr=False),
            ),
        )
        hierarchical = client.chunk_bytes(
            SAMPLE_PDF,
            options=DoclingChunkOptions(strategy="hierarchical"),
        )

    assert seen_paths == ["/v1/chunk/hybrid/file", "/v1/chunk/hierarchical/file"]
    assert len(hybrid) == 2
    assert hybrid[0].locator == "chunk:0:pages:1"
    assert hybrid[1].locator == "chunk:1:pages:1,2"
    assert hybrid[0].doc_items == ("#/texts/1",)
    assert len(hierarchical) == 2
    assert DoclingChunk(index=4, text="No page").locator == "chunk:4"

    with DoclingServeClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"unexpected": []}))
    ) as client:
        with pytest.raises(DoclingConversionError, match="chunks"):
            client.chunk_bytes(SAMPLE_PDF)


def test_enrichment_adapters_and_knowledge_base_end_to_end(tmp_path: Path):
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/convert/file":
            return httpx.Response(
                200,
                json=_sample_convert_payload(
                    status="partial_success",
                    errors=[{"error_message": "OCR skipped on page 2"}],
                ),
            )
        if request.url.path == "/v1/chunk/hybrid/file":
            return httpx.Response(
                200,
                json={
                    "chunks": [
                        {
                            "chunk_index": 0,
                            "text": "AlphaModel is evaluated on WikiBench.",
                            "headings": ["Experiments"],
                            "page_numbers": [2],
                        },
                        {
                            "chunk_index": 1,
                            "text": "WikiBench contains 10k graphs.",
                            "headings": ["Experiments"],
                            "page_numbers": [2],
                        },
                    ]
                },
            )
        return httpx.Response(404)

    ontology = Ontology.from_dict(
        {
            "entities": {"Method": {}, "Dataset": {}},
            "relations": {"EVALUATED_ON": {"domain": "Method", "range": "Dataset"}},
        }
    )

    def _extractor(passage, _schema, _context):
        text = passage.text
        entities = []
        relations = []
        if "AlphaModel" in text:
            entities.append({"name": "AlphaModel", "label": "Method", "quote": "AlphaModel"})
        if "WikiBench" in text:
            entities.append({"name": "WikiBench", "label": "Dataset", "quote": "WikiBench"})
        if "AlphaModel" in text and "WikiBench" in text:
            relations.append(
                {
                    "subject": "AlphaModel",
                    "predicate": "EVALUATED_ON",
                    "object": "WikiBench",
                    "quote": text.splitlines()[0],
                }
            )
        return {"entities": entities, "relations": relations}

    captured = _captured_pdf()
    with DoclingServeClient(transport=httpx.MockTransport(_handler)) as client:
        # Direct enrichment of a pre-converted result
        result = client.convert_bytes(SAMPLE_PDF, filename="paper.pdf")
        batch = parse_enriched(
            result,
            enrich_docling,
            source_instance="papers",
            revision_id="rev-1",
        )
        assert batch.parser_artifact == result.artifact
        assert "docling-partial-conversion" in batch.diagnostics
        assert all(isinstance(p, NativePassage) for p in batch.passages)
        assert any("@page:2:bbox:" in p.locator for p in batch.passages)

        # Fallback markdown-only result (no json_content)
        md_only = result.model_copy(update={"sections": (), "tables": (), "pictures": ()})
        md_batch = parse_enriched(
            md_only,
            enrich_docling,
            source_instance="papers",
            revision_id="rev-md",
        )
        assert len(md_batch.passages) == 1
        assert md_batch.passages[0].locator == "docling:markdown"

        # Chunk enrichment deduplicates shared section headings cleanly
        chunk_batch = parse_enriched(captured, docling_chunk_parser(client))
        section_entities = [e for e in chunk_batch.entities if e.label == "Section"]
        assert len(section_entities) == 1
        assert len(chunk_batch.passages) == 2

        # End-to-end KnowledgeBase ingestion with docling_parser + domain Pipeline
        with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
            report = kb.ingest(
                captured,
                parser=docling_parser(client),
                pipeline=Pipeline(extractor=_extractor),
                metadata={"topic": "kg"},
            )
            assert report.entities >= 5
            assert report.relationships >= 4
            assert report.passages == 4
            assert "docling-partial-conversion" in report.diagnostics

            structure = kb.cypher(
                "MATCH (d:Document)-[r]->(child) RETURN type(r) AS rel ORDER BY rel"
            )
            assert [row["rel"] for row in structure] == [
                "HAS_FIGURE",
                "HAS_SECTION",
                "HAS_SECTION",
                "HAS_TABLE",
            ]

            extracted = kb.cypher(
                "MATCH (m:Method)-[:EVALUATED_ON]->(d:Dataset) RETURN m.name AS m, d.name AS d"
            )
            assert list(extracted) == [{"m": "AlphaModel", "d": "WikiBench"}]

            answer = kb.retrieve("WikiBench", mode="graph")
            assert len(answer.passages) + len(answer.entities) >= 1

        # Type guards and remaining source types on parser factories
        pdf_file = tmp_path / "paper.pdf"
        pdf_file.write_bytes(SAMPLE_PDF)
        from_path = parse_enriched(
            pdf_file,
            docling_parser(client),
            source_instance="papers",
            revision_id="rev-path",
        )
        assert from_path.parser_artifact is not None
        from_result = parse_enriched(
            result,
            docling_parser(client),
            source_instance="papers",
            revision_id="rev-result",
        )
        assert len(from_result.passages) == 4
        chunks_from_path = parse_enriched(
            pdf_file,
            docling_chunk_parser(client),
            source_instance="papers",
            revision_id="rev-chunk-path",
        )
        assert len(chunks_from_path.passages) == 2

        with pytest.raises(TypeError, match="docling_parser"):
            parse_enriched(123, docling_parser(client), source_instance="x", revision_id="1")  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="docling_chunk_parser"):
            parse_enriched(123, docling_chunk_parser(client), source_instance="x", revision_id="1")  # type: ignore[arg-type]

        # Sequence[DoclingChunk] input to docling_chunk_parser and enrich_docling_chunks
        direct_chunks = client.chunk_bytes(SAMPLE_PDF, filename="paper.pdf")
        seq_batch = parse_enriched(
            direct_chunks,
            docling_chunk_parser(client),
            source_instance="papers",
            revision_id="rev-chunks",
        )
        assert len(seq_batch.passages) == 2
        direct_batch = parse_enriched(
            (
                DoclingChunk(
                    index=0, text="Headingless chunk", num_tokens=3, doc_items=("#/texts/0",)
                ),
            ),
            lambda src, out: enrich_docling_chunks(src, out, filename="paper.pdf"),
            source_instance="papers",
            revision_id="rev-chunks-2",
        )
        assert len(direct_batch.passages) == 1
        assert direct_batch.passages[0].metadata.to_dict()["num_tokens"] == 3


def test_defensive_document_and_client_edge_cases():
    # Empty / None document JSON
    assert parse_docling_document(None) == ((), (), (), ())
    assert parse_docling_document({}) == ((), (), (), ())

    # Malformed entries, string captions, non-grid tables, missing bboxes
    pages, sections, tables, pictures = parse_docling_document(
        {
            "pages": {
                "bad": "skip",
                "0": {"page_no": 0},
                "2": {"page_no": 2, "size": {"width": 100}},
            },
            "texts": [
                "not-a-dict",
                {"label": "text", "text": "   "},
                {"label": "section_header", "text": "Only Heading"},
            ],
            "tables": [
                "bad",
                {
                    "self_ref": "#/tables/0",
                    "captions": ["Inline caption"],
                    "data": {"grid": [["A", "B"]]},
                },
                {"self_ref": "#/tables/1", "data": {}},
            ],
            "pictures": ["bad", {"self_ref": "#/pictures/0", "captions": [{"text": "Fig A"}]}],
        }
    )
    assert len(pages) == 1 and pages[0].page_no == 2
    assert len(sections) == 1 and sections[0].text == ""
    assert tables[0].caption == "Inline caption"
    assert tables[1].markdown == ""
    assert pictures[0].caption == "Fig A"

    # Non-dict JSON, missing document, plain-text HTTP 500, chunk input validation
    with DoclingServeClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=["not-a-dict"]))
    ) as client:
        with pytest.raises(DoclingConversionError, match="unexpected JSON"):
            client.health()

    with DoclingServeClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="server crash"))
    ) as client:
        with pytest.raises(DoclingConversionError, match="server crash"):
            client.convert_bytes(SAMPLE_PDF, filename="report.unknownext")

    with DoclingServeClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"status": "success"}))
    ) as client:
        with pytest.raises(DoclingConversionError, match="document"):
            client.convert_bytes(SAMPLE_PDF)
        with pytest.raises(TypeError, match="bytes"):
            client.chunk_bytes("not-bytes")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="empty"):
            client.chunk_bytes(b"")
        with pytest.raises(ValueError, match="blank"):
            client.convert_bytes(SAMPLE_PDF, filename="   ")


def test_docling_conversion_cache_keys_version_options_and_skips_partial(tmp_path: Path):
    from synirmos import KnowledgeBase, Ontology, Pipeline
    from synirmos.integrations.docling import (
        DOCLING_WRAPPER_CACHE_VERSION,
        DoclingConversionCache,
        docling_conversion_cache_key,
    )

    cache_dir = tmp_path / "docling-cache"
    calls = 0

    def _ok_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_sample_convert_payload())

    # 1) First call populates cache; second call (even with renamed file & offline transport) hits!
    cache = DoclingConversionCache(cache_dir)
    with DoclingServeClient(transport=httpx.MockTransport(_ok_handler), cache=cache) as client:
        first = client.convert_bytes(SAMPLE_PDF, filename="paper.pdf")
        assert calls == 1
        assert client.last_conversion_cached is False
        assert first.filename == "paper.pdf"

    def _offline(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("docling offline")

    with DoclingServeClient(transport=httpx.MockTransport(_offline), cache=cache) as offline_client:
        second = offline_client.convert_bytes(SAMPLE_PDF, filename="renamed_paper.pdf")
        assert offline_client.last_conversion_cached is True
        assert second.filename == "renamed_paper.pdf"
        assert second.content_digest == first.content_digest
        assert len(second.sections) == len(first.sections)

    # 2) Options change, wrapper_version bump, and server_version bump all miss cleanly
    default_opts = DoclingConvertOptions()
    accurate_opts = DoclingConvertOptions(table_mode="accurate")
    assert first.content_digest is not None
    k_default = docling_conversion_cache_key(first.content_digest, default_opts)
    k_accurate = docling_conversion_cache_key(first.content_digest, accurate_opts)
    k_v2 = docling_conversion_cache_key(
        first.content_digest,
        default_opts,
        wrapper_version=f"{DOCLING_WRAPPER_CACHE_VERSION}.next",
    )
    k_srv = docling_conversion_cache_key(
        first.content_digest, default_opts, server_version="v1.35.0-cpu"
    )
    assert len({k_default, k_accurate, k_v2, k_srv}) == 4

    v2_cache = DoclingConversionCache(cache_dir, wrapper_version="2")
    assert v2_cache.get(first.content_digest, default_opts) is None

    # 3) use_cache=False forces a fresh conversion & refreshes the entry
    with DoclingServeClient(transport=httpx.MockTransport(_ok_handler), cache=cache) as client:
        client.convert_bytes(SAMPLE_PDF, filename="paper_v1.pdf", use_cache=False)
        assert calls == 2
        assert client.last_conversion_cached is False

    # 4) partial_success / errors are NOT cached by default so broken conversions never poison cache
    partial_dir = tmp_path / "partial-cache"
    partial_payload = _sample_convert_payload()
    partial_payload["status"] = "partial_success"
    partial_payload["errors"] = [{"error_message": "CUDA out of memory on page 2"}]
    partial_cache = DoclingConversionCache(partial_dir)
    with DoclingServeClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=partial_payload)),
        cache=partial_cache,
    ) as client:
        partial_res = client.convert_bytes(SAMPLE_PDF, filename="partial.pdf")
        assert partial_res.status == "partial_success"
        assert partial_cache.stats()["entries"] == 0
        assert partial_cache.stats()["skipped"] == 1

    # 5) Corrupted cache JSON fails closed as a miss and self-heals on next write
    entry_file = next(cache_dir.glob("*.json"))
    entry_file.write_text("{not-valid-json", encoding="utf-8")
    assert cache.get(first.content_digest, default_opts) is None
    with DoclingServeClient(transport=httpx.MockTransport(_ok_handler), cache=cache) as client:
        client.convert_bytes(SAMPLE_PDF, filename="healed.pdf")
        assert calls == 3
    assert cache.get(first.content_digest, default_opts) is not None

    # 6) Across two distinct resumable run_ids and different batch sizes, KnowledgeBase reuses cache!
    pdf_path = tmp_path / "titans.pdf"
    pdf_path.write_bytes(SAMPLE_PDF)
    ontology = Ontology.from_dict({"entities": {"Service": {}}, "relations": {}})
    run_calls = 0

    def _counting_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal run_calls
        run_calls += 1
        return httpx.Response(200, json=_sample_convert_payload())

    kb_cache = DoclingConversionCache(tmp_path / "kb-docling-cache")
    with (
        KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb,
        DoclingServeClient(
            transport=httpx.MockTransport(_counting_handler), cache=kb_cache
        ) as client,
    ):
        r1 = kb.ingest_docling_resumable(
            pdf_path,
            client,
            run_id="run-alpha",
            base_revision_id="rev:alpha",
            max_pages_per_batch=10,
            pipeline=Pipeline(extractor=None),
        )
        r2 = kb.ingest_docling_resumable(
            pdf_path,
            client,
            run_id="run-beta",
            base_revision_id="rev:beta",
            max_pages_per_batch=2,
            pipeline=Pipeline(extractor=None),
        )
        assert run_calls == 1
        assert r1.conversion_reused is False
        assert r2.conversion_reused is True
        assert kb_cache.stats()["hits"] >= 1
        assert kb_cache.invalidate(first.content_digest, default_opts) is True
        assert kb_cache.clear() == 0
