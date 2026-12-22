"""Model-backed strategies run through the real budget and confidence path.

These tests exist because the studio shipped with ``max_model_calls=0`` in its
operation limits, which made every GLiNER chunk abstain with "no model calls
allowed" while the heuristic baseline masked the bug. A stub gliner2 backend
is injected so the assertions pin the budget, the abstention absence and the
confidence surfacing without torch or checkpoint downloads.
"""

from __future__ import annotations

import pytest
from kg_studio import strategies
from kg_studio.documents import create_document
from kg_studio.models import ClassSpec, PredicateSpec, RunConfig
from kg_studio.neutral import limits_for
from kg_studio.pipeline import run_pipeline
from kg_studio.strategies import gliner as gliner_strategy

from synirmos.extraction.gliner import GlinerExtractor

TEXT = "Ada Lovelace works for Acme Analytics in London."


def _item(text: str, confidence: float) -> dict:
    start = TEXT.index(text)
    return {"text": text, "start": start, "end": start + len(text), "confidence": confidence}


def _payload() -> dict:
    return {
        "entities": {
            "person": [_item("Ada Lovelace", 0.91)],
            "organisation": [_item("Acme Analytics", 0.77)],
            "location": [_item("London", 0.55)],
        },
        "relation_extraction": {
            "works for": [
                {
                    "head": _item("Ada Lovelace", 0.8),
                    "tail": _item("Acme Analytics", 0.8),
                    "confidence": 0.8,
                }
            ]
        },
    }


class _SchemaBuilder:
    """Records the label/description maps the library conditions the backend with."""

    def __init__(self, log: dict) -> None:
        self._log = log

    def entities(self, arg):
        self._log["entities"] = dict(arg)
        return self

    def relations(self, arg):
        self._log["relations"] = dict(arg)
        return self


class StubBackend:
    """Mimics the gliner2 runtime surface the library adapter depends on."""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[tuple] = []
        self.schema_log: dict = {}

    def create_schema(self) -> _SchemaBuilder:
        return _SchemaBuilder(self.schema_log)

    def extract(self, text, schema, **kwargs):
        self.calls.append(("extract", text, kwargs))
        return self.payload

    def extract_long(self, text, schema, **kwargs):
        self.calls.append(("long", text, kwargs))
        return self.payload


def _config() -> RunConfig:
    return RunConfig(
        ner_strategy="gliner",
        resolution_strategy="normalized",
        ner_config={"model_id": "stub/checkpoint", "device": "cpu", "threshold": 0.3},
        classes=[
            ClassSpec(id="onto:person", name="Person"),
            ClassSpec(id="onto:organization", name="Organisation"),
            ClassSpec(id="onto:location", name="Location"),
        ],
        predicates=[
            PredicateSpec(
                id="onto:works_for",
                name="works for",
                subject_classes=["onto:person"],
                object_classes=["onto:organization"],
            )
        ],
    )


def test_operation_limits_allow_model_calls() -> None:
    """The zero-call budget silently abstained every model strategy."""

    assert limits_for().max_model_calls >= 1


def test_gliner_strategy_is_registered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gliner_strategy, "available", lambda: True)
    catalog = strategies.catalog()
    assert "gliner" in strategies.ner_ids()
    assert any(item["id"] == "gliner" for item in catalog["strategies"])


def test_gliner_relex_strategy_registered_and_guarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kg_studio.neutral import build_schema
    from kg_studio.strategies import gliner_relex

    assert "gliner-relex" in strategies.ner_ids()
    monkeypatch.setattr(gliner_relex, "available", lambda: False)
    schema = build_schema([ClassSpec(id="onto:person", name="Person")], [])
    with pytest.raises(strategies.StrategyUnavailable) as excinfo:
        strategies.create_extractor("gliner-relex", schema, [], [], {})
    assert "gliner-relex" in str(excinfo.value.hint)


