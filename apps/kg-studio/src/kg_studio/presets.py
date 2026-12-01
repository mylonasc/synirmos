"""Starter vocabularies for the studio; users can edit every ID in the UI."""

from __future__ import annotations

from typing import Any

PALETTE = (
    "#7dd3fc",
    "#f9a8d4",
    "#86efac",
    "#fde68a",
    "#c4b5fd",
    "#fdba74",
    "#67e8f9",
    "#fca5a5",
    "#bef264",
    "#d8b4fe",
)

PREDICATE_COLORS = ("#a78bfa", "#f472b6", "#38bdf8", "#fb923c", "#4ade80", "#facc15")

_RAW_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "generic",
        "name": "Generic documents",
        "description": "People, organisations, places, events, works and concepts.",
        "classes": [
            ("onto:person", "Person"),
            ("onto:organization", "Organisation"),
            ("onto:location", "Location"),
            ("onto:event", "Event"),
            ("onto:work", "Work"),
            ("onto:concept", "Concept"),
            ("onto:date", "Date"),
        ],
        "predicates": [
            ("onto:works_for", "works for", ["onto:person"], ["onto:organization"]),
            (
                "onto:located_in",
                "located in",
                ["onto:person", "onto:organization", "onto:event"],
                ["onto:location"],
            ),
            (
                "onto:part_of",
                "part of",
                ["onto:organization", "onto:work", "onto:concept"],
                ["onto:organization", "onto:work", "onto:concept"],
            ),
            ("onto:related_to", "related to", [], []),
        ],
    },
    {
        "id": "legal",
        "name": "Contracts & legal",
        "description": "Parties, agreements, jurisdictions, obligations and dates.",
        "classes": [
            ("onto:party", "Party"),
            ("onto:person", "Person"),
            ("onto:organization", "Organisation"),
            ("onto:agreement", "Agreement"),
            ("onto:jurisdiction", "Jurisdiction"),
            ("onto:obligation", "Obligation"),
            ("onto:monetary_amount", "Monetary amount"),
            ("onto:date", "Date"),
        ],
        "predicates": [
            (
                "onto:party_to",
                "party to",
                ["onto:person", "onto:organization", "onto:party"],
                ["onto:agreement"],
            ),
            ("onto:governed_by", "governed by", ["onto:agreement"], ["onto:jurisdiction"]),
            ("onto:effective_on", "effective on", ["onto:agreement"], ["onto:date"]),
            (
                "onto:owes",
                "owes",
                ["onto:person", "onto:organization", "onto:party"],
                ["onto:person", "onto:organization", "onto:party"],
            ),
            ("onto:related_to", "related to", [], []),
        ],
    },
    {
        "id": "research",
        "name": "Research notes",
        "description": "Researchers, affiliations, methods, datasets and publications.",
        "classes": [
            ("onto:researcher", "Researcher"),
            ("onto:organization", "Organisation"),
            ("onto:location", "Location"),
            ("onto:method", "Method"),
            ("onto:dataset", "Dataset"),
            ("onto:publication", "Publication"),
            ("onto:concept", "Concept"),
            ("onto:date", "Date"),
        ],
        "predicates": [
            ("onto:affiliated_with", "affiliated with", ["onto:researcher"], ["onto:organization"]),
            (
                "onto:authored",
                "authored",
                ["onto:researcher"],
                ["onto:publication", "onto:dataset"],
            ),
            (
                "onto:uses",
                "uses",
                ["onto:publication", "onto:method", "onto:researcher"],
                ["onto:method", "onto:dataset", "onto:concept"],
            ),
            (
                "onto:located_in",
                "located in",
                ["onto:researcher", "onto:organization"],
                ["onto:location"],
            ),
            ("onto:related_to", "related to", [], []),
        ],
    },
    {
        "id": "product",
        "name": "Product & engineering",
        "description": "Teams, products, features, metrics and technical concepts.",
        "classes": [
            ("onto:person", "Person"),
            ("onto:organization", "Organisation"),
            ("onto:product", "Product"),
            ("onto:feature", "Feature"),
            ("onto:metric", "Metric"),
            ("onto:concept", "Concept"),
            ("onto:date", "Date"),
        ],
        "predicates": [
            ("onto:owns", "owns", ["onto:organization", "onto:person"], ["onto:product"]),
            ("onto:has_feature", "has feature", ["onto:product"], ["onto:feature"]),
            (
                "onto:targets",
                "targets",
                ["onto:product", "onto:feature"],
                ["onto:concept", "onto:person", "onto:organization"],
            ),
            ("onto:measured_by", "measured by", ["onto:product", "onto:feature"], ["onto:metric"]),
            ("onto:works_for", "works for", ["onto:person"], ["onto:organization"]),
            ("onto:related_to", "related to", [], []),
        ],
    },
)


def _presets() -> list[dict[str, Any]]:
    presets = []
    for raw in _RAW_PRESETS:
        classes = []
        for index, (class_id, name) in enumerate(raw["classes"]):
            classes.append(
                {
                    "id": class_id,
                    "name": name,
                    "color": PALETTE[index % len(PALETTE)],
                    "description": "",
                }
            )
        predicates = []
        for index, (predicate_id, name, subjects, objects) in enumerate(raw["predicates"]):
            predicates.append(
                {
                    "id": predicate_id,
                    "name": name,
                    "color": PREDICATE_COLORS[index % len(PREDICATE_COLORS)],
                    "subject_classes": list(subjects),
                    "object_classes": list(objects),
                }
            )
        presets.append(
            {
                "id": raw["id"],
                "name": raw["name"],
                "description": raw["description"],
                "classes": classes,
                "predicates": predicates,
            }
        )
    return presets


SCHEMA_PRESETS = _presets()
DEFAULT_PRESET = SCHEMA_PRESETS[0]
