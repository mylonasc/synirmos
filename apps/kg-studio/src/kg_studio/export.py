"""Human- and machine-readable exports of a completed review run.

Exports mirror the preview exactly: they contain unapproved proposals and the
selected visual-resolution clusters, never a canonical or published graph.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any


def to_json(result: dict[str, Any]) -> str:
    return json.dumps(result, indent=2, ensure_ascii=False, sort_keys=False) + "\n"


def _markdown_table(headers: list[str], rows: list[list[Any]]) -> str:
    def cell(value: Any) -> str:
        text = "" if value is None else str(value)
        return text.replace("|", "\\|").replace("\n", " ")

    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(cell(value) for value in row) + " |")
    return "\n".join(lines)


def to_markdown(result: dict[str, Any]) -> str:
    diagnostics = result.get("diagnostics", {})
    config = result.get("config", {})
    entities = result.get("entities", [])
    relations = result.get("relations", [])
    lines = [
        f"# Extraction preview: {result.get('run_id', 'run')}",
        "",
        f"> {result.get('disclaimer', '')}",
        "",
        "## Configuration",
        "",
        f"- Document: `{result.get('document_id', '')}`",
        f"- NER strategy: `{config.get('ner_strategy', '')}`",
        f"- Resolution strategy: `{config.get('resolution_strategy', '')}`",
        f"- Schema fingerprint: `{diagnostics.get('schema_fingerprint', '')}`",
        f"- Duration: {diagnostics.get('duration_ms', 0)} ms",
        f"- Chunks: {diagnostics.get('chunk_count', 0)}",
        f"- Mentions: {diagnostics.get('mention_count', 0)}",
        f"- Entities: {diagnostics.get('entity_count', 0)}",
        f"- Relations: {diagnostics.get('relation_count', 0)}",
        "",
        "## Entities",
        "",
    ]
    if entities:
        lines.append(
            _markdown_table(
                ["Entity", "Class", "Mentions", "Confidence", "Aliases"],
                [
                    [
                        entity["name"],
                        entity.get("class_name", entity.get("class_id", "")),
                        entity.get("mention_count", 0),
                        f"{entity.get('confidence', 0):.2f}",
                        ", ".join(entity.get("aliases", [])),
                    ]
                    for entity in entities
                ],
            )
        )
    else:
        lines.append("_No entities._")
    lines.extend(["", "## Relations", ""])
    if relations:
        lines.append(
            _markdown_table(
                ["Subject", "Predicate", "Object", "Evidence", "Confidence", "Source"],
                [
                    [
                        relation.get("subject_name", relation.get("subject_id", "")),
                        relation.get("predicate_name", relation.get("predicate_id", "")),
                        relation.get("object_name", relation.get("object_id", "")),
                        relation.get("evidence_count", 0),
                        f"{relation.get('confidence', 0):.2f}",
                        relation.get("source", ""),
                    ]
                    for relation in relations
                ],
            )
        )
    else:
        lines.append("_No relations._")
    warnings = result.get("warnings", [])
    lines.extend(["", "## Warnings", ""])
    if warnings:
        lines.extend(f"- {warning}" for warning in warnings)
    else:
        lines.append("_None._")
    lines.append("")
    return "\n".join(lines)


def to_csv(result: dict[str, Any]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "record_type",
            "id",
            "name_or_subject",
            "class_or_predicate",
            "object",
            "mentions_or_evidence",
            "confidence",
            "source",
        ]
    )
    for entity in result.get("entities", []):
        writer.writerow(
            [
                "entity",
                entity.get("id", ""),
                entity.get("name", ""),
                entity.get("class_id", ""),
                "",
                entity.get("mention_count", 0),
                f"{entity.get('confidence', 0):.3f}",
                entity.get("source", ""),
            ]
        )
    for relation in result.get("relations", []):
        writer.writerow(
            [
                "relation",
                relation.get("id", ""),
                relation.get("subject_name", relation.get("subject_id", "")),
                relation.get("predicate_id", ""),
                relation.get("object_name", relation.get("object_id", "")),
                relation.get("evidence_count", 0),
                f"{relation.get('confidence', 0):.3f}",
                relation.get("source", ""),
            ]
        )
    return buffer.getvalue()


EXPORTERS = {
    "json": (to_json, "application/json", "json"),
    "markdown": (to_markdown, "text/markdown; charset=utf-8", "md"),
    "csv": (to_csv, "text/csv; charset=utf-8", "csv"),
}


__all__ = ["EXPORTERS", "to_csv", "to_json", "to_markdown"]
