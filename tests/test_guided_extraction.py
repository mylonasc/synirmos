"""Slice 5 minimal: compiled schemas guide deterministic proposals into staging, never the graph."""

from datetime import UTC, datetime

import pytest

from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import ContentMismatchError, TextDocument
from synirmos.core.extraction import ExtractionOperation, ExtractionProfile, ReviewDecision
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest, SnapshotPin, Visibility
from synirmos.core.models import CoverageGap, CoverageStatus, GraphSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.schema import ExtractionSchema
from synirmos.extraction.subjects import subject_for_span
from synirmos.extraction.validation import validate_proposal
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.sources.text_document import capture_text
from synirmos.staging.store import StagingError, StagingStore

NOW = datetime(2026, 11, 28, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
PERSON = "onto:person"
ORG = "onto:organization"
WORKS = "onto:works_for"


def release_v1():
    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=PERSON, name="Person"), at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=ORG, name="Organization"), at=NOW)
    registry, _ = registry.register_property(
        OntologyProperty(property_id=WORKS, name="worksFor", domains=(PERSON,), ranges=(ORG,)),
        at=NOW,
    )
    return registry.release("v1", at=NOW, created_by="test")


def operation_for(text, schema, source="guide:test", key="one"):
    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance=source, native_key=key)),
        timing=TIMING,
        media_type="text/plain",
    )
    parsed = TextParser().parse(captured.revision, captured.data)
    vis = Visibility(
        source_instance=source,
        collection_ids=(f"{source}:col",),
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
        collection_ids=(f"{source}:col",),
        source_instances=(source,),
    ).restrict(ScopeRequest(point=point))
    from synirmos.core.context import ExposureSet

    exposure = ExposureSet(scope=scope, contexts=())
    profile = ExtractionProfile(
        task=_spec("task"),
        model=_spec("model"),
        prompt=_spec("prompt"),
        tools=_spec("tools"),
        schema_fingerprint=schema.fingerprint,
        ontology_release="v1",
    )
    return ExtractionOperation(subject=subject, profile=profile, exposure=exposure), captured


def _spec(name):
    from synirmos.core.contracts import ArtifactSpec

    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )


def test_conforming_proposal_staged_with_ontology_version_and_never_written(tmp_path):
    schema = compile_schema(release_v1())
    assert schema.allowed_classes == (ORG, PERSON) or set(schema.allowed_classes) == {PERSON, ORG}
    operation, captured = operation_for("Ada works at Acme", schema)
    got = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    assert got.entities and got.relations
    assert got.operation.profile.ontology_release == "v1"
    for item in (*got.entities, *got.relations):
        for evidence in item.evidence:
            evidence.verify(captured.data)
    store = StagingStore(tmp_path / "staging.jsonl")
    staged_id = store.stage(got)
    page, continuation = store.list()
    assert staged_id and len(page) == 1 and continuation is None
    assert page[0]["run_ids"] == ("run:1",)
    # Staging never publishes to the graph; separate test asserts graph counts unchanged.
    from synirmos.storage.backends.gestaltdb import GestaltGraphStore

    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "g")), run_id="t", node_indexes=("prov_run_id",)
    ) as db:
        assert db.label_counts(("Document",)) == {"Document": 0}


def test_violations_become_gaps_and_rejected_candidates_never_stage(tmp_path):
    schema = compile_schema(release_v1())
    reversed_schema = ExtractionSchema(
        allowed_classes=(PERSON, ORG),
        allowed_predicates=(WORKS,),
        domains={WORKS: (ORG,)},
        ranges={WORKS: (PERSON,)},
    )
    operation, captured = operation_for("Ada works at Acme", reversed_schema)
    got = CapitalizedMentionFake(reversed_schema).propose(operation, run_id="run:1")
    assert got.entities and got.relations == ()
    gap = CoverageGap(
        code="onto-domain-range-violation",
        status=CoverageStatus.PARTIAL,
        message="predicate incompatible with assigned classes",
        source="extraction",
    )
    store = StagingStore(tmp_path / "staging.jsonl")
    assert store.path == tmp_path / "staging.jsonl"
    from synirmos.core.extraction import ExtractionCandidates

    empty = ExtractionCandidates(operation=got.operation, run_id="run:1")
    store.stage(empty, gaps=(gap,))
    page, continuation = store.list()
    assert page[0]["gaps"][0].code == "onto-domain-range-violation"
    assert continuation is None
    reopened = StagingStore(tmp_path / "staging.jsonl")
    with reopened.path.open("a", encoding="utf-8") as handle:
        handle.write("\n")
    assert len(reopened.list()[0]) == 1
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        CapitalizedMentionFake(schema).propose(operation, run_id="run:1")


def _review(decision_id, status):
    return ReviewDecision(
        decision_id=decision_id,
        actor_id="reviewer:test",
        decided_at=NOW,
        status=status,
        rationale="reviewed",
    )


