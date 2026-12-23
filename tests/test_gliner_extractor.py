"""GLiNER extractor port conformance and translation rules, fully offline.

A GLiNER-shaped stub backend drives the whole proposal path so the byte
grounding, closed-vocabulary projection, dedup, evidence and budget rules are
pinned without torch or a checkpoint download. The real-checkpoint test is
opt-in (``SYNIRMOS_MODEL_TESTS=1``) and pinned to CPU.
"""

from __future__ import annotations

import os
import sys
import types
from datetime import UTC, datetime

import pytest

from synirmos.core.context import ExposureSet
from synirmos.core.contracts import ArtifactSpec, SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import ExtractionLimits, ExtractionOperation
from synirmos.core.graph import (
    ApprovalStatus,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    Visibility,
)
from synirmos.core.ports.extraction import Extractor
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction import gliner as gliner_module
from synirmos.extraction.gliner import (
    CPU_TEST_MODEL_ID,
    DEFAULT_MODEL_ID,
    GlinerExtractor,
    _resolve_device,
    derive_label,
)
from synirmos.extraction.profiles import profile_for_schema, propose_and_validate
from synirmos.extraction.schema import ExtractionSchema
from synirmos.extraction.subjects import subject_for_span
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.sources.text_document import capture_text

NOW = datetime(2026, 11, 29, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
PERSON = "onto:person"
ORG = "onto:organization"
WORKS = "onto:works_for"

ASCII_TEXT = "Ada Lovelace works for Acme Analytics in London."
UNICODE_TEXT = "Νικόλαος Παπαδάκης works for Synirmos in Athína."


def release_v1():
    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=PERSON, name="Person"), at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=ORG, name="Organization"), at=NOW)
    registry, _ = registry.register_property(
        OntologyProperty(property_id=WORKS, name="worksFor", domains=(PERSON,), ranges=(ORG,)),
        at=NOW,
    )
    return registry.release("v1", at=NOW, created_by="test")


def release_v2():
    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=PERSON, name="Person"), at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=ORG, name="Organization"), at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id="onto:concept", name="C"), at=NOW)
    registry, _ = registry.register_property(
        OntologyProperty(property_id=WORKS, name="worksFor", domains=(PERSON,), ranges=(ORG,)),
        at=NOW,
    )
    return registry.release("v2", at=NOW, created_by="test")


def _spec(name: str) -> ArtifactSpec:
    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )


def _operation(text: str, schema, *, limits: ExtractionLimits | None = None):
    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance="gliner:test", native_key="one")),
        timing=TIMING,
        media_type="text/plain",
    )
    parsed = TextParser().parse(captured.revision, captured.data)
    vis = Visibility(
        source_instance="gliner:test",
        collection_ids=("gliner:test:col",),
        approval=ApprovalStatus.APPROVED,
        timing=TIMING,
    )
    subject = subject_for_span(captured.revision, parsed.text_span, parsed.text, vis)
    point = ReadPoint(valid_time=NOW, info_horizon=NOW)
    pin = SnapshotPin(
        database_id="test:db",
        snapshot_id="s:1",
        provenance_fingerprint=json_fingerprint("p"),
        graph_profile_fingerprint=json_fingerprint("g"),
        point=point,
        ontology_release="v1",
    )
    scope = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=("gliner:test:col",),
        source_instances=("gliner:test",),
    ).restrict(ScopeRequest(point=point))
    profile = profile_for_schema(
        schema,
        ontology_release="v1",
        task=_spec("task"),
        model=_spec("model"),
        prompt=_spec("prompt"),
        tools=_spec("tools"),
        limits=limits,
    )
    operation = ExtractionOperation(
        subject=subject, profile=profile, exposure=ExposureSet(scope=scope, contexts=())
    )
    return operation, captured


class _SchemaBuilder:
    def __init__(self) -> None:
        self.entities_arg = None
        self.relations_arg = None

    def entities(self, arg):
        self.entities_arg = arg
        return self

    def relations(self, arg):
        self.relations_arg = arg
        return self


class StubBackend:
    """Mimics the gliner2 runtime surface the adapter depends on."""

    def __init__(self, payload, long_payload=None) -> None:
        self.payload = payload
        self.long_payload = long_payload
        self.calls: list[tuple] = []
        self.last_schema: _SchemaBuilder | None = None

    def create_schema(self) -> _SchemaBuilder:
        self.last_schema = _SchemaBuilder()
        return self.last_schema

    def extract(self, text, schema, **kwargs):
        self.calls.append(("extract", text, kwargs))
        return self.payload

    def extract_long(self, text, schema, **kwargs):
        self.calls.append(("long", text, kwargs))
        return self.long_payload if self.long_payload is not None else self.payload


