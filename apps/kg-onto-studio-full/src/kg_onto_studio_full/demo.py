"""Fictional evidence and an initial editable ontology. No external inputs."""

PERSON = "onto:person"
ORG = "onto:organization"
WORKS = "onto:works_for"
EMPLOYS = "onto:employs"
METHOD = "onto:method"
SAMPLES = {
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
    ],
}
