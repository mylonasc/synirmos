"""Pure parsers for ``DoclingDocument`` JSON payloads returned by ``docling-serve``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .models import (
    DoclingBoundingBox,
    DoclingPage,
    DoclingPicture,
    DoclingSection,
    DoclingTable,
)

_HEADING_LABELS: frozenset[str] = frozenset({"title", "section_header"})
_SKIP_BODY_LABELS: frozenset[str] = frozenset({"page_header", "page_footer", "footnote", "caption"})


def parse_docling_document(
    payload: Mapping[str, Any] | None,
) -> tuple[
    tuple[DoclingPage, ...],
    tuple[DoclingSection, ...],
    tuple[DoclingTable, ...],
    tuple[DoclingPicture, ...],
]:
    """Extract typed pages, sections, tables, and pictures from Docling JSON."""
    if not isinstance(payload, Mapping) or not payload:
        return (), (), (), ()
    text_index = _index_texts(payload.get("texts"))
    pages = _parse_pages(payload.get("pages"))
    sections = _parse_sections(payload.get("texts"))
    tables = _parse_tables(payload.get("tables"), text_index)
    pictures = _parse_pictures(payload.get("pictures"), text_index)
    return pages, sections, tables, pictures


def _index_texts(raw_texts: Any) -> dict[str, str]:
    if not isinstance(raw_texts, Sequence) or isinstance(raw_texts, (str, bytes)):
        return {}
    indexed: dict[str, str] = {}
    for idx, item in enumerate(raw_texts):
        if not isinstance(item, Mapping):
            continue
        ref = _clean_str(item.get("self_ref")) or f"#/texts/{idx}"
        text = _clean_str(item.get("text")) or _clean_str(item.get("orig"))
        if text:
            indexed[ref] = text
    return indexed


def _parse_pages(raw_pages: Any) -> tuple[DoclingPage, ...]:
    if not isinstance(raw_pages, Mapping):
        return ()
    pages: list[DoclingPage] = []
    for key, value in raw_pages.items():
        if not isinstance(value, Mapping):
            continue
        page_no = _to_positive_int(value.get("page_no")) or _to_positive_int(key)
        if page_no is None:
            continue
        size = value.get("size") if isinstance(value.get("size"), Mapping) else {}
        pages.append(
            DoclingPage(
                page_no=page_no,
                width=_to_float(size.get("width")),
                height=_to_float(size.get("height")),
            )
        )
    pages.sort(key=lambda page: page.page_no)
    return tuple(pages)


def _parse_prov(raw_prov: Any) -> tuple[tuple[int, ...], tuple[DoclingBoundingBox, ...]]:
    if not isinstance(raw_prov, Sequence) or isinstance(raw_prov, (str, bytes)):
        return (), ()
    pages: list[int] = []
    bboxes: list[DoclingBoundingBox] = []
    for entry in raw_prov:
        if not isinstance(entry, Mapping):
            continue
        page_no = _to_positive_int(entry.get("page_no"))
        if page_no is not None and page_no not in pages:
            pages.append(page_no)
        bbox = entry.get("bbox")
        if page_no is not None and isinstance(bbox, Mapping):
            coords = (_to_float(bbox.get(k)) for k in ("l", "t", "r", "b"))
            left, top, right, bottom = coords
            if None not in (left, top, right, bottom):
                bboxes.append(
                    DoclingBoundingBox(
                        page=page_no,
                        left=float(left),  # type: ignore[arg-type]
                        top=float(top),  # type: ignore[arg-type]
                        right=float(right),  # type: ignore[arg-type]
                        bottom=float(bottom),  # type: ignore[arg-type]
                        coord_origin=_clean_str(bbox.get("coord_origin")),
                    )
                )
    return tuple(sorted(pages)), tuple(bboxes)


def _parse_sections(raw_texts: Any) -> tuple[DoclingSection, ...]:
    if not isinstance(raw_texts, Sequence) or isinstance(raw_texts, (str, bytes)):
        return ()
    sections: list[DoclingSection] = []
    current_ref: str | None = None
    current_heading: str | None = None
    current_level = 1
    body_parts: list[str] = []
    page_set: set[int] = set()
    bbox_list: list[DoclingBoundingBox] = []

    def _flush() -> None:
        nonlocal current_ref, current_heading, current_level
        if current_ref is None or current_heading is None:
            return
        sections.append(
            DoclingSection(
                ref=current_ref,
                heading=current_heading,
                level=current_level,
                text="\n\n".join(body_parts),
                pages=tuple(sorted(page_set)),
                bboxes=tuple(bbox_list),
            )
        )
        current_ref = None
        current_heading = None
        current_level = 1
        body_parts.clear()
        page_set.clear()
        bbox_list.clear()

    for idx, item in enumerate(raw_texts):
        if not isinstance(item, Mapping):
            continue
        label = (_clean_str(item.get("label")) or "text").lower()
        text = _clean_str(item.get("text")) or _clean_str(item.get("orig"))
        if not text:
            continue
        ref = _clean_str(item.get("self_ref")) or f"#/texts/{idx}"
        pages, bboxes = _parse_prov(item.get("prov"))
        if label in _HEADING_LABELS:
            _flush()
            current_ref = ref
            current_heading = text
            current_level = _to_positive_int(item.get("level")) or (1 if label == "title" else 2)
            page_set.update(pages)
            bbox_list.extend(bboxes)
            continue
        if label in _SKIP_BODY_LABELS:
            continue
        if current_ref is None:
            current_ref = ref
            current_heading = "Document"
            current_level = 1
        body_parts.append(text)
        page_set.update(pages)
        bbox_list.extend(bboxes)

    _flush()
    return tuple(sections)


def _parse_tables(raw_tables: Any, text_index: Mapping[str, str]) -> tuple[DoclingTable, ...]:
    if not isinstance(raw_tables, Sequence) or isinstance(raw_tables, (str, bytes)):
        return ()
    tables: list[DoclingTable] = []
    for idx, item in enumerate(raw_tables):
        if not isinstance(item, Mapping):
            continue
        ref = _clean_str(item.get("self_ref")) or f"#/tables/{idx}"
        pages, bboxes = _parse_prov(item.get("prov"))
        caption = _resolve_captions(item.get("captions"), text_index)
        headers, rows = _extract_table_rows(item.get("data"))
        tables.append(
            DoclingTable(
                ref=ref,
                headers=headers,
                rows=rows,
                markdown=render_markdown_table(headers, rows),
                caption=caption,
                pages=pages,
                bboxes=bboxes,
            )
        )
    return tuple(tables)


def _extract_table_rows(
    data: Any,
) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]:
    if not isinstance(data, Mapping):
        return (), ()
    grid = data.get("grid")
    if isinstance(grid, Sequence) and not isinstance(grid, (str, bytes)) and grid:
        return _rows_from_grid(grid)
    cells = data.get("table_cells")
    if isinstance(cells, Sequence) and not isinstance(cells, (str, bytes)) and cells:
        return _rows_from_cells(cells, data.get("num_rows"), data.get("num_cols"))
    return (), ()


def _rows_from_grid(
    grid: Sequence[Any],
) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]:
    parsed_rows: list[tuple[str, ...]] = []
    for raw_row in grid:
        if not isinstance(raw_row, Sequence) or isinstance(raw_row, (str, bytes)):
            continue
        values = tuple(
            (_clean_str(cell.get("text")) or "") if isinstance(cell, Mapping) else str(cell)
            for cell in raw_row
        )
        if any(values):
            parsed_rows.append(values)
    if not parsed_rows:
        return (), ()
    return parsed_rows[0], tuple(parsed_rows[1:])


def _rows_from_cells(
    cells: Sequence[Any],
    num_rows: Any,
    num_cols: Any,
) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]:
    row_count = _to_positive_int(num_rows) or 0
    col_count = _to_positive_int(num_cols) or 0
    parsed: list[tuple[int, int, str, bool]] = []
    for cell in cells:
        if not isinstance(cell, Mapping):
            continue
        r_idx = _to_non_negative_int(cell.get("start_row_offset_idx"))
        c_idx = _to_non_negative_int(cell.get("start_col_offset_idx"))
        if r_idx is None or c_idx is None:
            continue
        row_count = max(row_count, r_idx + 1)
        col_count = max(col_count, c_idx + 1)
        parsed.append(
            (r_idx, c_idx, _clean_str(cell.get("text")) or "", bool(cell.get("column_header")))
        )
    if not parsed or row_count == 0 or col_count == 0:
        return (), ()
    matrix = [[""] * col_count for _ in range(row_count)]
    for r_idx, c_idx, text, _ in parsed:
        matrix[r_idx][c_idx] = text
    non_empty = [tuple(row) for row in matrix if any(row)]
    if not non_empty:
        return (), ()
    return non_empty[0], tuple(non_empty[1:])


def render_markdown_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
) -> str:
    """Render headers and data rows as a GitHub-flavored Markdown table."""
    if not headers and not rows:
        return ""
    width = max([len(headers), *(len(row) for row in rows)])
    if width == 0:
        return ""

    def _pad(row: Sequence[str]) -> str:
        cells = [_escape_cell(row[i] if i < len(row) else "") for i in range(width)]
        return "| " + " | ".join(cells) + " |"

    header_row = headers if headers else tuple(f"Col {i + 1}" for i in range(width))
    lines = [
        _pad(header_row),
        "| " + " | ".join(["---"] * width) + " |",
        *(_pad(row) for row in rows),
    ]
    return "\n".join(lines)


def _parse_pictures(raw_pictures: Any, text_index: Mapping[str, str]) -> tuple[DoclingPicture, ...]:
    if not isinstance(raw_pictures, Sequence) or isinstance(raw_pictures, (str, bytes)):
        return ()
    pictures: list[DoclingPicture] = []
    for idx, item in enumerate(raw_pictures):
        if not isinstance(item, Mapping):
            continue
        ref = _clean_str(item.get("self_ref")) or f"#/pictures/{idx}"
        pages, bboxes = _parse_prov(item.get("prov"))
        caption = _resolve_captions(item.get("captions"), text_index)
        pictures.append(
            DoclingPicture(
                ref=ref,
                caption=caption,
                pages=pages,
                bboxes=bboxes,
            )
        )
    return tuple(pictures)


def _resolve_captions(raw_captions: Any, text_index: Mapping[str, str]) -> str | None:
    if not isinstance(raw_captions, Sequence) or isinstance(raw_captions, (str, bytes)):
        return None
    parts: list[str] = []
    for entry in raw_captions:
        if isinstance(entry, str):
            resolved = text_index.get(entry) or _clean_str(entry)
        elif isinstance(entry, Mapping):
            ref = _clean_str(entry.get("$ref")) or _clean_str(entry.get("cref"))
            resolved = (text_index.get(ref) if ref else None) or _clean_str(entry.get("text"))
        else:
            resolved = None
        if resolved:
            parts.append(resolved)
    return " ".join(parts) if parts else None


def _escape_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ").strip()


def _clean_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _to_positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed >= 1 else None
    return None


def _to_non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    return None


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None
