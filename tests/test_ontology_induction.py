"""Scripted corpus induction through the admission and grounding boundary."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from synirmos.core.context import ContextResult, KnowledgeQuery, ResultStatus
from synirmos.core.contracts import ArtifactSpec, SourceKey, json_fingerprint
from synirmos.core.documents import ContentMismatchError, TextDocument
from synirmos.core.extraction import ExtractionSubject
from synirmos.core.graph import (
    ApprovalStatus,
    EntityRecord,
    ReadView,
    RelationshipRecord,
    SnapshotPin,
    Visibility,
)
from synirmos.core.limits import ReadCapabilities, ReadLimits
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.gliner import gliner_for_release
from synirmos.processing.ontology.induction import CorpusPassage, InductionLimits, run_induction
from synirmos.processing.ontology.induction_review import (
    InductionReview,
    StagedInduction,
    TermDecision,
    prepare_induced_release,
    stage_induction,
    write_induction_artifact,
)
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
    scope = ReadView(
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
    earlier = ReadPoint(valid_time=NOW - timedelta(days=1), info_horizon=NOW - timedelta(days=1))
    scope = inputs["scope"].model_copy(
        update={"snapshot": inputs["scope"].snapshot.model_copy(update={"point": earlier})}
    )
    with pytest.raises(ValueError, match="scope horizon"):
        run_induction(**(inputs | {"scope": scope}), propose=_unexpected_call)
    later = RevisionTiming(
        valid=ValidInterval(start=NOW),
        observed_at=NOW + timedelta(days=1),
        info_horizon=NOW + timedelta(days=1),
    )
    future_passage = replace(
        inputs["sample"][0],
        subject=inputs["sample"][0].subject.model_copy(
            update={
                "visibility": inputs["sample"][0].subject.visibility.model_copy(
                    update={"timing": later}
                )
            }
        ),
    )
    with pytest.raises(ValueError, match="effective scope"):
        run_induction(**(inputs | {"sample": (future_passage,)}), propose=_unexpected_call)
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


def test_chat_adapter_dispatches_one_request_without_tools(inputs):
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from synirmos.integrations.llm_providers.ontology_induction import induction_chat_backend

    model = FakeListChatModel(responses=[_drafts().decode(), "unexpected second call"])
    run = run_induction(**inputs, propose=induction_chat_backend(model))
    assert model.i == run.model_calls == 1
    assert len(run.proposals) == 2


def test_scoped_modeling_pattern_context(inputs):
    vis = inputs["sample"][0].subject.visibility
    endpoints = tuple(
        EntityRecord(entity_id=key, version_id="one", visibility=vis) for key in ("method", "event")
    )
    edge = RelationshipRecord(
        relationship_id="example",
        version_id="one",
        predicate_id="introduced_at",
        source_id="method",
        target_id="event",
        visibility=vis,
    )

    def selection(request):
        return ContextResult.from_records(
            request=request, provider=inputs["model"], entities=endpoints, relationships=(edge,)
        )

    reader = SimpleNamespace(scope=inputs["scope"], capabilities=ReadCapabilities(), read=selection)
    query = KnowledgeQuery(entity_ids=("method",))

    def backend(request, _budget):
        assert (
            json.loads(request)["kg_context"]["relationships"][0]["predicate_id"] == "introduced_at"
        )
        return b'{"proposals":[]}'

    run = run_induction(**inputs, reader=reader, query=query, propose=backend)
    assert run.abstention is None and not run.proposals
    assert run.exposure.relationship_versions[0].record_id == "example"
    assert run.context_fingerprint == run.exposure.context_fingerprint
    capped = run_induction(
        **inputs,
        reader=reader,
        query=query,
        propose=_unexpected_call,
        limits=InductionLimits(max_context_bytes=0),
    )
    assert capped.abstention == "context_budget" and capped.exposure is None
    reader.read = lambda request: ContextResult.from_records(
        request=request,
        provider=inputs["model"],
        status=ResultStatus.TRUNCATED,
        continuation="next",
    )
    truncated = run_induction(**inputs, reader=reader, query=query, propose=_unexpected_call)
    assert (
        truncated.abstention == "incomplete_context"
        and truncated.context_status == ResultStatus.TRUNCATED
    )
    reader.scope = inputs["scope"].model_copy(update={"limits": ReadLimits(max_results=1)})
    with pytest.raises(ValueError, match="scope and pin"):
        run_induction(**inputs, reader=reader, query=query, propose=_unexpected_call)


def _drafts(name="Date", endpoint="Date"):
    return json.dumps(
        {
            "proposals": [
                {
                    "kind": "class",
                    "name": name,
                    "definition": "Calendar year or date",
                    "citations": [{"passage": 0, "quote": "2020"}],
                },
                {
                    "kind": "property",
                    "name": "proposed in",
                    "definition": "When proposed",
                    "domains": ["onto:method"],
                    "ranges": [endpoint],
                    "citations": [{"passage": 0, "quote": "Method X was proposed in 2020"}],
                },
            ]
        }
    ).encode()


def _stage(inputs):
    run = run_induction(**inputs, propose=lambda *_: _drafts())
    return stage_induction(run, base=inputs["release"], activation_id=inputs["release_id"])


def _review(stage, *, approve_class=True):
    return InductionReview(
        stage_fingerprint=stage.fingerprint,
        reviewer="human",
        reviewed_at=NOW,
        decisions=(
            TermDecision(
                proposal=0,
                outcome="approve" if approve_class else "reject",
                rationale="Checked quote",
            ),
            TermDecision(proposal=1, outcome="approve", rationale="Checked relation"),
        ),
    )


@pytest.mark.parametrize(
    ("name", "endpoint", "message"),
    [
        ("Method", "Method", "already exists"),
        ("Date", "Missing", "Unknown domain/range"),
    ],
)
def test_stage_rejects_collisions_and_invalid_refs(inputs, name, endpoint, message):
    run = run_induction(**inputs, propose=lambda *_: _drafts(name, endpoint))
    with pytest.raises(ValueError, match=message):
        stage_induction(run, base=inputs["release"], activation_id=inputs["release_id"])


def test_stage_review_and_gliner_release_binding(inputs, tmp_path):
    from synirmos.extraction.profiles import propose_and_validate
    from tests.test_extraction_seam import operation_for
    from tests.test_gliner_extractor import StubBackend, _item, _payload

    stage = _stage(inputs)
    path = write_induction_artifact(stage, tmp_path / "stage.json")
    assert write_induction_artifact(stage, path) == path
    stage = StagedInduction.model_validate_json(path.read_bytes())
    review = _review(stage)
    base = inputs["release"]
    settings = dict(
        current=base, activation_id=inputs["release_id"], version="v2", at=NOW + timedelta(days=1)
    )
    with pytest.raises(ValueError, match="stale"):
        prepare_induced_release(stage, review, **(settings | {"activation_id": "wrong"}))
    with pytest.raises(ValueError, match="Unknown domain/range"):
        prepare_induced_release(stage, _review(stage, approve_class=False), **settings)
    with pytest.raises(ValueError, match="exactly once"):
        prepare_induced_release(stage, review.model_copy(update={"decisions": ()}), **settings)
    reviewed = prepare_induced_release(stage, review, **settings)
    assert write_induction_artifact(review, tmp_path / "decisions.json").is_file()
    with pytest.raises(ValueError, match="different content"):
        write_induction_artifact(reviewed, path)
    assert reviewed.release.supersedes == base.version
    assert reviewed.schema_fingerprint != compile_schema(base).fingerprint
    assert reviewed.lineage == prepare_induced_release(stage, review, **settings).lineage
    bound = reviewed.bind_task(inputs["model"])
    assert bound.implementation == inputs["model"].implementation
    assert bound.fingerprint != inputs["model"].fingerprint

    for release, expected in ((base, []), (reviewed.release, ["onto:date"])):
        schema = compile_schema(release)
        method = _item("Method X", TEXT)
        date = _item("2020", TEXT)
        backend = StubBackend(
            _payload(
                TEXT,
                {"Method": [method], "Date": [date]},
                {"proposed in": [{"head": method, "tail": date}]},
            )
        )
        extractor = gliner_for_release(release, device="cpu", backend=backend)
        operation, captured = operation_for(TEXT, schema, release=release.version)
        valid, gaps = propose_and_validate(
            operation, extractor, schema, captured.data, run_id="run:date"
        )
        assert not gaps
        assert [
            item.class_id for item in valid.entities if item.class_id != "onto:method"
        ] == expected
        if expected:
            # Labels are the projected natural phrases (Refs #149); the backend
            # payload's capitalized label still round-trips through the casefolded map.
            assert backend.last_schema.entities_arg["date"] == "Calendar year or date"
            assert backend.last_schema.relations_arg["proposed in"] == "When proposed"
            assert [relation.predicate_id for relation in valid.relations] == ["onto:proposed_in"]
        else:
            assert not valid.relations and extractor.report.dropped_off_schema == 2


def test_native_publication_preserves_old_pin(inputs, tmp_path):
    from synirmos.core.models import GraphSettings
    from synirmos.storage.backends.gestaltdb import GestaltGraphStore
    from synirmos.storage.mappings.induced_release import publish_induced_release
    from synirmos.storage.mappings.ontology import load_active_release
    from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
    from synirmos.storage.readers import GestaltReadSessionFactory
    from tests.test_ontology_bundle import bundle_scope_at, publish

    mapper = OntologyBundleMapper()
    at = NOW + timedelta(days=1)
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "graph")), run_id="t", node_indexes=("prov_run_id",)
    ) as store:
        publish(store, inputs["release"], mapper)
        old = bundle_scope_at(store, mapper, NOW, NOW)
        activation = mapper.release_id("v1")
        pin = GestaltReadSessionFactory(store).pin(
            point=old.snapshot.point,
            graph_profile_fingerprint=mapper.profile.fingerprint,
            ontology_release=activation,
        )
        old = old.model_copy(update={"snapshot": pin})
        sample_scope = inputs["scope"].model_copy(update={"snapshot": pin})
        stage = _stage(inputs | {"scope": sample_scope, "release_id": activation})
        path = tmp_path / "review.json"
        head = bundle_scope_at(store, mapper, at, at)
        options = dict(
            mapper=mapper,
            version="v2",
            at=at,
            audit_path=path,
            run_id="t",
        )
        # base_iri is validated before the audit artifact is written (Refs #119).
        # An invalid IRI currently surfaces from rdflib serialization as a plain
        # Exception; the assertion that matters is the absent audit artifact.
        with pytest.raises(Exception, match="does not look like a valid URI"):
            publish_induced_release(
                store,
                stage,
                _review(stage),
                current_scope=head,
                **{**options, "audit_path": tmp_path / "never-written.json"},
                base_iri="not an iri",
            )
        assert not (tmp_path / "never-written.json").exists()
        reviewed = publish_induced_release(
            store, stage, _review(stage), current_scope=head, **options
        )
        assert path.is_file()
        assert load_active_release(store, old) == inputs["release"]
        assert (
            load_active_release(store, bundle_scope_at(store, mapper, at, at)) == reviewed.release
        )
        with pytest.raises(ValueError, match="current graph pin"):
            publish_induced_release(store, stage, _review(stage), current_scope=head, **options)
        with pytest.raises(ValueError, match="stale"):
            publish_induced_release(
                store,
                stage,
                _review(stage),
                current_scope=bundle_scope_at(store, mapper, at, at),
                **options,
            )


def test_induction_chat_backend_extracts_multimodal_content_blocks():
    from langchain_core.messages import AIMessage

    from synirmos.integrations.llm_providers.ontology_induction import induction_chat_backend

    class BlockModel:
        def invoke(self, _messages):
            return AIMessage(
                content=[
                    {"type": "thinking", "thinking": "ignored reasoning"},
                    {"type": "text", "text": '{"classes": ['},
                    '{"name": "Date"}]}',
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
                ]
            )

    backend = induction_chat_backend(BlockModel())  # type: ignore[arg-type]
    assert backend("{}", 4096) == b'{"classes": [{"name": "Date"}]}'