def _item(text: str, whole: str, confidence: float = 0.9, occurrence: int = 1) -> dict:
    position = -1
    for _ in range(occurrence):
        position = whole.index(text, position + 1)
    return {"text": text, "start": position, "end": position + len(text), "confidence": confidence}


def _payload(whole: str, entities: dict, relations: dict | None = None) -> dict:
    return {
        "entities": {
            label: [dict(i) if isinstance(i, dict) else i for i in items]
            for label, items in entities.items()
        },
        "relation_extraction": relations or {},
    }


def _extractor(schema, payload, **kwargs) -> tuple[GlinerExtractor, StubBackend]:
    backend = StubBackend(payload)
    kwargs.setdefault("device", "cpu")
    return GlinerExtractor(schema, backend=backend, **kwargs), backend


def test_conforms_to_port_and_validates_cleanly():
    schema = compile_schema(release_v1())
    payload = _payload(
        ASCII_TEXT,
        {
            "person": [_item("Ada Lovelace", ASCII_TEXT)],
            "organization": [_item("Acme Analytics", ASCII_TEXT)],
        },
        {
            "works_for": [
                {
                    "head": _item("Ada Lovelace", ASCII_TEXT, 0.8),
                    "tail": _item("Acme Analytics", ASCII_TEXT, 0.8),
                    "confidence": 0.8,
                }
            ]
        },
    )
    extractor, backend = _extractor(schema, payload)
    assert isinstance(extractor, Extractor)
    operation, captured = _operation(ASCII_TEXT, schema)
    candidates = extractor.propose(operation, run_id="run:1")
    assert {e.class_id for e in candidates.entities} == {PERSON, ORG}
    assert candidates.relations[0].predicate_id == WORKS
    assert backend.calls[0][0] == "extract"
    # Byte spans must survive verification against the original captured bytes.
    for candidate in (*candidates.entities, *candidates.relations):
        for evidence in candidate.evidence:
            raw = captured.data[evidence.span.start : evidence.span.end]
            assert raw.decode() == evidence.quote
    valid, gaps = propose_and_validate(operation, extractor, schema, captured.data, run_id="run:2")
    assert gaps == ()
    assert len(valid.entities) == 2 and len(valid.relations) == 1


def test_report_confidences_use_final_local_keys():
    schema = compile_schema(release_v1())
    text = "Ada Lovelace works for Acme Analytics. Ada Lovelace works for Acme Analytics."
    payload = _payload(
        text,
        {
            "person": [
                _item("Ada Lovelace", text, 0.4, occurrence=1),
                _item("Ada Lovelace", text, 0.9, occurrence=2),
            ],
            "organization": [_item("Acme Analytics", text, 0.6, occurrence=1)],
        },
        {
            "works_for": [
                {
                    "head": _item("Ada Lovelace", text, 0.8, occurrence=1),
                    "tail": _item("Acme Analytics", text, 0.8, occurrence=1),
                    "confidence": 0.1,  # under threshold: consumed r0, never emitted
                },
                {
                    "head": _item("Ada Lovelace", text, 0.8, occurrence=2),
                    "tail": _item("Acme Analytics", text, 0.8, occurrence=1),
                    "confidence": 0.8,
                },
            ]
        },
    )
    extractor, _ = _extractor(schema, payload)
    operation, _captured = _operation(text, schema)
    candidates = extractor.propose(operation, run_id="run:conf")
    conf = extractor.report.confidences
    assert conf, "confidences must be recorded when the backend scores items"
    assert {key for key in conf if key.startswith("e")} == {
        entity.local_key for entity in candidates.entities
    }
    assert {key for key in conf if key.startswith("r")} == {
        relation.local_key for relation in candidates.relations
    }
    person_key = next(e.local_key for e in candidates.entities if e.name == "Ada Lovelace")
    # Per-entity confidence is the maximum across that entity's mentions.
    assert conf[person_key] == pytest.approx(0.9)
    org_key = next(e.local_key for e in candidates.entities if e.name == "Acme Analytics")
    assert conf[org_key] == pytest.approx(0.6)
    # The surviving relation was created as r1 but re-keyed to r0 after the
    # low-confidence sibling abstained; the confidence follows the new key.
    assert candidates.relations[0].local_key == "r0"
    assert conf["r0"] == pytest.approx(0.8)


