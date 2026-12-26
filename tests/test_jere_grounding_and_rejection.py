"""Regression tests for #186: JERE whitespace/typography grounding, rejected list, and auto tools."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from synirmos.core.context import ExposureSet
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import SourceSpan, TextDocument
from synirmos.core.extraction import ExtractionOperation
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest, SnapshotPin, Visibility
from synirmos.core.models import LLMSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.fakes import scripted_chat_model
from synirmos.extraction.profiles import profile_for_extractor, propose_and_validate
from synirmos.ontology import Ontology
from synirmos.processing.agentic import (
    AgentCache,
    JereExtractor,
    JereLimits,
    ProposerVocabulary,
    RejectedCandidate,
    evidence_span_and_quote_for,
    locate_all_quotes,
    locate_quote,
)
from synirmos.sources.text_document import capture_text

AT = datetime(2026, 3, 1, tzinfo=UTC)

# Exact excerpt from Hound of the Baskervilles Chapter 1, chunk 15 (Gutenberg 6-space wrap + curly quotes).
HOUND_CHUNK_15 = (
    "ic mind the work of Monsieur\n"
    "      Bertillon must always appeal strongly.”\n\n"
    "      “Then had you not better consult him?”\n\n"
    "      “I said, sir, to the precisely scientific mind. But as a\n"
    "      practical man of affairs it is acknowledged that you stand alone.\n"
    "      I trust, sir, that I have not inadvertently—”\n\n"
    "      “Just a little,” said Holmes. “I think, Dr. Mortimer, you would\n"
    "      do wisely if without more ado you would kindly tell me plainly\n"
    "      what the exact nature of the problem is in which you demand my\n"
    "      assistance.”\n"
)


def _drammar_subset_ontology() -> Ontology:
    return Ontology.from_dict(
        {
            "entities": ["Agent", "Investigator", "PhysicalClue"],
            "relations": {
                "CONSULTED": {"domain": "Agent", "range": "Agent"},
                "KNOWS": {"domain": "Agent", "range": "Agent"},
            },
        }
    )


def _build_operation(text: str, extractor: JereExtractor, ontology: Ontology):
    timing = RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT)
    captured = capture_text(
        text,
        document=TextDocument(
            key=SourceKey(source_instance="documents:hound", native_key="ch1-chunk15")
        ),
        timing=timing,
    )
    visibility = Visibility(
        source_instance="documents:hound",
        collection_ids=("collection:hound",),
        timing=timing,
        approval=ApprovalStatus.APPROVED,
    )
    from synirmos.extraction.subjects import subject_for_span

    full_span = SourceSpan(
        revision_id=captured.revision.revision_id,
        content=captured.revision.content,
        start=0,
        end=len(captured.data),
    )
    subject = subject_for_span(captured.revision, full_span, text, visibility)
    pin = SnapshotPin(
        database_id="db:hound",
        snapshot_id="snap:1",
        provenance_fingerprint=json_fingerprint("hound"),
        point=ReadPoint(valid_time=AT, info_horizon=AT),
        commit_horizon=1,
        ontology_release="rel:hound-v1",
        graph_profile_fingerprint=json_fingerprint("profile:hound"),
    )
    scope = ScopeGrant(
        snapshot=pin,
        principal_id="tester",
        authorization_fingerprint=json_fingerprint("auth"),
        source_instances=("documents:hound",),
        collection_ids=("collection:hound",),
        approvals=(ApprovalStatus.APPROVED,),
    ).restrict(ScopeRequest(point=ReadPoint(valid_time=AT, info_horizon=AT)))
    profile = profile_for_extractor(extractor, ontology.schema, ontology_release="rel:hound-v1")
    return (
        ExtractionOperation(
            subject=subject,
            exposure=ExposureSet(scope=scope),
            profile=profile,
        ),
        captured.data,
    )


def test_tolerant_alignment_grounds_gutenberg_wraps_and_curly_quotes_to_exact_bytes() -> None:
    lo, hi = locate_quote(HOUND_CHUNK_15, "Monsieur Bertillon")
    assert HOUND_CHUNK_15[lo:hi] == "Monsieur\n      Bertillon"
    assert locate_all_quotes(HOUND_CHUNK_15, "Monsieur Bertillon") == ((lo, hi),)

    q_lo, q_hi = locate_quote(HOUND_CHUNK_15, 'appeal strongly."')
    assert HOUND_CHUNK_15[q_lo:q_hi] == "appeal strongly.”"

    dash_lo, dash_hi = locate_quote(HOUND_CHUNK_15, 'inadvertently-"')
    assert HOUND_CHUNK_15[dash_lo:dash_hi] == "inadvertently—”"

    # Absent and ambiguous quotes still fail closed with LookupError.
    with pytest.raises(LookupError, match="does not occur"):
        locate_quote(HOUND_CHUNK_15, "Professor Moriarty")
    with pytest.raises(LookupError, match="ambiguous"):
        locate_quote(HOUND_CHUNK_15, "you")


def test_jere_grounds_wrapped_baskerville_quotes_through_full_validation(tmp_path: Path) -> None:
    ontology = _drammar_subset_ontology()
    vocab = ProposerVocabulary(
        allowed_classes=ontology.schema.allowed_classes,
        allowed_predicates=ontology.schema.allowed_predicates,
    )
    payload = json.dumps(
        {
            "entities": [
                {
                    "key": "e0",
                    "name": "Monsieur Bertillon",
                    "class_id": "onto:agent",
                    "evidence_quotes": ["Monsieur Bertillon"],
                },
                {
                    "key": "e1",
                    "name": "Holmes",
                    "class_id": "onto:agent",
                    "evidence_quotes": ["Holmes"],
                },
                {
                    "key": "e2",
                    "name": "Dr. Mortimer",
                    "class_id": "onto:agent",
                    "evidence_quotes": ["Dr. Mortimer"],
                },
            ],
            "relations": [
                {
                    "key": "r0",
                    "source": "e2",
                    "target": "e1",
                    "predicate_id": "onto:consulted",
                    "polarity": "positive",
                    "evidence_quotes": [
                        '"Just a little," said Holmes. "I think, Dr. Mortimer, you would do wisely'
                    ],
                }
            ],
            "abstained": False,
            "rationale": "Wrapped and curly-quoted quotes align to exact source bytes.",
        }
    )
    extractor = JereExtractor(
        scripted_chat_model([AIMessage(content=payload)]),
        LLMSettings(enabled=True, privacy_consent=True, max_attempts=1),
        cache=AgentCache(tmp_path / "cache.json"),
        vocabulary=vocab,
        schema_fingerprint=ontology.schema.fingerprint,
    )
    operation, raw = _build_operation(HOUND_CHUNK_15, extractor, ontology)
    span, verbatim = evidence_span_and_quote_for(operation.subject, "Monsieur Bertillon")
    assert span.extract(raw).decode("utf-8") == verbatim == "Monsieur\n      Bertillon"

    candidates, gaps = propose_and_validate(operation, extractor, ontology.schema, raw, run_id="r1")
    assert not gaps
    assert not extractor.report.abstained
    assert extractor.report.rejected == ()
    assert [e.name for e in candidates.entities] == ["Monsieur Bertillon", "Holmes", "Dr. Mortimer"]
    assert len(candidates.relations) == 1
    assert candidates.entities[0].evidence[0].span.extract(raw) == b"Monsieur\n      Bertillon"


def test_jere_returns_rejected_candidates_instead_of_discarding_valid_ones(tmp_path: Path) -> None:
    ontology = _drammar_subset_ontology()
    vocab = ProposerVocabulary(
        allowed_classes=ontology.schema.allowed_classes,
        allowed_predicates=ontology.schema.allowed_predicates,
    )
    mixed_payload = json.dumps(
        {
            "entities": [
                {
                    "key": "e_bad",
                    "name": "Moriarty",
                    "class_id": "onto:agent",
                    "evidence_quotes": ["Professor Moriarty"],
                },
                {
                    "key": "e_cls",
                    "name": "Martian",
                    "class_id": "onto:alien",
                    "evidence_quotes": ["Holmes"],
                },
                {
                    "key": "e1",
                    "name": "Holmes",
                    "class_id": "onto:agent",
                    "evidence_quotes": ["Holmes"],
                },
                {
                    "key": "e2",
                    "name": "Dr. Mortimer",
                    "class_id": "onto:agent",
                    "evidence_quotes": ["Dr. Mortimer"],
                },
            ],
            "relations": [
                {
                    "key": "r_bad",
                    "source": "e_bad",
                    "target": "e1",
                    "predicate_id": "onto:knows",
                    "evidence_quotes": ["said Holmes"],
                },
                {
                    "key": "r_ok",
                    "source": "e2",
                    "target": "e1",
                    "predicate_id": "onto:consulted",
                    "evidence_quotes": ["Dr. Mortimer, you would do wisely"],
                },
            ],
            "abstained": False,
            "rationale": "Mix of valid and invalid candidates.",
        }
    )
    # Single attempt: valid candidates survive, invalid ones are returned in report.rejected.
    single = JereExtractor(
        scripted_chat_model([AIMessage(content=mixed_payload)]),
        LLMSettings(enabled=True, privacy_consent=True, max_attempts=1),
        cache=AgentCache(tmp_path / "single.json"),
        vocabulary=vocab,
        schema_fingerprint=ontology.schema.fingerprint,
    )
    op, raw = _build_operation(HOUND_CHUNK_15, single, ontology)
    candidates, gaps = propose_and_validate(op, single, ontology.schema, raw, run_id="r:single")
    assert not gaps
    assert not single.report.abstained
    assert [e.local_key for e in candidates.entities] == ["e1", "e2"]
    assert [r.local_key for r in candidates.relations] == ["r_ok"]
    assert len(single.report.rejected) == 3
    assert all(isinstance(item, RejectedCandidate) for item in single.report.rejected)
    by_key = {item.key: item for item in single.report.rejected}
    assert by_key["e_bad"].code == "ungrounded-quote"
    assert by_key["e_cls"].code == "unknown-class"
    assert by_key["r_bad"].code == "dangling-endpoint"

    # With max_attempts=2, attempt 1 sends correction feedback and attempt 2 succeeds cleanly.
    corrected_payload = json.dumps(
        {
            "entities": [
                {
                    "key": "e1",
                    "name": "Holmes",
                    "class_id": "onto:agent",
                    "evidence_quotes": ["Holmes"],
                },
                {
                    "key": "e2",
                    "name": "Dr. Mortimer",
                    "class_id": "onto:agent",
                    "evidence_quotes": ["Dr. Mortimer"],
                },
            ],
            "relations": [
                {
                    "key": "r_ok",
                    "source": "e2",
                    "target": "e1",
                    "predicate_id": "onto:consulted",
                    "evidence_quotes": ["Dr. Mortimer, you would do wisely"],
                }
            ],
            "abstained": False,
            "rationale": "Corrected after rejection feedback.",
        }
    )
    retrying = JereExtractor(
        scripted_chat_model(
            [AIMessage(content=mixed_payload), AIMessage(content=corrected_payload)]
        ),
        LLMSettings(enabled=True, privacy_consent=True, max_attempts=2),
        cache=AgentCache(tmp_path / "retry.json"),
        vocabulary=vocab,
        schema_fingerprint=ontology.schema.fingerprint,
    )
    op_retry, raw_retry = _build_operation(HOUND_CHUNK_15, retrying, ontology)
    got = retrying.propose(op_retry, run_id="r:retry")
    assert retrying.invocations == 2
    assert not retrying.report.abstained
    assert retrying.report.rejected == ()
    assert [e.local_key for e in got.entities] == ["e1", "e2"]


def test_auto_subject_tools_omitted_when_full_text_fits_and_bound_when_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from synirmos.processing.agentic import jere_extractor as jere_mod

    seen_tools: list[list[str]] = []
    real_create = jere_mod.create_agent

    def spy_create(model, tools, **kwargs):
        seen_tools.append([tool.name for tool in tools])
        return real_create(model, tools, **kwargs)

    monkeypatch.setattr(jere_mod, "create_agent", spy_create)

    ontology = _drammar_subset_ontology()
    vocab = ProposerVocabulary(
        allowed_classes=ontology.schema.allowed_classes,
        allowed_predicates=ontology.schema.allowed_predicates,
    )
    reply = json.dumps(
        {
            "entities": [
                {
                    "key": "e0",
                    "name": "Holmes",
                    "class_id": "onto:agent",
                    "evidence_quotes": ["Holmes"],
                }
            ],
            "relations": [],
            "abstained": False,
            "rationale": "Single entity.",
        }
    )

    # Full 537-char chunk fits inside max_context_chars=4000 -> no subject tools bound.
    fits = JereExtractor(
        scripted_chat_model([AIMessage(content=reply)]),
        LLMSettings(enabled=True, privacy_consent=True, max_attempts=1),
        cache=AgentCache(tmp_path / "fits.json"),
        vocabulary=vocab,
        limits=JereLimits(max_context_chars=4000),
        schema_fingerprint=ontology.schema.fingerprint,
    )
    op_fits, _ = _build_operation(HOUND_CHUNK_15, fits, ontology)
    fits.propose(op_fits, run_id="r:fits")
    assert seen_tools[-1] == []

    # Explicit enable_subject_tools=True binds get_subject_excerpt and search_subject_text.
    explicit = JereExtractor(
        scripted_chat_model([AIMessage(content=reply)]),
        LLMSettings(enabled=True, privacy_consent=True, max_attempts=1),
        cache=AgentCache(tmp_path / "explicit.json"),
        vocabulary=vocab,
        limits=JereLimits(max_context_chars=4000, enable_subject_tools=True),
        schema_fingerprint=ontology.schema.fingerprint,
    )
    op_explicit, _ = _build_operation(HOUND_CHUNK_15, explicit, ontology)
    explicit.propose(op_explicit, run_id="r:explicit")
    assert seen_tools[-1] == ["get_subject_excerpt", "search_subject_text"]
