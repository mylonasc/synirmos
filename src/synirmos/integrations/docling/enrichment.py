"""Synirmos ``Enricher`` adapters for Docling conversions and chunks."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ...core.contracts import ArtifactSpec, content_digest
from ...parsing.enrichment import Enricher, Enrichment
from ...sources.text_document import CapturedDocument
from .client import DoclingServeClient
from .models import (
    DoclingBoundingBox,
    DoclingChunk,
    DoclingChunkOptions,
    DoclingConversionResult,
    DoclingConvertOptions,
)

__all__ = [
    "docling_batches",
    "docling_chunk_parser",
    "docling_parser",
    "enrich_docling",
    "enrich_docling_batches",
    "enrich_docling_chunks",
]

DoclingSource = Path | str | CapturedDocument | DoclingConversionResult
DoclingChunkSource = Path | str | CapturedDocument | Sequence[DoclingChunk]


def enrich_docling(
    result: DoclingConversionResult,
    out: Enricher,
    *,
    document_key: str | None = None,
) -> None:
    """Emit structured document entities and honest native passages into ``out``.

    Binary documents such as PDFs do not have UTF-8 character byte offsets in
    the original file; all emitted passages therefore use
    :meth:`Enricher.native_passage` anchored to Docling layout references and
    page bounding boxes rather than fabricated byte spans.
    """
    out.describe_parser(result.artifact)
    doc_key = (document_key or result.filename).strip() or result.filename
    doc_meta: dict[str, Any] = {
        "filename": result.filename,
        "source_kind": "docling",
        "page_count": len(result.pages),
    }
    if result.content_digest is not None:
        doc_meta["content_digest"] = result.content_digest
    root = out.entity("Document", key=doc_key, evidence="docling:root", metadata=doc_meta)

    if result.sections:
        _emit_sections(result, out, root=root, doc_key=doc_key)
    else:
        fallback_text = (result.markdown or result.text or "").strip()
        if fallback_text:
            out.native_passage(
                fallback_text,
                owner=root,
                locator="docling:markdown",
                metadata={"element_kind": "document", "filename": result.filename},
            )

    _emit_tables(result, out, root=root, doc_key=doc_key)
    _emit_pictures(result, out, root=root, doc_key=doc_key)

    if result.errors:
        out.note("docling-partial-conversion")


def enrich_docling_batches(
    result: DoclingConversionResult,
    *,
    source_instance: str,
    base_revision_id: str,
    document_key: str | None = None,
    max_pages_per_batch: int = 10,
) -> list[Enrichment]:
    """Split a multi-page Docling conversion into page-bounded :class:`Enrichment` batches.

    Each batch anchors its sections, tables, and figures to the same canonical
    ``Document`` entity key while using a deterministic per-page-range
    ``revision_id``, keeping large PDFs comfortably inside default
    :class:`synirmos.core.graph.WriteLimits` without re-converting the PDF.
    """
    if type(max_pages_per_batch) is not int or max_pages_per_batch < 1:
        raise ValueError("max_pages_per_batch must be a positive integer")

    doc_key = (document_key or result.filename).strip() or result.filename
    if not (result.sections or result.tables or result.pictures):
        out = Enricher(source_instance, base_revision_id)
        enrich_docling(result, out, document_key=doc_key)
        return [out.finish()]

    def _bucket(pages: Sequence[int]) -> int:
        first_page = min(pages) if pages else 1
        return max(0, (first_page - 1) // max_pages_per_batch)

    buckets: dict[int, tuple[list[Any], list[Any], list[Any]]] = {}
    for sec in result.sections:
        buckets.setdefault(_bucket(sec.pages), ([], [], []))[0].append(sec)
    for tbl in result.tables:
        buckets.setdefault(_bucket(tbl.pages), ([], [], []))[1].append(tbl)
    for pic in result.pictures:
        buckets.setdefault(_bucket(pic.pages), ([], [], []))[2].append(pic)

    doc_meta: dict[str, Any] = {
        "filename": result.filename,
        "source_kind": "docling",
        "page_count": len(result.pages),
    }
    if result.content_digest is not None:
        doc_meta["content_digest"] = result.content_digest

    batches: list[Enrichment] = []
    for bucket_idx in sorted(buckets):
        sec_items, tbl_items, pic_items = buckets[bucket_idx]
        start_page = bucket_idx * max_pages_per_batch + 1
        end_page = start_page + max_pages_per_batch - 1
        batch_rev = (
            base_revision_id
            if len(buckets) == 1
            else f"{base_revision_id}:pages-{start_page}-{end_page}"
        )
        out = Enricher(source_instance, batch_rev)
        out.describe_parser(result.artifact)
        root = out.entity("Document", key=doc_key, evidence="docling:root", metadata=doc_meta)
        _emit_sections(result, out, root=root, doc_key=doc_key, sections=sec_items)
        _emit_tables(result, out, root=root, doc_key=doc_key, tables=tbl_items)
        _emit_pictures(result, out, root=root, doc_key=doc_key, pictures=pic_items)
        if result.errors:
            out.note("docling-partial-conversion")
        batches.append(out.finish())
    return batches


def docling_batches(
    source: DoclingSource,
    client: DoclingServeClient,
    *,
    options: DoclingConvertOptions | None = None,
    document_key: str | None = None,
    source_instance: str | None = None,
    base_revision_id: str | None = None,
    max_pages_per_batch: int = 10,
) -> tuple[DoclingConversionResult, list[Enrichment]]:
    """Convert once via Docling and return ``(result, page_batches)`` for bounded ingestion."""
    if isinstance(source, DoclingConversionResult):
        result = source
        resolved_source = source_instance or "docling:result"
        resolved_rev = base_revision_id or f"docling:{result.content_digest or result.filename}"
        resolved_key = document_key or result.filename
    elif isinstance(source, CapturedDocument):
        name = Path(source.revision.document.key.native_key).name or "document.pdf"
        result = client.convert_bytes(
            source.data,
            filename=name,
            media_type=source.revision.media_type,
            options=options,
        )
        resolved_source = source_instance or source.revision.document.key.source_instance
        resolved_rev = base_revision_id or source.revision.revision_id
        resolved_key = document_key or source.revision.document.document_id
    elif isinstance(source, (Path, str)):
        file_path = Path(source)
        result = client.convert_file(file_path, options=options)
        resolved_source = source_instance or "docling:file"
        resolved_rev = base_revision_id or f"docling:{result.content_digest or file_path.name}"
        resolved_key = document_key or file_path.name
    else:
        raise TypeError(
            "docling_batches expects a file path, CapturedDocument, or DoclingConversionResult"
        )
    batches = enrich_docling_batches(
        result,
        source_instance=resolved_source,
        base_revision_id=resolved_rev,
        document_key=resolved_key,
        max_pages_per_batch=max_pages_per_batch,
    )
    return result, batches


def enrich_docling_chunks(
    chunks: Sequence[DoclingChunk],
    out: Enricher,
    *,
    filename: str,
    document_key: str | None = None,
    content_digest_value: str | None = None,
    artifact: ArtifactSpec | None = None,
) -> None:
    """Emit ``Document``/``Section`` entities and ``NativePassage`` chunks into ``out``."""
    if artifact is not None:
        out.describe_parser(artifact)
    doc_key = (document_key or filename).strip() or filename
    doc_meta: dict[str, Any] = {"filename": filename, "source_kind": "docling"}
    if content_digest_value is not None:
        doc_meta["content_digest"] = content_digest_value
    root = out.entity("Document", key=doc_key, evidence="docling:root", metadata=doc_meta)

    section_ids: dict[str, str] = {}
    for chunk in chunks:
        owner = root
        if chunk.headings:
            heading_path = " > ".join(chunk.headings)
            if heading_path not in section_ids:
                sec_evidence = f"docling:section:{len(section_ids)}"
                sec_id = out.entity(
                    "Section",
                    key=f"{doc_key}:section:{heading_path}",
                    evidence=sec_evidence,
                    metadata={
                        "heading": chunk.headings[-1],
                        "heading_path": list(chunk.headings),
                        "level": len(chunk.headings),
                    },
                )
                out.relate(root, "HAS_SECTION", sec_id, evidence=sec_evidence)
                section_ids[heading_path] = sec_id
            owner = section_ids[heading_path]
        passage_meta: dict[str, Any] = {
            "element_kind": "chunk",
            "chunk_index": chunk.index,
            "filename": chunk.filename or filename,
        }
        if chunk.headings:
            passage_meta["headings"] = list(chunk.headings)
        if chunk.pages:
            passage_meta["pages"] = list(chunk.pages)
        if chunk.num_tokens is not None:
            passage_meta["num_tokens"] = chunk.num_tokens
        if chunk.doc_items:
            passage_meta["doc_items"] = list(chunk.doc_items)
        out.native_passage(
            chunk.text,
            owner=owner,
            locator=chunk.locator,
            metadata=passage_meta,
        )


def docling_parser(
    client: DoclingServeClient,
    *,
    options: DoclingConvertOptions | None = None,
) -> Callable[[DoclingSource, Enricher], None]:
    """Return a joint Synirmos parser backed by :class:`DoclingServeClient`.

    The returned parser accepts a local file path, a :class:`CapturedDocument`,
    or a pre-converted :class:`DoclingConversionResult`, and can be passed
    directly to :func:`synirmos.enrichment.parse_enriched` or
    :meth:`synirmos.KnowledgeBase.ingest`.
    """

    def _parse(source: DoclingSource, out: Enricher) -> None:
        if isinstance(source, DoclingConversionResult):
            enrich_docling(source, out)
            return
        if isinstance(source, CapturedDocument):
            name = Path(source.revision.document.key.native_key).name or "document.pdf"
            result = client.convert_bytes(
                source.data,
                filename=name,
                media_type=source.revision.media_type,
                options=options,
            )
            enrich_docling(result, out, document_key=source.revision.document.document_id)
            return
        if isinstance(source, (Path, str)):
            result = client.convert_file(source, options=options)
            enrich_docling(result, out)
            return
        raise TypeError(
            "docling_parser expects a file path, CapturedDocument, or DoclingConversionResult"
        )

    return _parse


def docling_chunk_parser(
    client: DoclingServeClient,
    *,
    options: DoclingChunkOptions | None = None,
) -> Callable[[DoclingChunkSource, Enricher], None]:
    """Return a joint Synirmos parser using Docling's server-side chunkers."""
    resolved_options = DoclingChunkOptions() if options is None else options

    def _parse(source: DoclingChunkSource, out: Enricher) -> None:
        artifact = resolved_options.artifact_spec()
        if isinstance(source, CapturedDocument):
            name = Path(source.revision.document.key.native_key).name or "document.pdf"
            chunks = client.chunk_bytes(
                source.data,
                filename=name,
                media_type=source.revision.media_type,
                options=resolved_options,
            )
            enrich_docling_chunks(
                chunks,
                out,
                filename=name,
                document_key=source.revision.document.document_id,
                content_digest_value=content_digest(source.data),
                artifact=artifact,
            )
            return
        if isinstance(source, (Path, str)):
            file_path = Path(source)
            chunks = client.chunk_file(file_path, options=resolved_options)
            enrich_docling_chunks(
                chunks,
                out,
                filename=file_path.name,
                artifact=artifact,
            )
            return
        if isinstance(source, Sequence) and not isinstance(source, (str, bytes)):
            chunks_tuple = tuple(source)
            name = (
                chunks_tuple[0].filename
                if chunks_tuple and chunks_tuple[0].filename
                else "document.pdf"
            )
            enrich_docling_chunks(
                chunks_tuple,
                out,
                filename=name,
                artifact=artifact,
            )
            return
        raise TypeError(
            "docling_chunk_parser expects a file path, CapturedDocument, or Sequence[DoclingChunk]"
        )

    return _parse