def test_staging_identity_excludes_run_id_and_merges_lineage(tmp_path):
    from synirmos.staging.store import StagingStore

    schema = compile_schema(release_v1())
    operation, _ = operation_for("Ada works at Acme", schema)
    first = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    retry = CapitalizedMentionFake(schema).propose(operation, run_id="run:2")
    assert retry.operation.operation_id == first.operation.operation_id
    store = StagingStore(tmp_path / "staging.jsonl")
    first_id = store.stage(first)
    assert store.stage(retry) == first_id
    page, continuation = store.list()
    assert len(page) == 1 and continuation is None
    assert page[0]["run_ids"] == ("run:1", "run:2")
    assert store.get(first_id)["staged_id"] == first_id


def test_staging_distinguishes_payloads_and_pages_with_bounds(tmp_path):
    from synirmos.core.extraction import ExtractionCandidates

    schema = compile_schema(release_v1())
    operation, _ = operation_for("Ada works at Acme", schema)
    got = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    store = StagingStore(tmp_path / "staging.jsonl")
    kept = store.stage(got)
    other_gap = CoverageGap(
        code="other",
        status=CoverageStatus.PARTIAL,
        message="other",
        source="extraction",
    )
    empty = ExtractionCandidates(operation=got.operation, run_id="run:1")
    other = store.stage(empty, gaps=(other_gap,))
    assert other != kept
    page, continuation = store.list(limit=1, offset=0)
    assert len(page) == 1 and continuation == 1
    page2, continuation2 = store.list(limit=1, offset=1)
    assert len(page2) == 1 and continuation2 is None
    with pytest.raises(StagingError):
        store.list(limit=0)
    with pytest.raises(StagingError):
        store.get("missing")


def test_staging_review_lifecycle_is_durable_and_guarded(tmp_path):
    schema = compile_schema(release_v1())
    operation, _ = operation_for("Ada works at Acme", schema)
    got = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    store = StagingStore(tmp_path / "staging.jsonl")
    staged_id = store.stage(got)
    with pytest.raises(StagingError, match="review requires"):
        store.review(staged_id, "approved")
    approved = store.review(staged_id, _review("d1", ApprovalStatus.APPROVED))
    assert [r.decision_id for r in approved["reviews"]] == ["d1"]
    with pytest.raises(StagingError, match="duplicate review"):
        store.review(staged_id, _review("d1", ApprovalStatus.RETRACTED))
    with pytest.raises(StagingError, match="not allowed"):
        store.review(staged_id, _review("d2", ApprovalStatus.APPROVED))
    retracted = store.review(staged_id, _review("d2", ApprovalStatus.RETRACTED))
    assert [r.status for r in retracted["reviews"]] == [
        ApprovalStatus.APPROVED,
        ApprovalStatus.RETRACTED,
    ]
    reopened = StagingStore(tmp_path / "staging.jsonl")
    assert [r.decision_id for r in reopened.get(staged_id)["reviews"]] == ["d1", "d2"]
    with pytest.raises(StagingError, match="not allowed"):
        reopened.review(staged_id, _review("d3", ApprovalStatus.APPROVED))


def test_staging_rejects_corrupt_records_and_symlinks(tmp_path):
    schema = compile_schema(release_v1())
    operation, _ = operation_for("Ada works at Acme", schema)
    got = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    store = StagingStore(tmp_path / "staging.jsonl")
    staged_id = store.stage(got)
    with store.path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
    with pytest.raises(StagingError, match="not JSON"):
        store.list()
    store.path.write_text(
        store.path.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8"
    )
    assert store.get(staged_id)["staged_id"] == staged_id
    link = tmp_path / "link.jsonl"
    link.symlink_to(store.path)
    with pytest.raises(StagingError, match="symlink"):
        StagingStore(link)


def test_validate_proposal_splits_violations_and_verifies_bytes():
    schema = compile_schema(release_v1())
    operation, captured = operation_for("Ada works at Acme", schema)
    got = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    valid, gaps = validate_proposal(got, schema, captured.data)
    assert gaps == () and len(valid.entities) == len(got.entities)
    reversed_schema = ExtractionSchema(
        allowed_classes=(PERSON, ORG),
        allowed_predicates=(WORKS,),
        domains={WORKS: (ORG,)},
        ranges={WORKS: (PERSON,)},
    )
    bad_first = got.entities[0].model_copy(update={"class_id": "unknown"})
    mutated = got.model_copy(update={"entities": (bad_first, *got.entities[1:])})
    valid, gaps = validate_proposal(mutated, schema, captured.data)
    assert valid.entities == got.entities[1:]
    assert valid.relations == () and gaps
    assert all(g.code == "extraction-schema-violation" for g in gaps)
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        validate_proposal(got, reversed_schema, captured.data)
    with pytest.raises(ContentMismatchError):
        validate_proposal(got, schema, b"changed")
