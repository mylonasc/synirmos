"""Fictional evidence and an initial editable ontology. No external inputs."""

PERSON = "onto:person"
ORG = "onto:organization"
WORKS = "onto:works_for"
EMPLOYS = "onto:employs"
METHOD = "onto:method"
DATASET = "onto:dataset"
DEVELOPS = "onto:develops"
VALIDATES = "onto:validates"
PUBLISHES = "onto:publishes"
USES = "onto:uses_dataset"
COLLABORATES = "onto:collaborates_with"

ADA = ("Ada Vale", PERSON)
MIRA = ("Mira Chen", PERSON)
LEON = ("Leon Ortiz", PERSON)
NORTH = ("North Observatory", ORG)
COASTAL = ("Coastal Institute", ORG)
AURORA = ("Aurora method", METHOD)
HARBOR = ("Harbor Signal Archive", DATASET)

# Source sentences and corresponding expected replies for the scripted JERE
# fixture only. Live extractors receive the selected source text, not these tuples.
CHAPTERS = (
    (
        "Chapter 1 — Field team",
        "The first field season began on a foggy coast.",
        (
            (ADA, WORKS, NORTH, "Ada Vale works for North Observatory."),
            (MIRA, WORKS, COASTAL, "Mira Chen works for Coastal Institute."),
            (LEON, WORKS, NORTH, "Leon Ortiz works for North Observatory."),
            (ADA, COLLABORATES, MIRA, "Ada Vale collaborates with Mira Chen."),
        ),
    ),
    (
        "Chapter 2 — Method development",
        "After a week of noisy measurements, the team met to plan the next calibration.",
        (
            (ADA, DEVELOPS, AURORA, "Ada Vale develops the Aurora method."),
            (LEON, DEVELOPS, AURORA, "Leon Ortiz develops the Aurora method."),
            (AURORA, USES, HARBOR, "The Aurora method uses the Harbor Signal Archive."),
        ),
    ),
    (
        "Chapter 3 — Independent validation",
        "The review took place away from the field station to keep the tests independent.",
        (
            (MIRA, VALIDATES, AURORA, "Mira Chen validates the Aurora method."),
            (COASTAL, PUBLISHES, HARBOR, "Coastal Institute publishes the Harbor Signal Archive."),
            (LEON, COLLABORATES, MIRA, "Leon Ortiz collaborates with Mira Chen."),
        ),
    ),
    (
        "Chapter 4 — Release and handover",
        "The partners recorded the handover after a joint review of the final data release.",
        (
            (NORTH, PUBLISHES, HARBOR, "North Observatory publishes the Harbor Signal Archive."),
            (ADA, VALIDATES, AURORA, "Ada Vale validates the Aurora method."),
        ),
    ),
)
REPORT_SAMPLE = "field-report"
REPORT_TEXT = (
    "\n\n".join(
        f"# {heading}\n\n{intro}\n\n" + " ".join(quote for _, _, _, quote in claims)
        for heading, intro, claims in CHAPTERS
    )
    + "\n"
)
SAMPLES = {
    REPORT_SAMPLE: ("Aurora field report (4 chapters)", REPORT_TEXT),
    "roster": ("Observatory roster", "Ada Vale works for North Observatory."),
    "bulletin": ("Observatory bulletin", "Ada Vale works for North Observatory."),
    "alias": ("Field directory", "A. Vale works for North Observatory."),
    "gap": ("Rejected draft", "The draft says North Observatory works for Ada Vale."),
    "method": ("Research note", "The Aurora method was proposed in 2020."),
}

ONTOLOGY = {
    "version": "v1",
    "classes": [
        {"class_id": PERSON, "name": "Person", "definition": "A named person."},
        {"class_id": ORG, "name": "Organization", "definition": "A named institution."},
        {"class_id": METHOD, "name": "Method", "definition": "A named research technique."},
        {"class_id": DATASET, "name": "Dataset", "definition": "A named collection of data."},
    ],
    "properties": [
        {
            "property_id": WORKS,
            "name": "works for",
            "definition": "The person works for the organization.",
            "domains": [PERSON],
            "ranges": [ORG],
            "contextualizing": True,
            "entailment": {"inverse_of": EMPLOYS},
        },
        {
            "property_id": EMPLOYS,
            "name": "employs",
            "definition": "The organization employs the person.",
            "domains": [ORG],
            "ranges": [PERSON],
        },
        *(
            {
                "property_id": key,
                "name": name,
                "definition": definition,
                "domains": [domain],
                "ranges": [range_],
                "contextualizing": True,
            }
            for key, name, definition, domain, range_ in (
                (DEVELOPS, "develops", "The person develops the method.", PERSON, METHOD),
                (
                    VALIDATES,
                    "validates",
                    "The person tests and validates the method.",
                    PERSON,
                    METHOD,
                ),
                (PUBLISHES, "publishes", "The organization publishes the dataset.", ORG, DATASET),
                (
                    USES,
                    "uses dataset",
                    "The method uses data from the named dataset.",
                    METHOD,
                    DATASET,
                ),
                (
                    COLLABORATES,
                    "collaborates with",
                    "The person collaborates with another person.",
                    PERSON,
                    PERSON,
                ),
            )
        ),
    ],
}