def _emit_sections(
    result: DoclingConversionResult,
    out: Enricher,
    *,
    root: str,
    doc_key: str,
    sections: Sequence[Any] | None = None,
) -> None:
    for section in result.sections if sections is None else sections:
        locator = _element_locator(section.ref, section.bboxes)
        meta: dict[str, Any] = {
            "heading": section.heading,
            "level": section.level,
            "filename": result.filename,
        }
        if section.pages:
            meta["pages"] = list(section.pages)
        _attach_first_bbox(meta, section.bboxes)
        sec_id = out.entity(
            "Section",
            key=f"{doc_key}:{section.ref}",
            evidence=locator,
            metadata=meta,
        )
        out.relate(root, "HAS_SECTION", sec_id, evidence=locator)
        if section.text.strip():
            out.native_passage(
                section.text.strip(),
                owner=sec_id,
                locator=locator,
                metadata={**meta, "element_kind": "section"},
            )


def _emit_tables(
    result: DoclingConversionResult,
    out: Enricher,
    *,
    root: str,
    doc_key: str,
    tables: Sequence[Any] | None = None,
) -> None:
    for table in result.tables if tables is None else tables:
        locator = _element_locator(table.ref, table.bboxes)
        meta: dict[str, Any] = {
            "filename": result.filename,
            "row_count": len(table.rows),
            "col_count": len(table.headers),
        }
        if table.caption:
            meta["caption"] = table.caption
        if table.pages:
            meta["pages"] = list(table.pages)
        _attach_first_bbox(meta, table.bboxes)
        table_id = out.entity(
            "Table",
            key=f"{doc_key}:{table.ref}",
            evidence=locator,
            metadata=meta,
        )
        out.relate(root, "HAS_TABLE", table_id, evidence=locator)
        body_parts = [part for part in (table.caption, table.markdown) if part and part.strip()]
        if body_parts:
            out.native_passage(
                "\n\n".join(body_parts),
                owner=table_id,
                locator=locator,
                metadata={**meta, "element_kind": "table"},
            )