def test_unicode_offsets_map_to_exact_byte_spans():
    schema = compile_schema(release_v1())
    payload = _payload(
        UNICODE_TEXT,
        {
            "person": [_item("Νικόλαος Παπαδάκης", UNICODE_TEXT)],
            "organization": [_item("Synirmos", UNICODE_TEXT)],
        },
    )
    extractor, _ = _extractor(schema, payload)
    operation, captured = _operation(UNICODE_TEXT, schema)
    candidates = extractor.propose(operation, run_id="run:uni")
    person = next(e for e in candidates.entities if e.class_id == PERSON)
    evidence = person.evidence[0]
    raw = captured.data[evidence.span.start : evidence.span.end]
    assert raw.decode() == "Νικόλαος Παπαδάκης"
    assert len(raw) > len("Νικόλαος Παπαδάκης")  # multibyte: byte span exceeds char span


def test_closed_vocabulary_drops_off_schema_and_ungrounded_items():
    schema = compile_schema(release_v1())
    payload = _payload(
        ASCII_TEXT,
        {
            "person": [
                _item("Ada Lovelace", ASCII_TEXT),
                {"text": "Ada Lovelace", "start": 0, "end": 99, "confidence": 0.9},
                {"text": "wrong text", "start": 0, "end": 12, "confidence": 0.9},
                "Ada Lovelace",
            ],
            "city": [_item("London", ASCII_TEXT)],
        },
    )
    extractor, _ = _extractor(schema, payload)
    operation, captured = _operation(ASCII_TEXT, schema)
    candidates = extractor.propose(operation, run_id="run:drop")
    report = extractor.report
    assert [e.class_id for e in candidates.entities] == [PERSON]
    assert report.dropped_off_schema == 1
    assert report.dropped_ungrounded == 3
    valid, gaps = propose_and_validate(
        operation, extractor, schema, captured.data, run_id="run:drop"
    )
    assert gaps == () and len(valid.entities) == 1


def test_confidence_threshold_filters_without_inventing_output():
    schema = compile_schema(release_v1())
    payload = _payload(
        ASCII_TEXT,
        {
            "person": [_item("Ada Lovelace", ASCII_TEXT, confidence=0.1)],
            "organization": [_item("Acme Analytics", ASCII_TEXT, confidence=0.95)],
        },
    )
    extractor, _ = _extractor(schema, payload)
    operation, _ = _operation(ASCII_TEXT, schema)
    candidates = extractor.propose(operation, run_id="run:conf")
    assert [e.class_id for e in candidates.entities] == [ORG]
    assert extractor.report.dropped_low_confidence == 1

    loose, _ = _extractor(schema, payload, threshold=0.05)
    kept = loose.propose(operation, run_id="run:conf2")
    assert {e.class_id for e in kept.entities} == {PERSON, ORG}


def test_repeated_mentions_merge_into_one_candidate_with_both_spans():
    schema = compile_schema(release_v1())
    text = "Ada Lovelace wrote notes. Ada Lovelace liked notes."
    payload = _payload(
        text,
        {
            "person": [
                _item("Ada Lovelace", text, occurrence=1),
                _item("Ada Lovelace", text, occurrence=2),
            ]
        },
    )
    extractor, _ = _extractor(schema, payload)
    operation, _ = _operation(text, schema)
    candidates = extractor.propose(operation, run_id="run:dup")
    assert len(candidates.entities) == 1
    assert len(candidates.entities[0].evidence) == 2
    quotes = [e.quote for e in candidates.entities[0].evidence]
    assert quotes == ["Ada Lovelace", "Ada Lovelace"]


def test_relation_endpoints_bind_to_declared_keys_and_off_schema_is_dropped():
    schema = compile_schema(release_v1())
    payload = _payload(
        ASCII_TEXT,
        {
            "person": [_item("Ada Lovelace", ASCII_TEXT)],
            "organization": [_item("Acme Analytics", ASCII_TEXT)],
        },
        {
            "works_for": [
                {
                    "head": _item("Ada Lovelace", ASCII_TEXT),
                    "tail": _item("Acme Analytics", ASCII_TEXT),
                }
            ],
            # located_in is not in the compiled vocabulary: off-schema whole relation.
            "located_in": [
                {"head": _item("Acme Analytics", ASCII_TEXT), "tail": _item("London", ASCII_TEXT)}
            ],
        },
    )
    extractor, _ = _extractor(schema, payload)
    operation, captured = _operation(ASCII_TEXT, schema)
    candidates = extractor.propose(operation, run_id="run:rel")
    assert [r.predicate_id for r in candidates.relations] == [WORKS]
    assert extractor.report.dropped_off_schema == 1
    keys = {e.local_key for e in candidates.entities}
    relation = candidates.relations[0]
    assert {relation.subject_key, relation.object_key} == keys
    covered = ASCII_TEXT[: ASCII_TEXT.index("Acme Analytics") + len("Acme Analytics")]
    assert relation.evidence[0].quote == covered
    valid, gaps = propose_and_validate(
        operation, extractor, schema, captured.data, run_id="run:rel"
    )
    assert gaps == () and len(valid.relations) == 1


