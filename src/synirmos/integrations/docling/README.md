# Docling Integration (`synirmos.integrations.docling`)

Convert PDFs, Office documents, and images into Markdown, structured `DoclingDocument` layout elements (sections, tables, figures, page bounding boxes), and structure-aware chunks — then stream them directly into a Synirmos `KnowledgeBase` with honest page/bounding-box provenance.

This integration uses Synirmos's core `httpx` and `pydantic` dependencies and requires **no additional Python packages**.

## Prerequisite: run `docling-serve-cpu` locally

Local Docling inference on CPU requires a running `docling-serve-cpu` container listening on port `5001`:

```bash
docker run -p 5001:5001 ghcr.io/docling-project/docling-serve-cpu
```

Once started, verify the server is healthy (and browse its OpenAPI docs at `http://127.0.0.1:5001/docs`):

```bash
curl http://127.0.0.1:5001/health
```

> **Note:** Constructing `DoclingServeClient()` never makes network requests on its own. Calls only hit `http://127.0.0.1:5001` (or `DOCLING_SERVE_URL`) when you explicitly call `health()`, `is_available()`, `convert_*()`, `pdf_to_markdown()`, or `chunk_*()`. If the container is not running, the client raises `DoclingConnectionError` with the exact Docker command above.

### Configuration & environment variables

Use `DoclingServeConfig` directly or load from the environment with `DoclingServeConfig.from_env()`:

- `DOCLING_SERVE_URL` — base URL of the server (default: `http://127.0.0.1:5001`).
- `DOCLING_SERVE_API_KEY` — optional API key sent as `X-Api-Key` (stored in `SecretStr` and excluded from `ArtifactSpec` fingerprints and logs).
- `max_file_bytes` — explicit upper bound on uploaded files (default: 50 MiB).
- `allow_remote_urls` — defaults to `False` (fail-closed); set `True` only when you explicitly want `convert_url(...)` to ask `docling-serve` to fetch an HTTP(S) document.

## Usage

### 1. PDF to Markdown

```python
from synirmos.integrations.docling import DoclingServeClient

with DoclingServeClient() as docling:
    assert docling.is_available()
    markdown = docling.pdf_to_markdown("paper.pdf")
    print(markdown)
```

### 2. Structured `DoclingDocument` layout (sections, tables, figures, bounding boxes)

```python
from synirmos.integrations.docling import DoclingConvertOptions, DoclingServeClient

options = DoclingConvertOptions(
    to_formats=("md", "json"),
    table_mode="accurate",
    do_ocr=True,
)

with DoclingServeClient() as docling:
    result = docling.convert_file("paper.pdf", options=options)

print("Pages:", len(result.pages))
for section in result.sections:
    print(f"H{section.level} {section.heading} (pages {section.pages})")
for table in result.tables:
    print(table.caption or table.ref)
    print(table.markdown)
for figure in result.pictures:
    print(figure.ref, figure.caption, figure.pages)
```

### 3. Structure-aware server-side chunking (`hybrid` / `hierarchical`)

```python
from synirmos.integrations.docling import DoclingChunkOptions, DoclingServeClient

with DoclingServeClient() as docling:
    chunks = docling.chunk_file(
        "paper.pdf",
        options=DoclingChunkOptions(strategy="hybrid", max_tokens=512),
    )

for chunk in chunks:
    print(chunk.locator, chunk.headings, chunk.num_tokens)
```

### 4. Ingest a PDF directly into Synirmos `KnowledgeBase`

`docling_parser(client)` and `docling_chunk_parser(client)` plug directly into `KnowledgeBase.ingest(...)` and `parse_enriched(...)`. They emit `Document`, `Section`, `Table`, and `Figure` entities linked by `HAS_SECTION`, `HAS_TABLE`, and `HAS_FIGURE`, plus `NativePassage` items anchored to Docling page/bounding-box locators (never fabricated UTF-8 byte spans in binary PDFs) and deterministic `ArtifactSpec` fingerprints:

```python
from datetime import UTC, datetime

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.integrations.docling import DoclingServeClient, docling_parser
from synirmos.sources.text_document import capture_bytes

at = datetime.now(UTC)
with open("paper.pdf", "rb") as fh:
    captured = capture_bytes(
        fh.read(),
        document=TextDocument(key=SourceKey(source_instance="papers", native_key="paper.pdf")),
        media_type="application/pdf",
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )

with DoclingServeClient() as docling, KnowledgeBase.open("./knowledge") as kb:
    report = kb.ingest(captured, parser=docling_parser(docling))
    print(report.entities, report.relationships, report.passages)
    answer = kb.retrieve("evaluation benchmark", mode="graph")
    print(answer.to_markdown())
```

Pass `pipeline=Pipeline(extractor=..., ontology=...)` to extract domain entities and relations across the Docling passages in the same ingestion call.

## Offline runnable example

Run the bundled offline example (uses a mocked `docling-serve` transport by default, or pass `--live path/to/file.pdf` when `docling-serve-cpu` is running):

```bash
uv run python examples/onto_kg/docling_pdf.py
uv run python examples/onto_kg/docling_pdf.py --live paper.pdf
```