def test_gliner_run_extracts_with_confidences(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = StubBackend(_payload())

    class Injected(GlinerExtractor):
        def __init__(self, schema, **kwargs):
            kwargs["backend"] = backend
            super().__init__(schema, **kwargs)

    monkeypatch.setattr(gliner_strategy, "GlinerExtractor", Injected)
    monkeypatch.setattr(gliner_strategy, "available", lambda: True)

    document = create_document(TEXT, title="Grounding", media_type="text/plain")
    result = run_pipeline(document, _config(), run_id="run-gliner")

    assert not [w for w in result["warnings"] if "no model calls" in w]
    assert backend.calls, "the stub backend was never called"
    by_name = {item["name"]: item for item in result["extraction_entities"]}
    assert set(by_name) == {"Ada Lovelace", "Acme Analytics", "London"}
    assert by_name["Ada Lovelace"]["confidence"] == pytest.approx(0.91)
    assert by_name["London"]["confidence"] == pytest.approx(0.55)
    assert len(result["relations"]) == 1
    assert result["relations"][0]["confidence"] == pytest.approx(0.8)
    assert result["relations"][0]["predicate_id"] == "onto:works_for"


def test_gliner_conditions_schema_with_label_descriptions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-blank class/predicate descriptions must reach the gliner2 schema."""

    backend = StubBackend(_payload())

    class Injected(GlinerExtractor):
        def __init__(self, schema, **kwargs):
            kwargs["backend"] = backend
            super().__init__(schema, **kwargs)

    monkeypatch.setattr(gliner_strategy, "GlinerExtractor", Injected)
    monkeypatch.setattr(gliner_strategy, "available", lambda: True)

    config = RunConfig(
        ner_strategy="gliner",
        resolution_strategy="normalized",
        ner_config={"model_id": "stub/checkpoint", "device": "cpu", "threshold": 0.3},
        classes=[
            ClassSpec(id="onto:person", name="Person", description="A named natural person."),
            ClassSpec(id="onto:organization", name="Organisation"),
            ClassSpec(id="onto:location", name="Location", description="A city or place."),
        ],
        predicates=[
            PredicateSpec(
                id="onto:works_for",
                name="works for",
                description="The person is employed by the organisation.",
                subject_classes=["onto:person"],
                object_classes=["onto:organization"],
            )
        ],
    )
    document = create_document(TEXT, title="Hints", media_type="text/plain")
    result = run_pipeline(document, config, run_id="run-hints")

    assert not [w for w in result["warnings"] if "no model calls" in w]
    assert backend.schema_log["entities"] == {
        "Person": "A named natural person.",
        "Organisation": "Organisation",
        "Location": "A city or place.",
    }
    assert backend.schema_log["relations"] == {
        "works for": "The person is employed by the organisation."
    }


def test_gliner_relex_receives_label_descriptions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The relex adapter forwards descriptions; v1 conditions entities only."""

    from kg_studio import strategies
    from kg_studio.neutral import build_schema
    from kg_studio.strategies import gliner_relex

    captured: dict = {}

    class FakeRelex:
        def __init__(self, schema, **kwargs):
            captured["schema"] = schema
            captured.update(kwargs)

    monkeypatch.setattr(gliner_relex, "available", lambda: True)
    monkeypatch.setattr(gliner_relex, "GlinerRelexExtractor", FakeRelex)

    classes = [
        ClassSpec(id="onto:person", name="Person", description="A named natural person."),
        ClassSpec(id="onto:location", name="Location"),
    ]
    predicates = [
        PredicateSpec(id="onto:works_for", name="works for", description="employment"),
        PredicateSpec(id="onto:born_in", name="born in"),
    ]
    config, _warnings = strategies.normalize_ner_config(
        "gliner-relex", {"model_id": "stub/checkpoint"}
    )
    strategies.create_extractor(
        "gliner-relex", build_schema(classes, predicates), classes, predicates, config
    )

    assert captured["label_descriptions"] == {"onto:person": "A named natural person."}
    assert captured["predicate_descriptions"] == {"onto:works_for": "employment"}