def test_dangling_relation_endpoints_are_dropped_not_invented():
    schema = compile_schema(release_v1())
    payload = _payload(
        ASCII_TEXT,
        {"person": [_item("Ada Lovelace", ASCII_TEXT)]},
        {
            "works_for": [
                {"head": _item("Ada Lovelace", ASCII_TEXT), "tail": _item("London", ASCII_TEXT)}
            ]
        },
    )
    extractor, _ = _extractor(schema, payload)
    operation, _ = _operation(ASCII_TEXT, schema, limits=ExtractionLimits(max_entities=1))
    candidates = extractor.propose(operation, run_id="run:dangle")
    assert candidates.entities and candidates.relations == ()
    assert extractor.report.dropped_dangling == 1


def test_budget_and_limit_abstentions_call_no_backend():
    schema = compile_schema(release_v1())
    payload = _payload(ASCII_TEXT, {"person": [_item("Ada Lovelace", ASCII_TEXT)]})
    operation, _ = _operation(ASCII_TEXT, schema)

    no_calls, backend = _extractor(schema, payload)
    strict = operation.profile.model_copy(update={"limits": ExtractionLimits(max_model_calls=0)})
    operation = operation.model_copy(update={"profile": strict})
    result = no_calls.propose(operation, run_id="run:b1")
    assert result.entities == () and no_calls.report.abstained
    assert "no model calls" in (no_calls.report.reason or "")

    tiny, backend2 = _extractor(schema, payload)
    tight = operation.profile.model_copy(
        update={"limits": ExtractionLimits(max_model_calls=1, max_input_tokens=1)}
    )
    tiny.propose(operation.model_copy(update={"profile": tight}), run_id="run:b2")
    assert "input-token budget" in (tiny.report.reason or "")

    zeroed, _ = _extractor(schema, payload)
    zero = operation.profile.model_copy(
        update={"limits": ExtractionLimits(max_entities=0, max_relations=0)}
    )
    zeroed.propose(operation.model_copy(update={"profile": zero}), run_id="run:b3")
    assert "candidate limits are zero" in (zeroed.report.reason or "")
    assert backend.calls == [] and backend2.calls == []


def test_entity_limits_truncate_deterministically():
    schema = compile_schema(release_v1())
    text = "Ada works for Acme in London with Bob at Zeta under Carol."
    payload = _payload(
        text,
        {
            "person": [_item(n, text) for n in ("Ada", "Bob", "Carol")],
            "organization": [_item(n, text) for n in ("Acme", "Zeta")],
        },
    )
    extractor, _ = _extractor(schema, payload)
    operation, _ = _operation(text, schema, limits=ExtractionLimits(max_entities=2))
    candidates = extractor.propose(operation, run_id="run:cap")
    assert len(candidates.entities) == 2
    # Deterministic order is (class, offset): onto:organization sorts before onto:person.
    assert [e.name for e in candidates.entities] == ["Acme", "Zeta"]
    assert extractor.report.truncated == 3


def test_fingerprint_and_run_id_guards():
    v1 = compile_schema(release_v1())
    v2 = compile_schema(release_v2())
    assert v2.fingerprint != v1.fingerprint
    payload = _payload(ASCII_TEXT, {"person": [_item("Ada Lovelace", ASCII_TEXT)]})
    extractor, _ = _extractor(v2, payload)
    operation, _ = _operation(ASCII_TEXT, v1)
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        extractor.propose(operation, run_id="run:x")
    with pytest.raises(ValueError, match="nonblank run_id"):
        extractor.propose(operation, run_id="  ")


def test_backend_and_constructor_validation():
    schema = compile_schema(release_v1())

    class Bad:
        pass

    with pytest.raises(TypeError, match="create_schema"):
        GlinerExtractor(schema, backend=Bad())
    with pytest.raises(TypeError, match="ExtractionSchema"):
        GlinerExtractor("not-a-schema")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="nonblank model_id"):
        GlinerExtractor(schema, model_id=" ")
    with pytest.raises(ValueError, match="device must be one of"):
        GlinerExtractor(schema, device="tpu")
    with pytest.raises(ValueError, match="threshold"):
        GlinerExtractor(schema, device="cpu", threshold=1.5)
    with pytest.raises(ValueError, match="quantization"):
        GlinerExtractor(schema, device="cpu", quantize=True)
    with pytest.raises(ValueError, match="chunk"):
        GlinerExtractor(schema, device="cpu", long_chunk_overlap=64, long_chunk_words=32)


