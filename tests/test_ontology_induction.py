"""Scripted corpus induction through the admission and grounding boundary."""

import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from synirmos.core.contracts import ArtifactSpec, SourceKey, json_fingerprint
from synirmos.core.documents import ContentMismatchError, TextDocument
from synirmos.core.extraction import ExtractionSubject
from synirmos.core.graph import ApprovalStatus, GraphScope, SnapshotPin, Visibility
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.processing.ontology.induction import CorpusPassage, InductionLimits, run_induction
from synirmos.processing.ontology.models import OntologyClass
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.sources.text_document import capture_text

NOW = datetime(2026, 12, 1, tzinfo=UTC)
HASH = json_fingerprint({})
TEXT = "Résumé: Method X was proposed in 2020."


@pytest.fixture
def inputs():
    timing = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
    captured = capture_text(
        TEXT,
        document=TextDocument(key=SourceKey(source_instance="sample", native_key="paper")),
        timing=timing,
        media_type="text/plain",
    )
    from synirmos.core.documents import SourceSpan

    span = SourceSpan(
        revision_id=captured.revision.revision_id,
        content=captured.revision.content,
        start=0,
        end=len(captured.data),
    )
    subject = ExtractionSubject(
        revision=captured.revision,
        span=span,
        text=TEXT,
        visibility=Visibility(
            source_instance="sample",
            collection_ids=("papers",),
            approval=ApprovalStatus.APPROVED,
            timing=timing,
        ),
    )
    scope = GraphScope(
        principal_id="reviewer",
        authorization_fingerprint=HASH,
        collection_ids=("papers",),
        source_instances=("sample",),
        snapshot=SnapshotPin(
            database_id="fixture",
            snapshot_id="pin",
            provenance_fingerprint=HASH,
            point=ReadPoint(valid_time=NOW, info_horizon=NOW),
            ontology_release="release:v1",
            graph_profile_fingerprint=HASH,
        ),
    )
    registry, _ = OntologyRegistry(updated_at=NOW).register_class(
        OntologyClass(class_id="onto:method", name="Method", definition="A research technique."),
        at=NOW,
    )
    spec = ArtifactSpec(
        implementation="test:script", implementation_version="1", config_fingerprint=HASH
    )
    return dict(
        sample=(CorpusPassage(subject, captured.data),),
        scope=scope,
        release=registry.release("v1", at=NOW, created_by="reviewer"),
        release_id="release:v1",
        model=spec,
        prompt=spec,
    )


def test_grounded_corpus_proposals(inputs):
    def backend(request, max_reply_bytes):
        payload = json.loads(request)
        assert payload["classes"][0]["definition"] == "A research technique."
        assert payload["passages"] == [{"handle": 0, "text": TEXT}]
        assert max_reply_bytes == InductionLimits().max_reply_bytes
        return json.dumps(
            {
                "proposals": [
                    {
                        "kind": "class",
                        "name": "Date",
                        "definition": "A calendar date or year.",
                        "citations": [{"passage": 0, "quote": "2020"}],
                    },
                    {
                        "kind": "property",
                        "name": "proposed in",
                        "definition": "When a method was proposed.",
                        "domains": ["onto:method"],
                        "ranges": ["Date"],
                        "citations": [{"passage": 0, "quote": "Method X was proposed in 2020"}],
                    },
                ]
            }
        ).encode()

    run = run_induction(**inputs, propose=backend)
    assert run.abstention is None and run.model_calls == 1
    assert run.request_digest and run.request_bytes > 0 and run.reply_bytes > 0
    assert run.release_fingerprint == inputs["release"].fingerprint
    assert [item.kind for item in run.proposals] == ["class", "property"]
    original = inputs["sample"][0].original
    for item in run.proposals:
        item.evidence[0].verify(original)
    assert run.proposals[0].evidence[0].span.start == original.index(b"2020")


def _unexpected_call(*_args):
    pytest.fail("backend was called before admission")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"sample": ()}, "empty_sample"),
        ({"limits": InductionLimits(max_passages=0)}, "sample_budget"),
        ({"limits": InductionLimits(max_source_bytes=0)}, "sample_budget"),
        ({"limits": InductionLimits(max_terms=0)}, "term_budget"),
        ({"limits": InductionLimits(max_request_bytes=0)}, "request_budget"),
    ],
)
def test_admission_abstains_without_dispatch(inputs, changes, reason):
    run = run_induction(**(inputs | changes), propose=_unexpected_call)
    assert run.abstention == reason and run.model_calls == 0 and not run.proposals


def test_pin_scope_and_original_are_checked_before_dispatch(inputs):
    with pytest.raises(ValueError, match="pinned release"):
        run_induction(**(inputs | {"release_id": "wrong"}), propose=_unexpected_call)
    scope = inputs["scope"].model_copy(update={"collection_ids": ("different",)})
    with pytest.raises(ValueError, match="effective scope"):
        run_induction(**(inputs | {"scope": scope}), propose=_unexpected_call)
    corrupted = replace(inputs["sample"][0], original=b"x" * len(TEXT.encode()))
    with pytest.raises(ContentMismatchError):
        run_induction(**(inputs | {"sample": (corrupted,)}), propose=_unexpected_call)


@pytest.mark.parametrize(("quote", "handle"), [("invented", 0), ("2020", 1), ("e", 0)])
def test_rejects_unverifiable_citations(inputs, quote, handle):
    raw = json.dumps(
        {
            "proposals": [
                {
                    "kind": "class",
                    "name": "Date",
                    "definition": "Year",
                    "citations": [{"passage": handle, "quote": quote}],
                }
            ]
        }
    ).encode()
    run = run_induction(**inputs, propose=lambda *_: raw)
    assert run.abstention == "invalid_reply" and run.model_calls == 1 and not run.proposals


def test_oversized_reply_is_not_parsed(inputs):
    run = run_induction(
        **inputs, propose=lambda *_: b"not json", limits=InductionLimits(max_reply_bytes=1)
    )
    assert run.abstention == "reply_budget" and run.reply_bytes == 8
