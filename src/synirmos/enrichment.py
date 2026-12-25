"""Public source-first parser API; implementations live under parsing."""

from .parsing.enrichment import (
    Enricher,
    Enrichment,
    EnrichmentLimit,
    Entity,
    NativePassage,
    Passage,
    Relation,
    parse_enriched,
)
from .parsing.registry import LanguageEnricher, ParserRegistry

__all__ = [
    "Enricher",
    "Enrichment",
    "EnrichmentLimit",
    "Entity",
    "LanguageEnricher",
    "NativePassage",
    "ParserRegistry",
    "Passage",
    "Relation",
    "parse_enriched",
]
