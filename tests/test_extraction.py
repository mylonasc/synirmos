"""D4 extraction boundary: identical API for standalone/repository text, grounded and bounded."""

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from synirmos.core.context import ContextRequest, ExposureSet
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import ExtractionOperation, ExtractionProfile
from synirmos.core.graph import (
    ApprovalStatus,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    Visibility,
)
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.schema import ExtractionSchema
from synirmos.extraction.subjects import subject_for_span
from synirmos.parsing.text import TextParser
from synirmos.sources.text_document import capture_text

NOW = datetime(2026, 11, 28, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
PERSON = "https://example.test/Person"
ORG = "https://example.test/Organization"
WORKS = "https://example.test/worksFor"


def schema(**updates):
    base = dict(
        allowed_classes=(PERSON, ORG),
        allowed_predicates=(WORKS,),
        domains={WORKS: (PERSON,)},
        ranges={WORKS: (ORG,)},
    )
    return ExtractionSchema(**(base | updates))


def profile_for(schema_value, point=None):
    point = point or ReadPoint(valid_time=NOW, info_horizon=NOW)
    task = _spec("task")
    return ExtractionProfile(
        task=task,
        model=_spec("model"),
        prompt=_spec("prompt"),
        tools=_spec("tools"),
        schema_fingerprint=schema_value.fingerprint,
        ontology_release="release:one",
        limits=_limits(),
    )


def _spec(name):
    from synirmos.core.contracts import ArtifactSpec

    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )


def _limits():
    from synirmos.core.extraction import ExtractionLimits

    return ExtractionLimits()


def operation_for(text="Ada works at Acme", schema_value=None, source="extract:test", key="one"):
    schema_value = schema_value or schema()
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
    subject.verify(captured.data)
    point = ReadPoint(valid_time=NOW, info_horizon=NOW)
    pin = SnapshotPin(
        database_id="test:db",
        snapshot_id="s:1",
        provenance_fingerprint=json_fingerprint("p"),
        graph_profile_fingerprint=json_fingerprint("g"),
        point=point,
        ontology_release="release:one",
    )
    scope = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=(f"{source}:col",),
        source_instances=(source,),
    ).restrict(ScopeRequest(point=point))
    exposure = ExposureSet(scope=scope, contexts=())
    profile = profile_for(schema_value, point)
    # Bind the operation scope release to the profile release for the PoC corpus.
    profile = profile.model_copy(update={"ontology_release": "release:one"})
    return ExtractionOperation(subject=subject, profile=profile, exposure=exposure), captured


def test_person_organization_and_custom_predicate_under_supplied_schema():
    operation, captured = operation_for()
    got = CapitalizedMentionFake(schema()).propose(operation, run_id="run:1")
    assert [e.class_id for e in got.entities] == [PERSON, ORG]
    assert got.relations[0].predicate_id == WORKS
    for item in (*got.entities, *got.relations):
        for evidence in item.evidence:
            evidence.verify(captured.data)
    assert got.status == ApprovalStatus.PROPOSED
    retry = CapitalizedMentionFake(schema()).propose(operation, run_id="run:retry")
    assert retry.operation.operation_id == got.operation.operation_id
    assert [e.candidate_id for e in retry.entities] == [e.candidate_id for e in got.entities]
    custom = schema(
        allowed_classes=("https://example.test/Concept",),
        allowed_predicates=("https://example.test/relatedTo",),
    )
    custom_op, custom_captured = operation_for(text="Alpha meets Beta", schema_value=custom)
    custom_got = CapitalizedMentionFake(custom).propose(custom_op, run_id="run:1")
    assert custom_got.relations[0].predicate_id == "https://example.test/relatedTo"
    for item in (*custom_got.entities, *custom_got.relations):
        for evidence in item.evidence:
            evidence.verify(custom_captured.data)


def test_repository_origin_text_uses_identical_api():
    operation, captured = operation_for(
        text="Ada reviews Acme docs", source="repo:docs", key="commit:1"
    )
    got = CapitalizedMentionFake(schema()).propose(operation, run_id="run:1")
    assert got.entities and got.relations
    for item in (*got.entities, *got.relations):
        for evidence in item.evidence:
            assert evidence.span.revision_id == captured.revision.revision_id
            evidence.verify(captured.data)