def test_loader_injection_receives_resolved_cpu_device():
    schema = compile_schema(release_v1())
    seen: dict = {}

    def loader(model_id, **kwargs):
        seen["model_id"] = model_id
        seen.update(kwargs)
        return StubBackend(_payload(ASCII_TEXT, {}))

    extractor = GlinerExtractor(schema, model_id=CPU_TEST_MODEL_ID, device="cpu", loader=loader)
    operation, _ = _operation(ASCII_TEXT, schema)
    extractor.propose(operation, run_id="run:load")
    assert seen["model_id"] == CPU_TEST_MODEL_ID
    assert seen["device"] == "cpu"
    assert seen["word_splitter"] == "whitespace" and seen["compile_model"] is False


def test_long_document_uses_chunked_helper_and_remaps_global_offsets():
    schema = compile_schema(release_v1())
    filler = "Quarterly overview paragraph. " * 8
    text = filler + "Ada Lovelace works for Acme Analytics."
    payload = _payload(
        text,
        {
            "person": [_item("Ada Lovelace", text)],
            "organization": [_item("Acme Analytics", text)],
        },
    )
    extractor, backend = _extractor(schema, payload, long_above_chars=100)
    operation, _ = _operation(text, schema)
    candidates = extractor.propose(operation, run_id="run:long")
    assert extractor.report.long_document is True
    method, _, kwargs = backend.calls[0]
    assert method == "long" and kwargs["chunk_size"] == 384 and kwargs["chunk_overlap"] == 64
    assert len(candidates.entities) == 2


def test_specs_track_checkpoint_threshold_and_device():
    schema = compile_schema(release_v1())
    extractor, _ = _extractor(schema, {})
    assert extractor.task_spec.implementation == "synirmos:extraction/gliner2"
    assert extractor.model_spec.implementation == f"gliner2:{DEFAULT_MODEL_ID}"
    assert extractor.prompt_spec.config_fingerprint == extractor.tools_spec.config_fingerprint
    assert extractor.task_spec.config_fingerprint != extractor.model_spec.config_fingerprint

    moved, _ = _extractor(schema, {}, device="cuda", model_id=CPU_TEST_MODEL_ID, threshold=0.5)
    assert moved.model_spec.config_fingerprint != extractor.model_spec.config_fingerprint
    assert moved.task_spec.config_fingerprint != extractor.task_spec.config_fingerprint


def test_label_projection_is_explicit_and_collision_checked():
    assert derive_label("onto:person") == "person"
    assert derive_label("http://x.org/ns/person") == "person"
    assert derive_label("person") == "person"

    clash = ExtractionSchema(allowed_classes=("onto:a/person", "onto:b/person"))
    with pytest.raises(ValueError, match="collides"):
        GlinerExtractor(clash, device="cpu")

    schema = compile_schema(release_v1())
    extractor, backend = _extractor(
        schema,
        _payload(ASCII_TEXT, {}),
        class_labels={PERSON: "executive"},
        label_descriptions={PERSON: "Named people and executives"},
    )
    operation, _ = _operation(ASCII_TEXT, schema)
    extractor.propose(operation, run_id="run:labels")
    assert backend.last_schema.entities_arg == {
        "executive": "Named people and executives",
        "organization": "organization",
    }
    assert set(backend.last_schema.relations_arg) == {"works_for"}


def test_predicate_descriptions_condition_the_backend_schema():
    schema = compile_schema(release_v1())
    described = "Employment link between a person and an organization"
    extractor, backend = _extractor(
        schema,
        _payload(ASCII_TEXT, {}),
        predicate_descriptions={WORKS: described},
    )
    operation, _ = _operation(ASCII_TEXT, schema)
    extractor.propose(operation, run_id="run:pred-descriptions")
    assert backend.last_schema.relations_arg == {"works_for": described}

    bare_extractor, bare_backend = _extractor(schema, _payload(ASCII_TEXT, {}))
    bare_extractor.propose(operation, run_id="run:no-pred-descriptions")
    assert bare_backend.last_schema.relations_arg == {"works_for": ""}
    assert bare_extractor.task_spec.config_fingerprint != extractor.task_spec.config_fingerprint

    with pytest.raises(ValueError, match="predicate_descriptions for predicates outside"):
        GlinerExtractor(schema, device="cpu", predicate_descriptions={"onto:missing": "x"})


