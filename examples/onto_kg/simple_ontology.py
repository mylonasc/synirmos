"""Compile one ontology into extraction and reasoning views; no model or DB calls."""

from synirmos import Ontology

ontology = Ontology.from_dict(
    {
        "entities": {
            "SoftwareComponent": {"definition": "A part of a software system."},
            "Service": {"parents": "SoftwareComponent", "aliases": ["API"]},
        },
        "relations": {"dependsOn": {"domain": "SoftwareComponent", "range": "SoftwareComponent"}},
    }
)
print(ontology.vocabulary.entity_labels())
print(ontology.vocabulary.relation_labels())
print(ontology.schema.domains.to_dict())
print(ontology.compiled.native.revision_id)
