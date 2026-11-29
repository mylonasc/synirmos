"""Agentic extraction: LangChain-backed analyzers and their shared plumbing.

The JERE provider proposes neutral candidates for one
:class:`~synirmos.core.extraction.ExtractionOperation`: caller-local keys,
a caller-supplied closed vocabulary, polarity, and byte-verified evidence
spans. It mints no canonical IDs and performs no domain/range inference;
admissibility, resolution, and approval stay downstream.
"""

from .basic_jere_provider import BasicJereProvider, ProposalReport
from .common import (
    AgentCache,
    AgentConsentError,
    AgentError,
    AgentModelError,
    cache_key,
    check_model,
    estimate_tokens,
    parse_json_object,
    require_consent,
    strip_fences,
)
from .evidence_spans import evidence_span_for, locate_quote
from .parsing_context import (
    EntityView,
    ExposureParsingContext,
    InMemoryParsingContext,
    ParsingContext,
    RelationView,
)
from .vocabulary import ProposerVocabulary

__all__ = [
    "AgentCache",
    "AgentConsentError",
    "AgentError",
    "AgentModelError",
    "BasicJereProvider",
    "EntityView",
    "ExposureParsingContext",
    "InMemoryParsingContext",
    "ParsingContext",
    "ProposalReport",
    "ProposerVocabulary",
    "RelationView",
    "cache_key",
    "check_model",
    "estimate_tokens",
    "evidence_span_for",
    "locate_quote",
    "parse_json_object",
    "require_consent",
    "strip_fences",
]
