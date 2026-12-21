"""Versioned ontology registry: the shared contract for ONTO-KG."""

from .document import OntologyDocument
from .models import (
    ClassKey,
    ClassValidation,
    CountBound,
    ExclusiveProperties,
    OntologyClass,
    OntologyProperty,
    OntologyRelease,
    OntologyStatus,
    PropertyChainDeclaration,
    PropertyEntailment,
    PropertyIdentity,
    PropertyValidation,
    class_id_for,
    property_id_for,
)
from .registry import OntologyRegistry
from .seed import seed_document_ontology

__all__ = [
    "ClassKey",
    "ClassValidation",
    "CountBound",
    "ExclusiveProperties",
    "OntologyClass",
    "OntologyDocument",
    "OntologyProperty",
    "OntologyRegistry",
    "OntologyRelease",
    "OntologyStatus",
    "PropertyChainDeclaration",
    "PropertyEntailment",
    "PropertyIdentity",
    "PropertyValidation",
    "class_id_for",
    "property_id_for",
    "seed_document_ontology",
]
