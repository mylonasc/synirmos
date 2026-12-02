"""Deterministic JERE scoring over annotated fixtures.

The harness compares proposals with labels; it never calls a model, graph, or
storage backend. Structural validity and semantic quality are separate outputs,
and a perfect score on a scripted model is not real-model quality.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from synirmos.core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    RelationCandidate,
)
from synirmos.processing.agentic import (
    JereGold,
    load_jere_gold,
    score_jere,
)
from synirmos.processing.agentic.evidence_spans import evidence_span_for
from tests.test_jere_basic import fake_model, operation_for, provider

FIXTURES = Path(__file__).parent / "fixtures" / "jere"


def _entity(operation, key, name, class_id, quote=None):
    quote = quote or name
    return EntityCandidate(
        operation_id=operation.operation_id,
        local_key=key,
        name=name,
        class_id=class_id,
        evidence=(EvidenceSpan(span=evidence_span_for(operation.subject, quote), quote=quote),),
    )


def _relation(operation, key, subject_key, predicate_id, object_key, quote):
    return RelationCandidate(
        operation_id=operation.operation_id,
        local_key=key,
        subject_key=subject_key,
        predicate_id=predicate_id,
        object_key=object_key,
        evidence=(EvidenceSpan(span=evidence_span_for(operation.subject, quote), quote=quote),),
    )


def _candidates(operation, entities=(), relations=()):
    return ExtractionCandidates(
        operation=operation,
        run_id="run:score",
        entities=tuple(entities),
        relations=tuple(relations),
    )


@pytest.fixture
def gold():
    return load_jere_gold(FIXTURES / "people.json")


def _fixture_operation(gold):
    operation, data = operation_for(gold.text, source="jere:eval", key="people")
    profile = operation.profile.model_copy(
        update={"schema_fingerprint": gold.vocabulary.fingerprint}
    )
    return operation.model_copy(update={"profile": profile}), data


def _fixture_reply(include_second_relation=True):
    relations = [
        {
            "key": "r0",
            "source": "ada",
            "target": "acme",
            "predicate_id": "worksFor",
            "polarity": "positive",
            "evidence_quotes": ["Ada works at Acme"],
        }
    ]
    if include_second_relation:
        relations.append(
            {
                "key": "r1",
                "source": "bob",
                "target": "beta",
                "predicate_id": "worksFor",
                "polarity": "positive",
                "evidence_quotes": ["Bob works at Beta"],
            }
        )
    return json.dumps(
        {
            "entities": [
                {"key": "ada", "name": "Ada", "class_id": "Person", "evidence_quotes": ["Ada"]},
                {
                    "key": "acme",
                    "name": "Acme",
                    "class_id": "Organization",
                    "evidence_quotes": ["Acme"],
                },
                {"key": "bob", "name": "Bob", "class_id": "Person", "evidence_quotes": ["Bob"]},
                {
                    "key": "beta",
                    "name": "Beta",
                    "class_id": "Organization",
                    "evidence_quotes": ["Beta"],
                },
            ],
            "relations": relations,
            "abstained": False,
            "rationale": "Grounded in the fixture text.",
        }
    )


def test_gold_fixture_is_loadable_and_relation_endpoints_resolve(gold):
    assert gold.fixture == "people-v1"
    assert len(gold.entities) == 4
    assert len(gold.relations) == 2

    broken = gold.model_dump(mode="json")
    broken["relations"][0]["object_key"] = "missing"
    with pytest.raises(ValueError, match="gold relation endpoints"):
        JereGold.model_validate(broken)


def test_exact_proposals_score_perfectly(gold):
    operation, data = _fixture_operation(gold)
    entities = [
        _entity(operation, "ada", "Ada", "Person"),
        _entity(operation, "acme", "Acme", "Organization"),
        _entity(operation, "bob", "Bob", "Person"),
        _entity(operation, "beta", "Beta", "Organization"),
    ]
    relations = [
        _relation(operation, "r0", "ada", "worksFor", "acme", "Ada works at Acme"),
        _relation(operation, "r1", "bob", "worksFor", "beta", "Bob works at Beta"),
    ]

    score = score_jere(_candidates(operation, entities, relations), gold, original=data)

    assert score.entities.f1 == score.relations.f1 == 1.0
    assert score.entities.true_positives == 4
    assert score.relations.true_positives == 2
    assert score.structure.evidence_checked is True
    assert score.structure.evidence_failures == 0
    assert score.structure.empty_proposals is False
    assert score.is_structurally_clean() is True


def test_missing_and_extra_proposals_report_precision_and_recall(gold):
    operation, _ = _fixture_operation(gold)
    entities = [
        _entity(operation, "ada", "Ada", "Person"),
        _entity(operation, "acme", "Acme", "Organization"),
        _entity(operation, "bob", "Bob", "Person"),
        _entity(operation, "beta", "Beta", "Organization"),
        _entity(operation, "ex", "Extra", "Person", quote="Bob"),
    ]
    relations = [
        _relation(operation, "r0", "ada", "worksFor", "acme", "Ada works at Acme"),
    ]

    score = score_jere(_candidates(operation, entities, relations), gold)

    assert score.entities.true_positives == 4
    assert score.entities.precision == 0.8
    assert score.entities.recall == 1.0
    assert score.relations.true_positives == 1
    assert score.relations.precision == 1.0
    assert score.relations.recall == 0.5
    assert score.relations.f1 == pytest.approx(0.666667, abs=1e-6)
    assert score.structure.evidence_checked is False


def test_entity_labels_normalize_case_and_whitespace_but_not_class(gold):
    operation, _ = _fixture_operation(gold)
    entities = [
        _entity(operation, "ada", "  ada  ", "Person", quote="Ada"),
        _entity(operation, "acme", "acme", "Person", quote="Acme"),
    ]

    score = score_jere(_candidates(operation, entities), gold)

    assert score.entities.true_positives == 1
    assert score.entities.precision == 0.5
    assert score.entities.recall == 0.25


def test_relations_match_by_endpoint_identity_not_local_keys(gold):
    operation, _ = _fixture_operation(gold)
    entities = [
        _entity(operation, "a", "Ada", "Person"),
        _entity(operation, "b", "Acme", "Organization"),
    ]
    relations = [
        _relation(operation, "z", "a", "worksFor", "b", "Ada works at Acme"),
    ]

    score = score_jere(_candidates(operation, entities, relations), gold)

    assert score.relations.true_positives == 1
    assert score.relations.precision == 1.0
    assert score.relations.recall == 0.5


def test_tampered_evidence_is_reported_without_changing_label_accuracy(gold):
    operation, data = _fixture_operation(gold)
    entity = _entity(operation, "ada", "Ada", "Person", quote="Ada")

    score = score_jere(_candidates(operation, (entity,)), gold, original=b"unrelated")

    assert score.structure.evidence_checked is True
    assert score.structure.evidence_failures == 1
    assert score.entities.true_positives == 1
    assert score.is_structurally_clean() is False


def test_tampered_relation_evidence_is_reported(gold):
    operation, _ = _fixture_operation(gold)
    entities = [
        _entity(operation, "ada", "Ada", "Person", quote="Ada"),
        _entity(operation, "acme", "Acme", "Organization", quote="Acme"),
    ]
    relations = [
        _relation(operation, "r0", "ada", "worksFor", "acme", "Ada works at Acme"),
    ]

    score = score_jere(_candidates(operation, entities, relations), gold, original=b"unrelated")

    assert score.structure.evidence_checked is True
    assert score.structure.evidence_failures == 3
    assert score.relations.true_positives == 1
    assert score.is_structurally_clean() is False


def test_duplicate_proposals_are_counted_without_inflating_scores(gold):
    operation, _ = _fixture_operation(gold)
    ada = _entity(operation, "ada", "Ada", "Person")
    ada_again = _entity(operation, "ada-again", "ada", "Person", quote="Ada")

    score = score_jere(_candidates(operation, (ada, ada_again)), gold)

    assert score.entities.true_positives == 1
    assert score.entities.precision == 1.0
    assert score.structure.predicted_entities == 2
    assert score.structure.duplicate_entities == 1


def test_empty_proposals_are_observable_not_credited(gold):
    operation, _ = _fixture_operation(gold)

    score = score_jere(_candidates(operation), gold)

    assert score.structure.empty_proposals is True
    assert score.entities.precision == 0.0
    assert score.entities.f1 == 0.0
    assert score.relations.f1 == 0.0


def test_empty_gold_and_empty_proposals_are_perfect_but_unchecked(gold):
    operation, _ = _fixture_operation(gold)
    empty = JereGold(fixture="empty-v1", text=gold.text)

    score = score_jere(_candidates(operation), empty)

    assert score.entities.precision == score.entities.recall == 1.0
    assert score.relations.f1 == 1.0
    assert score.is_structurally_clean() is False
    assert score.is_structurally_clean(require_evidence=False) is True


def test_gold_rejects_duplicate_entity_keys():
    with pytest.raises(ValueError, match="gold entity keys must be unique"):
        JereGold(
            fixture="broken",
            text="Ada",
            entities=[
                {"key": "a", "name": "Ada", "class_id": "Person"},
                {"key": "a", "name": "Ada", "class_id": "Person"},
            ],
        )


def test_scripted_provider_matches_the_committed_regression_golden(gold, tmp_path):
    operation, data = _fixture_operation(gold)
    the_provider, _ = provider(fake_model(_fixture_reply()), tmp_path, vocab=gold.vocabulary)

    predicted = the_provider.propose(operation, run_id="run:golden")
    score = score_jere(predicted, gold, original=data)

    expected = json.loads((FIXTURES / "people.expected.json").read_text(encoding="utf-8"))
    assert score.model_dump(mode="json") == expected
    assert score.is_structurally_clean() is True


def test_scripted_partial_reply_changes_only_relation_quality(gold, tmp_path):
    operation, data = _fixture_operation(gold)
    the_provider, _ = provider(
        fake_model(_fixture_reply(include_second_relation=False)),
        tmp_path,
        vocab=gold.vocabulary,
    )

    score = score_jere(the_provider.propose(operation, run_id="run:partial"), gold, original=data)

    assert score.entities.f1 == 1.0
    assert score.relations.true_positives == 1
    assert score.relations.recall == 0.5
    assert score.is_structurally_clean() is True
    assert score.model_dump(mode="json") != json.loads(
        (FIXTURES / "people.expected.json").read_text(encoding="utf-8")
    )
