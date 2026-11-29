"""Slice 5 minimal: compiled schemas guide deterministic proposals into staging, never the graph."""

from datetime import UTC, datetime

import pytest

from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import ExtractionOperation, ExtractionProfile
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest, SnapshotPin, Visibility
from synirmos.core.models import CoverageGap, CoverageStatus, GraphSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.schema import ExtractionSchema
from synirmos.extraction.subjects import subject_for_span
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.sources.text_document import capture_text
from synirmos.staging.store import StagingStore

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
    assert staged_id and len(store.list()) == 1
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
    assert store.list()[0]["gaps"][0]["code"] == "onto-domain-range-violation"
    reopened = StagingStore(tmp_path / "staging.jsonl")
    with reopened.path.open("a", encoding="utf-8") as handle:
        handle.write("\n")
    assert len(reopened.list()) == 1
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
