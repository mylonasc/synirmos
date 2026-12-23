"""Starter vocabularies for the studio; users can edit every ID in the UI.

Every class and predicate carries a short description because the GLiNER
backends condition on label descriptions: gliner2 uses them for entities and
relations, gliner-relex for entities only (relation hints stay in the task
fingerprint). Keep hints one sentence and specific.
"""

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
        "description": (
            "People, organisations, places, events, works and concepts. "
            "Includes short label hints that condition the GLiNER models."
        ),
        "classes": [
            ("onto:person", "Person", "A named natural person."),
            (
                "onto:organization",
                "Organisation",
                "A company, institution or organised group of people.",
            ),
            ("onto:location", "Location", "A city, country, region or geographic place."),
            ("onto:event", "Event", "A named happening, meeting or incident at a time."),
            ("onto:work", "Work", "A created work such as a book, article, film or artwork."),
            ("onto:concept", "Concept", "An abstract idea, theory or term."),
            ("onto:date", "Date", "A date, year or time period."),
        ],
        "predicates": [
            (
                "onto:works_for",
                "works for",
                "person employed by the organisation",
                ["onto:person"],
                ["onto:organization"],
            ),
            (
                "onto:located_in",
                "located in",
                "based or held at the place",
                ["onto:person", "onto:organization", "onto:event"],
                ["onto:location"],
            ),
            (
                "onto:part_of",
                "part of",
                "part of a larger whole",
                ["onto:organization", "onto:work", "onto:concept"],
                ["onto:organization", "onto:work", "onto:concept"],
            ),
            (
                "onto:related_to",
                "related to",
                "any other connection",
                [],
                [],
            ),
        ],
    },
    {
        "id": "legal",
        "name": "Contracts & legal",
        "description": (
            "Parties, agreements, jurisdictions, obligations and dates. "
            "Includes short label hints that condition the GLiNER models."
        ),
        "classes": [
            (
                "onto:party",
                "Party",
                "A person or organisation that signs or is bound by the agreement.",
            ),
            ("onto:person", "Person", "A named natural person."),
            (
                "onto:organization",
                "Organisation",
                "A company, institution or organised group of people.",
            ),
            ("onto:agreement", "Agreement", "A contract, clause or legal arrangement."),
            (
                "onto:jurisdiction",
                "Jurisdiction",
                "The legal system, country or court whose law applies.",
            ),
            (
                "onto:obligation",
                "Obligation",
                "A duty, liability or commitment under the agreement.",
            ),
            ("onto:monetary_amount", "Monetary amount", "A sum of money, price or payment."),
            ("onto:date", "Date", "A date, deadline or time period."),
        ],
        "predicates": [
            (
                "onto:party_to",
                "party to",
                "signs or is bound by the agreement",
                ["onto:person", "onto:organization", "onto:party"],
                ["onto:agreement"],
            ),
            (
                "onto:governed_by",
                "governed by",
                "governed by this jurisdiction's law",
                ["onto:agreement"],
                ["onto:jurisdiction"],
            ),
            (
                "onto:effective_on",
                "effective on",
                "in force from this date",
                ["onto:agreement"],
                ["onto:date"],
            ),
            (
                "onto:owes",
                "owes",
                "owes a duty or payment to",
                ["onto:person", "onto:organization", "onto:party"],
                ["onto:person", "onto:organization", "onto:party"],
            ),
            (
                "onto:related_to",
                "related to",
                "any other connection",
                [],
                [],
            ),
        ],
    },
    {
        "id": "research",
        "name": "Research notes",
        "description": (
            "Researchers, affiliations, methods, datasets and publications. "
            "Includes short label hints that condition the GLiNER models."
        ),
        "classes": [
            ("onto:researcher", "Researcher", "A scientist, scholar or academic author."),
            (
                "onto:organization",
                "Organisation",
                "A university, laboratory, institute or company.",
            ),
            ("onto:location", "Location", "A city, country, region or geographic place."),
            ("onto:method", "Method", "A technique, algorithm or experimental procedure."),
            ("onto:dataset", "Dataset", "A named dataset, corpus or benchmark collection."),
            ("onto:publication", "Publication", "A paper, preprint, article or book."),
            ("onto:concept", "Concept", "An abstract idea, theory or term."),
            ("onto:date", "Date", "A date, year or time period."),
        ],
        "predicates": [
            (
                "onto:affiliated_with",
                "affiliated with",
                "researcher works at this organisation",
                ["onto:researcher"],
                ["onto:organization"],
            ),
            (
                "onto:authored",
                "authored",
                "wrote or created this publication or dataset",
                ["onto:researcher"],
                ["onto:publication", "onto:dataset"],
            ),
            (
                "onto:uses",
                "uses",
                "applies or builds on this method or dataset",
                ["onto:publication", "onto:method", "onto:researcher"],
                ["onto:method", "onto:dataset", "onto:concept"],
            ),
            (
                "onto:located_in",
                "located in",
                "based at this place",
                ["onto:researcher", "onto:organization"],
                ["onto:location"],
            ),
            (
                "onto:related_to",
                "related to",
                "any other connection",
                [],
                [],
            ),
        ],
    },
    {
        "id": "product",
        "name": "Product & engineering",
        "description": (
            "Teams, products, features, metrics and technical concepts. "
            "Includes short label hints that condition the GLiNER models."
        ),
        "classes": [
            ("onto:person", "Person", "A named natural person."),
            (
                "onto:organization",
                "Organisation",
                "A company, team or organised group of people.",
            ),
            ("onto:product", "Product", "A product, service or released system."),
            ("onto:feature", "Feature", "A capability or function provided by the product."),
            ("onto:metric", "Metric", "A measured number, KPI or rate."),
            ("onto:concept", "Concept", "An abstract idea, goal or technical term."),
            ("onto:date", "Date", "A date, release day or time period."),
        ],
        "predicates": [
            (
                "onto:owns",
                "owns",
                "owns or maintains this product",
                ["onto:organization", "onto:person"],
                ["onto:product"],
            ),
            (
                "onto:has_feature",
                "has feature",
                "product provides this feature",
                ["onto:product"],
                ["onto:feature"],
            ),
            (
                "onto:targets",
                "targets",
                "serves or addresses this goal or audience",
                ["onto:product", "onto:feature"],
                ["onto:concept", "onto:person", "onto:organization"],
            ),
            (
                "onto:measured_by",
                "measured by",
                "evaluated by this metric",
                ["onto:product", "onto:feature"],
                ["onto:metric"],
            ),
            (
                "onto:works_for",
                "works for",
                "person employed by the organisation",
                ["onto:person"],
                ["onto:organization"],
            ),
            (
                "onto:related_to",
                "related to",
                "any other connection",
                [],
                [],
            ),
        ],
    },
)


def _presets() -> list[dict[str, Any]]:
    presets = []
    for raw in _RAW_PRESETS:
        classes = []
        for index, (class_id, name, description) in enumerate(raw["classes"]):
            classes.append(
                {
                    "id": class_id,
                    "name": name,
                    "color": PALETTE[index % len(PALETTE)],
                    "description": description,
                }
            )
        predicates = []
        for index, (predicate_id, name, description, subjects, objects) in enumerate(
            raw["predicates"]
        ):
            predicates.append(
                {
                    "id": predicate_id,
                    "name": name,
                    "color": PREDICATE_COLORS[index % len(PREDICATE_COLORS)],
                    "description": description,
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