def _emit_pictures(
    result: DoclingConversionResult,
    out: Enricher,
    *,
    root: str,
    doc_key: str,
    pictures: Sequence[Any] | None = None,
) -> None:
    for picture in result.pictures if pictures is None else pictures:
        locator = _element_locator(picture.ref, picture.bboxes)
        meta: dict[str, Any] = {"filename": result.filename}
        if picture.caption:
            meta["caption"] = picture.caption
        if picture.pages:
            meta["pages"] = list(picture.pages)
        _attach_first_bbox(meta, picture.bboxes)
        fig_id = out.entity(
            "Figure",
            key=f"{doc_key}:{picture.ref}",
            evidence=locator,
            metadata=meta,
        )
        out.relate(root, "HAS_FIGURE", fig_id, evidence=locator)
        if picture.caption and picture.caption.strip():
            out.native_passage(
                picture.caption.strip(),
                owner=fig_id,
                locator=locator,
                metadata={**meta, "element_kind": "figure"},
            )


def _element_locator(ref: str, bboxes: Sequence[DoclingBoundingBox]) -> str:
    if bboxes:
        return bboxes[0].locator(ref)
    return ref


def _attach_first_bbox(meta: dict[str, Any], bboxes: Sequence[DoclingBoundingBox]) -> None:
    if bboxes:
        meta.update(bboxes[0].to_metadata())
