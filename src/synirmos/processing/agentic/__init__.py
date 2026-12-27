"""Agentic extraction: LangChain-backed analyzers and their shared plumbing.

The JERE provider proposes neutral candidates for one
:class:`~synirmos.core.extraction.ExtractionOperation`: caller-local keys,
a caller-supplied closed vocabulary, polarity, and byte-verified evidence
spans. It mints no canonical IDs and performs no domain/range inference;
admissibility, resolution, and approval stay downstream.
"""

from .attempts import (
    AttemptJournal,
    AttemptOutcome,
    JereAttemptRecord,
    attempt_fingerprint,
)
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
from .discourse import DiscourseLimits, DiscourseWindow, RollingDiscourse
from .evaluation import (
    EntityLabel,
    JereGold,
    JereQuality,
    JereScore,
    JereStructure,
    RelationLabel,
    load_jere_gold,
    score_jere,
)
from .evidence_spans import (
    evidence_span_and_quote_for,
    evidence_span_for,
    evidence_spans_and_quotes_for,
    evidence_spans_for,
    locate_all_quotes,
    locate_quote,
)
from .jere_extractor import JereExtractor, ProposalReport, RejectedCandidate
from .limits import JereLimits
from .models import build_chat_model
from .parsing_context import (
    EntityView,
    ExposureParsingContext,
    InMemoryParsingContext,
    ParsingContext,
    RelationView,
    TextMatch,
)
from .prompts import (
    JERE_PROMPT_VERSION,
    feedback_message,
    render_known_entities,
    subject_message,
    system_message,
    tool_specs,
)
from .vocabulary import ProposerVocabulary

__all__ = [
    "AgentCache",
    "AgentConsentError",
    "AgentError",
    "AgentModelError",
    "AttemptJournal",
    "AttemptOutcome",
    "DiscourseLimits",
    "DiscourseWindow",
    "JereExtractor",
    "EntityLabel",
    "EntityView",
    "ExposureParsingContext",
    "InMemoryParsingContext",
    "JERE_PROMPT_VERSION",
    "JereAttemptRecord",
    "JereGold",
    "JereLimits",
    "JereQuality",
    "JereScore",
    "JereStructure",
    "ParsingContext",
    "ProposalReport",
    "ProposerVocabulary",
    "RejectedCandidate",
    "RelationLabel",
    "RelationView",
    "RollingDiscourse",
    "TextMatch",
    "attempt_fingerprint",
    "build_chat_model",
    "cache_key",
    "check_model",
    "estimate_tokens",
    "evidence_span_and_quote_for",
    "evidence_span_for",
    "evidence_spans_and_quotes_for",
    "evidence_spans_for",
    "feedback_message",
    "load_jere_gold",
    "locate_all_quotes",
    "locate_quote",
    "parse_json_object",
    "render_known_entities",
    "require_consent",
    "score_jere",
    "strip_fences",
    "subject_message",
    "system_message",
    "tool_specs",
]