def test_blank_label_override_is_rejected_not_silently_ignored():
    schema = compile_schema(release_v1())
    with pytest.raises(ValueError, match="nonblank GLiNER label"):
        GlinerExtractor(schema, device="cpu", class_labels={PERSON: "   "})


def test_default_loader_calls_gliner2_with_resolved_options(monkeypatch):
    calls: dict = {}

    class FakeAuto:
        @classmethod
        def from_pretrained(cls, model_id, **kwargs):
            calls["model_id"] = model_id
            calls.update(kwargs)
            return StubBackend(_payload(ASCII_TEXT, {}))

    monkeypatch.setitem(sys.modules, "gliner2", types.SimpleNamespace(AutoExtractor=FakeAuto))
    schema = compile_schema(release_v1())
    extractor = GlinerExtractor(schema, model_id=CPU_TEST_MODEL_ID, device="cpu")
    operation, _ = _operation(ASCII_TEXT, schema)
    extractor.propose(operation, run_id="run:default-loader")
    assert calls == {
        "model_id": CPU_TEST_MODEL_ID,
        "map_location": "cpu",
        "quantize": False,
        "compile": False,
        "word_splitter": "whitespace",
    }


def test_auto_device_resolution_prefers_cuda_then_mps_then_cpu(monkeypatch):
    def fake_torch(cuda: bool, mps):
        backends = types.SimpleNamespace(mps=mps) if mps is not None else None
        return types.SimpleNamespace(
            cuda=types.SimpleNamespace(is_available=lambda: cuda), backends=backends
        )

    monkeypatch.setitem(sys.modules, "torch", fake_torch(True, None))
    assert _resolve_device("auto") == "cuda"
    mps = types.SimpleNamespace(is_available=lambda: True)
    monkeypatch.setitem(sys.modules, "torch", fake_torch(False, mps))
    assert _resolve_device("auto") == "mps"
    monkeypatch.setitem(sys.modules, "torch", fake_torch(False, None))
    assert _resolve_device("auto") == "cpu"
    assert _resolve_device("cpu") == "cpu"  # explicit pins never probe


def test_distribution_version_falls_back_when_extra_absent(monkeypatch):
    from importlib import metadata as md

    def boom(name):
        raise md.PackageNotFoundError(name)

    monkeypatch.setattr(gliner_module.metadata, "version", boom)
    schema = compile_schema(release_v1())
    extractor, _ = _extractor(schema, {})
    assert extractor.model_spec.implementation_version == "not-installed"


def test_blank_text_and_empty_vocabulary_abstain_without_backend_calls():
    schema = compile_schema(release_v1())
    payload = _payload(ASCII_TEXT, {"person": [_item("Ada Lovelace", ASCII_TEXT)]})
    extractor, backend = _extractor(schema, payload)
    operation, _ = _operation("   ", schema)
    extractor.propose(operation, run_id="run:blank")
    assert extractor.report.abstained and "empty subject text" in (extractor.report.reason or "")

    empty_schema = ExtractionSchema(allowed_classes=(), allowed_predicates=())
    none_extractor, none_backend = _extractor(empty_schema, payload)
    empty_operation, _ = _operation(ASCII_TEXT, empty_schema)
    none_extractor.propose(empty_operation, run_id="run:empty-vocab")
    assert none_extractor.report.abstained and "vocabulary is empty" in (
        none_extractor.report.reason or ""
    )
    assert backend.calls == [] and none_backend.calls == []


def test_long_subject_without_chunked_helper_fails_loudly():
    schema = compile_schema(release_v1())
    text = "Quarterly overview paragraph. " * 8 + "Ada Lovelace works for Acme Analytics."

    class NoLongBackend(StubBackend):
        extract_long = None  # type: ignore[assignment]

    backend = NoLongBackend(_payload(text, {}))
    extractor = GlinerExtractor(schema, device="cpu", backend=backend, long_above_chars=100)
    operation, _ = _operation(text, schema)
    with pytest.raises(RuntimeError, match="extract_long"):
        extractor.propose(operation, run_id="run:nolong")


