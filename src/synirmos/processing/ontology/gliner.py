"""Project an ontology release onto the GLiNER extraction adapter."""

from typing import Any

from ...extraction.gliner import GlinerExtractor
from ...extraction.gliner_relex import GlinerRelexExtractor
from .compiler import compile_schema
from .models import OntologyRelease


def gliner_for_release(release: OntologyRelease, **options: Any) -> GlinerExtractor:
    return _for_release(GlinerExtractor, release, options)


def relex_for_release(release: OntologyRelease, **options: Any) -> GlinerRelexExtractor:
    return _for_release(GlinerRelexExtractor, release, options)


def _for_release(extractor, release, options):
    schema = compile_schema(release)
    classes = set(schema.allowed_classes)
    predicates = set(schema.allowed_predicates)
    return extractor(
        schema,
        class_labels={
            item.class_id: item.name for item in release.classes if item.class_id in classes
        },
        predicate_labels={
            item.property_id: item.name
            for item in release.properties
            if item.property_id in predicates
        },
        label_descriptions={
            item.class_id: item.definition
            for item in release.classes
            if item.class_id in classes and item.definition.strip()
        },
        predicate_descriptions={
            item.property_id: item.definition
            for item in release.properties
            if item.property_id in predicates and item.definition.strip()
        },
        **options,
    )