def test_invented_ids_unsupported_claims_and_cache_invalidation_fail_closed():
    def changed(value, **updates):
        return type(value).model_validate(value.model_dump() | updates)

    operation, captured = operation_for()
    extractor = CapitalizedMentionFake(schema())
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        CapitalizedMentionFake(schema(allowed_classes=(PERSON,))).propose(operation, run_id="run:1")
    bad = extractor.propose(operation, run_id="run:1")
    hidden = changed(bad.entities[0], reuse_entity_id="entity:hidden")
    with pytest.raises(Exception, match="actually have been exposed"):
        changed(bad, entities=(hidden, *bad.entities[1:]))
    with pytest.raises(Exception, match="match the captured|differ"):
        bad.entities[0].evidence[0].verify(b"changed")
    limited_schema = schema()
    limited_operation, _ = operation_for()
    limited_profile = limited_operation.profile.model_copy(
        update={"limits": limited_operation.profile.limits.model_copy(update={"max_entities": 1})}
    )
    limited = ExtractionOperation(
        subject=limited_operation.subject,
        profile=limited_profile,
        exposure=limited_operation.exposure,
    )
    assert (
        len(CapitalizedMentionFake(limited_schema).propose(limited, run_id="run:1").entities) == 1
    )


def test_schema_rejects_unknown_classes_predicates_and_domain_range():
    good = schema()
    good.check_class(PERSON)
    good.check_predicate(WORKS, PERSON, ORG)
    with pytest.raises(ValueError, match="not in extraction schema"):
        schema().check_class("https://example.test/Unknown")
    with pytest.raises(ValueError, match="not in extraction schema"):
        schema(allowed_predicates=()).check_predicate("https://example.test/other", PERSON, ORG)
    with pytest.raises(ValueError, match="domain excludes"):
        schema().check_predicate(WORKS, ORG, ORG)
    with pytest.raises(ValueError, match="range excludes"):
        schema().check_predicate(WORKS, PERSON, PERSON)
    assert CapitalizedMentionFake(schema()).schema.fingerprint == schema().fingerprint
    empty = schema(allowed_classes=(), allowed_predicates=())
    operation, _ = operation_for()
    profile = operation.profile.model_copy(update={"schema_fingerprint": empty.fingerprint})
    empty_op = ExtractionOperation(
        subject=operation.subject, profile=profile, exposure=operation.exposure
    )
    assert CapitalizedMentionFake(empty).propose(empty_op, run_id="run:1").entities == ()
    dup_op, dup_captured = operation_for(text="Ada meets Ada and Acme")
    dup_got = CapitalizedMentionFake(schema()).propose(dup_op, run_id="run:1")
    assert [e.name for e in dup_got.entities] == ["Ada", "Acme"]
    for item in (*dup_got.entities, *dup_got.relations):
        for evidence in item.evidence:
            evidence.verify(dup_captured.data)
    incompatible = schema(domains={WORKS: (ORG,)})
    incompatible_op, _ = operation_for(schema_value=incompatible)
    assert (
        CapitalizedMentionFake(incompatible).propose(incompatible_op, run_id="run:1").relations
        == ()
    )
    tiny_limits_op, _ = operation_for()
    tiny_profile = tiny_limits_op.profile.model_copy(
        update={
            "limits": tiny_limits_op.profile.limits.model_copy(update={"max_evidence_spans": 0})
        }
    )
    tiny = ExtractionOperation(
        subject=tiny_limits_op.subject, profile=tiny_profile, exposure=tiny_limits_op.exposure
    )
    with pytest.raises(ValueError, match="evidence exceeds"):
        CapitalizedMentionFake(schema()).propose(tiny, run_id="run:1")


def test_empty_context_and_graph_context_are_interchangeable_for_grounding():
    from synirmos.context.providers import EmptyContextProvider, InMemoryContextProvider

    operation, _ = operation_for()
    assert (
        EmptyContextProvider()
        .select(ContextRequest(subject_id="x", scope=operation.exposure.scope))
        .entities
        == ()
    )
    memory = InMemoryContextProvider().select(
        ContextRequest(subject_id="x", scope=operation.exposure.scope)
    )
    assert memory.entities == ()


def test_legacy_schema_versions_fail_closed_not_reinterpreted():
    import pytest

    from synirmos.extraction.schema import ExtractionSchema

    with pytest.raises(ValueError, match="schema_version"):
        ExtractionSchema.model_validate(
            {
                "schema_version": 1,
                "allowed_classes": [PERSON],
                "allowed_predicates": [WORKS],
                "domains": {WORKS: [PERSON]},
                "ranges": {WORKS: [ORG]},
            }
        )
    with pytest.raises(ValueError, match="class alternatives must be a mapping"):
        ExtractionSchema(domains=[(WORKS, (PERSON,))])
    current = schema()
    assert current.schema_version == 2
    assert current.fingerprint == schema().fingerprint


def test_extraction_has_no_agent_storage_or_model_imports():
    code = "import sys\nfrom synirmos.extraction.fakes import CapitalizedMentionFake\nfrom synirmos.extraction.schema import ExtractionSchema\nfor name in sys.modules:\n    assert not name.startswith(('synirmos.storage', 'synirmos.processing', 'synirmos.sources.git', 'synirmos.sources.github', 'langchain_openai')), name\n"
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "src")),
        check=True,
    )