def test_relation_items_confidence_and_evidence_cap_are_enforced():
    schema = compile_schema(release_v1())
    relation = {
        "head": _item("Ada Lovelace", ASCII_TEXT),
        "tail": _item("Acme Analytics", ASCII_TEXT),
    }
    payload = _payload(
        ASCII_TEXT,
        {
            "person": [_item("Ada Lovelace", ASCII_TEXT)],
            "organization": [_item("Acme Analytics", ASCII_TEXT)],
        },
        {"works_for": [dict(relation, confidence=0.05), "not-a-dict"]},
    )
    extractor, _ = _extractor(schema, payload)
    operation, _ = _operation(ASCII_TEXT, schema)
    candidates = extractor.propose(operation, run_id="run:bad-rels")
    assert candidates.relations == ()
    assert extractor.report.dropped_low_confidence == 1
    assert extractor.report.dropped_ungrounded == 1

    tight_evidence = _payload(
        ASCII_TEXT,
        {
            "person": [_item("Ada Lovelace", ASCII_TEXT)],
            "organization": [_item("Acme Analytics", ASCII_TEXT)],
        },
        {"works_for": [dict(relation)]},
    )
    capped, _ = _extractor(schema, tight_evidence, max_relation_evidence_chars=5)
    capped.propose(operation, run_id="run:cap-rel")
    assert capped.report.dropped_ungrounded == 1 and capped.report.dropped_dangling == 0


def test_relation_and_evidence_budgets_truncate_deterministically():
    schema = compile_schema(release_v1())
    text = "Ada works for Acme. Bob works for Zeta."
    payload = _payload(
        text,
        {
            "person": [_item("Ada", text), _item("Bob", text)],
            "organization": [_item("Acme", text), _item("Zeta", text)],
        },
        {
            "works_for": [
                {"head": _item("Ada", text), "tail": _item("Acme", text)},
                {"head": _item("Bob", text), "tail": _item("Zeta", text)},
            ]
        },
    )

    rel_capped, _ = _extractor(schema, payload)
    operation, _ = _operation(text, schema, limits=ExtractionLimits(max_relations=1))
    candidates = rel_capped.propose(operation, run_id="run:rel-cap")
    assert len(candidates.relations) == 1
    assert rel_capped.report.truncated == 1

    span_starved, _ = _extractor(schema, payload)
    operation, _ = _operation(text, schema, limits=ExtractionLimits(max_evidence_spans=5))
    candidates = span_starved.propose(operation, run_id="run:span-budget")
    assert len(candidates.entities) == 4 and len(candidates.relations) == 1
    assert span_starved.report.truncated == 1  # the second relation cannot get a span


def test_zero_max_entities_abstains_without_backend_call_and_relation_keys_are_contiguous():
    schema = compile_schema(release_v1())
    text = "Ada works for Acme. Bob works for Zeta."
    payload = _payload(
        text,
        {
            "person": [_item("Ada", text), _item("Bob", text)],
            "organization": [_item("Acme", text), _item("Zeta", text)],
        },
        {
            "works_for": [
                # First relation has an ungrounded endpoint and gets dropped;
                # remaining two are reversed relative to sorted order.
                {
                    "head": {"text": "Ghost", "start": 0, "end": 5, "confidence": 0.9},
                    "tail": _item("Acme", text),
                },
                {"head": _item("Bob", text), "tail": _item("Zeta", text)},
                {"head": _item("Ada", text), "tail": _item("Acme", text)},
            ]
        },
    )
    zero_ent, zero_backend = _extractor(schema, payload)
    zero_op, _ = _operation(text, schema, limits=ExtractionLimits(max_entities=0, max_relations=5))
    empty = zero_ent.propose(zero_op, run_id="run:zero-ent")
    assert not empty.entities and not empty.relations
    assert zero_ent.report.abstained and zero_backend.calls == []

    extractor, _ = _extractor(schema, payload)
    op, _ = _operation(text, schema)
    candidates = extractor.propose(op, run_id="run:contiguous")
    assert [rel.local_key for rel in candidates.relations] == ["r0", "r1"]


