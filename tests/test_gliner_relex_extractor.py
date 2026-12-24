"""Offline conformance tests for the GLiNER-relex (gliner v1) extractor adapter.

The real 225M checkpoint is exercised only by the opt-in, CPU-pinned model
test at the bottom (``SYNIRMOS_MODEL_TESTS=1``); everything else runs against
stub v1 models that mimic the verified ``inference()`` payload shape, so the
flat-payload translation, identity specs, lazy import and windowing are all
checked without torch.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from importlib import metadata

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
from synirmos.extraction.gliner import GlinerExtractor
from synirmos.extraction.gliner_relex import (
    DEFAULT_RELEX_MODEL_ID,
    RELEX_IMPLEMENTATION,
    GlinerRelexExtractor,
    _default_relex_loader,
    _RelexBackend,
)
from synirmos.extraction.profiles import profile_for_schema, propose_and_validate
from synirmos.extraction.subjects import subject_for_span
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.gliner import relex_for_release
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.sources.text_document import capture_text

NOW = datetime(2026, 11, 29, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
PERSON = "onto:person"
ORG = "onto:organization"
WORKS = "onto:works_for"

ASCII_TEXT = "Ada Lovelace works for Acme Analytics in London."


def release_v1():
    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=PERSON, name="Person"), at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=ORG, name="Organization"), at=NOW)
    registry, _ = registry.register_property(
        OntologyProperty(property_id=WORKS, name="worksFor", domains=(PERSON,), ranges=(ORG,)),
        at=NOW,
    )
    return registry.release("v1", at=NOW, created_by="test")


def _spec(name: str) -> ArtifactSpec:
    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )


def _operation(text: str, schema, *, limits: ExtractionLimits | None = None):
    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance="relex:test", native_key="one")),
        timing=TIMING,
        media_type="text/plain",
    )
    parsed = TextParser().parse(captured.revision, captured.data)
    vis = Visibility(
        source_instance="relex:test",
        collection_ids=("relex:test:col",),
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
        collection_ids=("relex:test:col",),
        source_instances=("relex:test",),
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


def _v1_entity(text: str, whole: str, label: str, score: float = 0.9) -> dict:
    position = whole.index(text)
    return {
        "start": position,
        "end": position + len(text),
        "text": text,
        "label": label,
        "score": score,
    }


def _v1_relation(head: dict, tail: dict, relation: str, score: float = 0.8) -> dict:
    def endpoint(item: dict) -> dict:
        return {
            "start": item["start"],
            "end": item["end"],
            "text": item["text"],
            "type": item["label"],
            "entity_idx": 0,
        }

    return {
        "head": endpoint(head),
        "tail": endpoint(tail),
        "relation": relation,
        "score": score,
    }


class FakeV1Model:
    """Mimics the verified gliner v1 relex ``inference()`` return shape."""

    def __init__(self, entities: list[dict], relations: list[dict]) -> None:
        self.entities = entities
        self.relations = relations
        self.calls: list[dict] = []

    def inference(self, texts, **kwargs):
        self.calls.append({"texts": list(texts), **kwargs})
        per_text_entities = [[dict(e) for e in self.entities] for _ in texts]
        per_text_relations = [[dict(r) for r in self.relations] for _ in texts]
        return per_text_entities, per_text_relations


class _SchemaProbe:
    def __init__(self) -> None:
        self.entities_arg = None
        self.relations_arg = None

    def entities(self, arg):
        self.entities_arg = arg
        return self

    def relations(self, arg):
        self.relations_arg = arg
        return self


class Gliner2ShapedStub:
    """A pre-wrapped backend injected directly; must bypass the v1 wrapper."""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[tuple] = []
        self.last_schema: _SchemaProbe | None = None

    def create_schema(self) -> _SchemaProbe:
        self.last_schema = _SchemaProbe()
        return self.last_schema

    def extract(self, text, schema, **kwargs):
        self.calls.append(("extract", text, kwargs))
        return self.payload


def _person_and_org() -> tuple[list[dict], list[dict]]:
    person = _v1_entity("Ada Lovelace", ASCII_TEXT, "person")
    org = _v1_entity("Acme Analytics", ASCII_TEXT, "organization")
    return [person, org], [_v1_relation(person, org, "works_for")]


def test_relex_backend_translates_flat_v1_payload():
    entities, relations = _person_and_org()
    model = FakeV1Model(entities, relations)
    backend = _RelexBackend(model, relation_threshold=0.2, adjacency_threshold=0.4)
    schema = backend.create_schema().entities({"person": "a person", "organization": "an org"})
    schema = schema.relations({"works_for": ""})
    payload = backend.extract(ASCII_TEXT, schema, threshold=0.3)

    assert sorted(payload["entities"]) == ["organization", "person"]
    assert payload["entities"]["person"][0] == {
        "start": 0,
        "end": 12,
        "text": "Ada Lovelace",
        "confidence": 0.9,
    }
    fired = payload["relation_extraction"]["works_for"][0]
    assert fired["confidence"] == 0.8
    assert fired["head"]["text"] == "Ada Lovelace" and fired["tail"]["text"] == "Acme Analytics"
    assert "entity_idx" not in fired["head"]  # v1 bookkeeping keys are dropped

    call = model.calls[0]
    assert call["labels"] == {"person": "a person", "organization": "an org"}
    assert call["relations"] == ["works_for"]
    assert call["threshold"] == 0.3
    assert call["relation_threshold"] == 0.2 and call["adjacency_threshold"] == 0.4


def test_relex_backend_dedupes_identical_v1_items():
    person = _v1_entity("Ada Lovelace", ASCII_TEXT, "person")
    org = _v1_entity("Acme Analytics", ASCII_TEXT, "organization")
    relation = _v1_relation(person, org, "works_for")
    model = FakeV1Model([person, dict(person), dict(person)], [relation, dict(relation)])
    backend = _RelexBackend(model)
    schema = (
        backend.create_schema()
        .entities({"person": "", "organization": ""})
        .relations({"works_for": ""})
    )
    payload = backend.extract(ASCII_TEXT, schema, threshold=0.3)
    assert len(payload["entities"]["person"]) == 1
    assert len(payload["relation_extraction"]["works_for"]) == 1


def test_extractor_wraps_raw_v1_model_and_validates_cleanly():
    schema = compile_schema(release_v1())
    entities, relations = _person_and_org()
    extractor = GlinerRelexExtractor(schema, device="cpu", backend=FakeV1Model(entities, relations))
    assert isinstance(extractor, Extractor)
    operation, captured = _operation(ASCII_TEXT, schema)
    candidates = extractor.propose(operation, run_id="run:1")
    assert {e.class_id for e in candidates.entities} == {PERSON, ORG}
    assert candidates.relations[0].predicate_id == WORKS
    valid, gaps = propose_and_validate(operation, extractor, schema, captured.data, run_id="run:2")
    assert gaps == ()
    assert len(valid.entities) == 2 and len(valid.relations) == 1
    for candidate in (*valid.entities, *valid.relations):
        for evidence in candidate.evidence:
            raw = captured.data[evidence.span.start : evidence.span.end]
            assert raw.decode() == evidence.quote


def test_injected_gliner2_shaped_stub_is_used_directly():
    schema = compile_schema(release_v1())
    stub = Gliner2ShapedStub(
        {
            "entities": {"person": [{"text": "Ada Lovelace", "start": 0, "end": 12}]},
            "relation_extraction": {},
        }
    )
    extractor = GlinerRelexExtractor(schema, device="cpu", backend=stub)
    operation, _ = _operation(ASCII_TEXT, schema)
    candidates = extractor.propose(operation, run_id="run:stub")
    assert [e.class_id for e in candidates.entities] == [PERSON]
    assert stub.calls and stub.calls[0][0] == "extract"
    assert stub.last_schema.relations_arg == {"works_for": ""}


def test_profile_identity_is_distinct_from_gliner2():
    schema = compile_schema(release_v1())
    relex = GlinerRelexExtractor(
        schema, model_id="x/relex", device="cpu", backend=FakeV1Model([], [])
    )
    plain = GlinerExtractor(schema, model_id="x/relex", device="cpu", backend=Gliner2ShapedStub({}))
    assert relex.name == "gliner-relex"
    assert relex.task_spec.implementation == RELEX_IMPLEMENTATION
    assert relex.model_spec.implementation == "gliner:x/relex"
    assert relex.task_spec.implementation != plain.task_spec.implementation
    assert relex.model_spec.implementation != plain.model_spec.implementation
    assert relex.task_spec.config_fingerprint != plain.task_spec.config_fingerprint

    tuned = GlinerRelexExtractor(
        schema,
        model_id="x/relex",
        device="cpu",
        backend=FakeV1Model([], []),
        relation_threshold=0.2,
        adjacency_threshold=0.4,
    )
    assert tuned.task_spec.config_fingerprint != relex.task_spec.config_fingerprint

    try:
        expected = metadata.version("gliner")
    except metadata.PackageNotFoundError:  # pragma: no cover - extra always installed here
        expected = "not-installed"
    assert relex.model_spec.implementation_version == expected


def test_relation_stage_thresholds_are_validated():
    schema = compile_schema(release_v1())
    with pytest.raises(ValueError, match="relation_threshold"):
        GlinerRelexExtractor(schema, device="cpu", relation_threshold=1.5)
    with pytest.raises(ValueError, match="adjacency_threshold"):
        GlinerRelexExtractor(schema, device="cpu", adjacency_threshold=-0.1)


def test_default_loader_requires_the_gliner_relex_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "gliner", None)
    with pytest.raises(RuntimeError, match="gliner-relex"):
        _default_relex_loader(
            DEFAULT_RELEX_MODEL_ID,
            device="cpu",
            quantize=False,
            compile_model=False,
            word_splitter="whitespace",
        )


def test_importing_the_adapter_never_imports_gliner_or_torch():
    probe = (
        "import sys\n"
        "import synirmos.extraction.gliner_relex\n"
        "blocked = [name for name in ('gliner', 'gliner2', 'torch') if name in sys.modules]\n"
        "assert not blocked, blocked\n"
    )
    subprocess.run([sys.executable, "-c", probe], check=True, capture_output=True, text=True)


class _WindowEchoModel:
    """Emits the phrase at window-relative offsets, like a real v1 call would."""

    def __init__(self, phrase: str) -> None:
        self.phrase = phrase
        self.window_texts: list[str] = []

    def inference(self, texts, **kwargs):
        self.window_texts.extend(texts)
        out = []
        for text in texts:
            index = text.find(self.phrase)
            if index >= 0:
                out.append(
                    [
                        {
                            "start": index,
                            "end": index + len(self.phrase),
                            "text": self.phrase,
                            "label": "person",
                            "score": 0.9,
                        }
                    ]
                )
            else:
                out.append([])
        return out, [[] for _ in texts]


def test_long_subject_windows_with_globally_remapped_spans():
    schema = compile_schema(release_v1())
    text = (
        "alpha beta gamma delta epsilon zeta eta theta Ada Lovelace works for "
        "Acme Analytics in London pi rho sigma tau upsilon phi chi psi omega"
    )
    model = _WindowEchoModel("Ada Lovelace")
    extractor = GlinerRelexExtractor(
        schema,
        device="cpu",
        backend=model,
        long_above_chars=100,
        long_chunk_words=5,
        long_chunk_overlap=2,
    )
    operation, captured = _operation(text, schema)
    candidates = extractor.propose(operation, run_id="run:long")
    assert extractor.report.long_document is True
    person = next(e for e in candidates.entities if e.class_id == PERSON)
    expected = text.index("Ada Lovelace")
    assert person.evidence[0].span.end - person.evidence[0].span.start == len("Ada Lovelace")
    raw = captured.data[person.evidence[0].span.start : person.evidence[0].span.end]
    assert raw.decode() == "Ada Lovelace"
    assert person.evidence[0].span.start == expected  # default ascii: byte == char offset
    assert len(model.window_texts) > 1  # windowed, not a single truncated call
    for window in model.window_texts:
        assert len(window.split()) <= 5


def test_relex_sentence_distance_and_schema_endpoint_gating():
    schema = compile_schema(release_v1())
    text = "Ada works for Acme. Later, Bob joined North."
    ada_s = text.index("Ada")
    acme_s = text.index("Acme")
    bob_s = text.index("Bob")
    north_s = text.index("North")

    entities = [
        {"start": ada_s, "end": ada_s + 3, "text": "Ada", "label": "person", "score": 0.9},
        {"start": acme_s, "end": acme_s + 4, "text": "Acme", "label": "organization", "score": 0.9},
        {"start": bob_s, "end": bob_s + 3, "text": "Bob", "label": "person", "score": 0.9},
        {
            "start": north_s,
            "end": north_s + 5,
            "text": "North",
            "label": "organization",
            "score": 0.9,
        },
    ]
    relations = [
        # Same sentence, valid domain/range
        {
            "head": {"start": ada_s, "end": ada_s + 3, "text": "Ada"},
            "tail": {"start": acme_s, "end": acme_s + 4, "text": "Acme"},
            "relation": "works_for",
            "score": 0.85,
        },
        # Cross-sentence (distance 1 > 0)
        {
            "head": {"start": ada_s, "end": ada_s + 3, "text": "Ada"},
            "tail": {"start": north_s, "end": north_s + 5, "text": "North"},
            "relation": "works_for",
            "score": 0.80,
        },
        # Reversed domain/range (organization -> person)
        {
            "head": {"start": acme_s, "end": acme_s + 4, "text": "Acme"},
            "tail": {"start": ada_s, "end": ada_s + 3, "text": "Ada"},
            "relation": "works_for",
            "score": 0.82,
        },
    ]

    class _StaticRelex:
        def inference(self, texts, **kwargs):
            return [entities], [relations]

    extractor = GlinerRelexExtractor(
        schema,
        device="cpu",
        backend=_StaticRelex(),
        threshold=0.5,
        relation_threshold=0.65,
        max_sentence_distance=0,
        enforce_schema_endpoints=True,
    )
    op, _ = _operation(text, schema)
    candidates = extractor.propose(op, run_id="run:relex-gate")
    assert len(candidates.relations) == 1
    assert extractor.report.dropped_distant_sentence == 1
    assert extractor.report.dropped_schema_mismatch == 1


@pytest.mark.model
@pytest.mark.skipif(
    os.environ.get("SYNIRMOS_MODEL_TESTS") != "1",
    reason="opt-in: SYNIRMOS_MODEL_TESTS=1 downloads the 225M relex checkpoint (CPU)",
)
def test_real_relex_checkpoint_on_cpu_proposes_grounded_candidates():
    """Live seam: projected natural-phrase labels must yield entities AND relations.

    Built through ``relex_for_release`` so the checkpoint sees the same projected
    label view the production path feeds it. Asserting ``relations_seen`` is the
    regression guard for the Drammar finding: camelCase-style labels collapse
    the relation stage to zero raw relations (#119, #149).
    """

    release = release_v1()
    schema = compile_schema(release)
    extractor = relex_for_release(
        release, model_id=DEFAULT_RELEX_MODEL_ID, device="cpu", threshold=0.3
    )
    operation, captured = _operation(ASCII_TEXT, schema)
    valid, gaps = propose_and_validate(
        operation, extractor, schema, captured.data, run_id="run:relex-model"
    )
    assert extractor.report.abstained is False
    assert extractor.report.backend_calls == 1
    assert gaps == ()
    persons = [e for e in valid.entities if e.class_id == PERSON]
    assert persons, f"relex checkpoint missed the person: {valid.entities}"
    for entity in valid.entities:
        evidence = entity.evidence[0]
        raw = captured.data[evidence.span.start : evidence.span.end]
        assert raw.decode() == evidence.quote
    assert extractor.report.relations_seen >= 1, (
        f"relation stage abstained on a natural-phrase label: {extractor.report}"
    )
    works = [r for r in valid.relations if r.predicate_id == WORKS]
    assert works, f"relex checkpoint missed the works-for edge: {extractor.report}"
    entity_keys = {e.local_key for e in valid.entities}
    for relation in works:
        assert {relation.subject_key, relation.object_key} <= entity_keys
        evidence = relation.evidence[0]
        raw = captured.data[evidence.span.start : evidence.span.end]
        assert raw.decode() == evidence.quote