def test_decoupled_relation_threshold_and_schema_sentence_gating_and_span_overlap():
    schema = compile_schema(release_v1())
    text = (
        "Ada works for the Acme lab. Later, Bob visited London. Finally, the Acme lab hired Carol."
    )
    # Backend returns:
    # - Entities: Ada (0.9), Acme (0.85), Bob (0.8), London (0.9), Carol (0.85)
    # - Relations:
    #   1) "Ada" -> "the Acme lab" (0.35, same sentence, overlap/article match to "Acme"!)
    #   2) "Ada" -> "London" (0.90, wrong schema range + distant sentence)
    #   3) "Bob" -> "Acme" (0.75, 1 sentence apart -> allowed if max_sentence_distance=1, dropped if 0)
    #   4) "Carol" -> "Acme" (0.20, below relation_threshold=0.30)
    ada_start = text.index("Ada")
    acme_start = text.index("Acme")
    the_acme_start = text.index("the Acme lab")
    bob_start = text.index("Bob")
    london_start = text.index("London")
    carol_start = text.index("Carol")
    payload = _payload(
        text,
        {
            "person": [
                {"text": "Ada", "start": ada_start, "end": ada_start + 3, "confidence": 0.9},
                {"text": "Bob", "start": bob_start, "end": bob_start + 3, "confidence": 0.8},
                {"text": "Carol", "start": carol_start, "end": carol_start + 5, "confidence": 0.85},
            ],
            "organization": [
                {"text": "Acme", "start": acme_start, "end": acme_start + 4, "confidence": 0.85},
                {
                    "text": "London",
                    "start": london_start,
                    "end": london_start + 6,
                    "confidence": 0.9,
                },
            ],
        },
        {
            "works_for": [
                {
                    "head": {
                        "text": "Ada",
                        "start": ada_start,
                        "end": ada_start + 3,
                        "confidence": 0.35,
                    },
                    "tail": {
                        "text": "the Acme lab",
                        "start": the_acme_start,
                        "end": the_acme_start + len("the Acme lab"),
                        "confidence": 0.35,
                    },
                },
                {
                    "head": {
                        "text": "Bob",
                        "start": bob_start,
                        "end": bob_start + 3,
                        "confidence": 0.75,
                    },
                    "tail": {
                        "text": "Acme",
                        "start": acme_start,
                        "end": acme_start + 4,
                        "confidence": 0.75,
                    },
                },
                {
                    "head": {
                        "text": "Carol",
                        "start": carol_start,
                        "end": carol_start + 5,
                        "confidence": 0.2,
                    },
                    "tail": {
                        "text": "Acme",
                        "start": acme_start,
                        "end": acme_start + 4,
                        "confidence": 0.2,
                    },
                },
                # Schema-invalid in same sentence: Organization -> Person for works_for
                {
                    "head": {
                        "text": "Acme",
                        "start": acme_start,
                        "end": acme_start + 4,
                        "confidence": 0.9,
                    },
                    "tail": {
                        "text": "Ada",
                        "start": ada_start,
                        "end": ada_start + 3,
                        "confidence": 0.9,
                    },
                },
            ]
        },
    )

    backend = StubBackend(payload)
    extractor = GlinerExtractor(
        schema,
        device="cpu",
        backend=backend,
        threshold=0.5,
        relation_threshold=0.3,
        max_sentence_distance=0,
        enforce_schema_endpoints=True,
    )
    op, _ = _operation(text, schema)
    candidates = extractor.propose(op, run_id="run:calibrated")
    # Backend must be invoked with min(threshold, relation_threshold) = 0.3 so low-conf relations survive!
    assert backend.calls[0][2]["threshold"] == pytest.approx(0.3)
    # Only Ada -> Acme survives:
    # - Bob -> Acme dropped by max_sentence_distance=0
    # - Carol -> Acme dropped by relation_threshold=0.3
    # - London -> Ada dropped by enforce_schema_endpoints=True (and/or sentence distance)
    assert len(candidates.relations) == 1
    ent_by_key = {e.local_key: e.name for e in candidates.entities}
    rel = candidates.relations[0]
    assert (ent_by_key[rel.subject_key], ent_by_key[rel.object_key]) == ("Ada", "Acme")
    assert extractor.report.dropped_distant_sentence >= 1
    assert extractor.report.dropped_schema_mismatch == 1

    # Fingerprint changes when new knobs are set vs default.
    default_ext = GlinerExtractor(schema, device="cpu", backend=backend, threshold=0.5)
    assert extractor.task_spec.config_fingerprint != default_ext.task_spec.config_fingerprint


@pytest.mark.model
@pytest.mark.skipif(
    os.environ.get("SYNIRMOS_MODEL_TESTS") != "1",
    reason="opt-in: SYNIRMOS_MODEL_TESTS=1 downloads the 74M small checkpoint (CPU)",
)
def test_real_small_checkpoint_on_cpu_proposes_grounded_candidates():
    schema = compile_schema(release_v1())
    extractor = GlinerExtractor(schema, model_id=CPU_TEST_MODEL_ID, device="cpu", threshold=0.3)
    operation, captured = _operation(ASCII_TEXT, schema)
    valid, gaps = propose_and_validate(
        operation, extractor, schema, captured.data, run_id="run:model"
    )
    assert extractor.report.abstained is False
    assert extractor.report.backend_calls == 1
    assert gaps == ()
    persons = [e for e in valid.entities if e.class_id == PERSON]
    assert persons, f"small checkpoint missed the person: {valid.entities}"
    for entity in valid.entities:
        evidence = entity.evidence[0]
        raw = captured.data[evidence.span.start : evidence.span.end]
        assert raw.decode() == evidence.quote
