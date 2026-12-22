"""Compiled-release to proposer seam: allow-list, profile, and generic runs.

The seam is deliberately trivial: the proposer allow-list is the schema's
class/predicate lists verbatim, with domain/range alternatives staying
downstream in validation. This test pins that rule, the profile binding
(schema fingerprint plus ontology release), and a generic runner that any
``Extractor`` port implementer — deterministic fake today, JERE provider
tomorrow — flows through identically. No agents, models, storage, or network.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import (
    ClaimPolarity,
    ExtractionCandidates,
    ExtractionOperation,
)
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest, SnapshotPin, Visibility
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.profiles import (
    allowlist_for_schema,
    profile_for_schema,
    propose_and_validate,
)
from synirmos.extraction.subjects import subject_for_span
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.sources.text_document import capture_text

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


def _spec(name):
    from synirmos.core.contracts import ArtifactSpec

    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )


def operation_for(text, schema, *, source="seam:test", release="v1"):
    captured = capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance=source, native_key="one")),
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
        ontology_release=release,
    )
    scope = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=(f"{source}:col",),
        source_instances=(source,),
    ).restrict(ScopeRequest(point=point))
    from synirmos.core.context import ExposureSet

    profile = profile_for_schema(
        schema,
        ontology_release=release,
        task=_spec("task"),
        model=_spec("model"),
        prompt=_spec("prompt"),
        tools=_spec("tools"),
    )
    return (
        ExtractionOperation(
            subject=subject, profile=profile, exposure=ExposureSet(scope=scope, contexts=())
        ),
        captured,
    )


def test_allowlist_is_verbatim_with_domains_downstream():
    schema = compile_schema(release_v1())
    classes, predicates = allowlist_for_schema(schema)
    assert set(classes) == {PERSON, ORG}
    assert predicates == (WORKS,)
    # Domain/range alternatives are not part of the proposer allow-list.
    assert schema.domains.get(WORKS) == (PERSON,)
    assert schema.ranges.get(WORKS) == (ORG,)
    # The proposer treats both lists as sets: order-insensitive fingerprint.
    view = json_fingerprint(
        {"classes": sorted(set(classes)), "predicates": sorted(set(predicates))}
    )
    assert view == json_fingerprint({"classes": sorted((ORG, PERSON)), "predicates": [WORKS]})


def test_profile_binds_schema_fingerprint_and_release():
    schema = compile_schema(release_v1())
    profile = profile_for_schema(
        schema,
        ontology_release="v1",
        task=_spec("task"),
        model=_spec("model"),
        prompt=_spec("prompt"),
        tools=_spec("tools"),
    )
    assert profile.schema_fingerprint == schema.fingerprint
    assert profile.ontology_release == "v1"
    with pytest.raises(ValueError, match="nonblank ontology_release"):
        profile_for_schema(
            schema,
            ontology_release="  ",
            task=_spec("task"),
            model=_spec("model"),
            prompt=_spec("prompt"),
            tools=_spec("tools"),
        )


def test_operation_rejects_release_mismatch():
    schema = compile_schema(release_v1())
    operation, _ = operation_for("Ada works at Acme", schema, release="v1")
    bad_profile = operation.profile.model_copy(update={"ontology_release": "v2"})
    with pytest.raises(ValueError, match="must match the pinned ontology release"):
        ExtractionOperation(
            subject=operation.subject, profile=bad_profile, exposure=operation.exposure
        )


def test_generic_runner_accepts_conforming_fake():
    schema = compile_schema(release_v1())
    operation, captured = operation_for("Ada works at Acme", schema)
    valid, gaps = propose_and_validate(
        operation, CapitalizedMentionFake(schema), schema, captured.data, run_id="run:1"
    )
    assert gaps == ()
    assert [e.class_id for e in valid.entities] == [PERSON, ORG]
    assert valid.relations[0].predicate_id == WORKS
    assert valid.operation.profile.ontology_release == "v1"


def test_generic_runner_splits_unknown_class_into_gaps():
    schema = compile_schema(release_v1())
    operation, captured = operation_for("Ada works at Acme", schema)
    got = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    bad_first = got.entities[0].model_copy(update={"class_id": "onto:unknown"})
    mutated = got.model_copy(update={"entities": (bad_first, *got.entities[1:])})

    class ReplayExtractor:
        def propose(self, op, *, run_id):
            assert op.operation_id == operation.operation_id
            return mutated.model_copy(update={"run_id": run_id})

    valid, gaps = propose_and_validate(
        operation, ReplayExtractor(), schema, captured.data, run_id="run:1"
    )
    assert valid.entities == got.entities[1:]
    assert valid.relations == () and gaps
    assert all(g.code == "extraction-schema-violation" for g in gaps)


def test_generic_runner_preserves_jere_shaped_polarity():
    """A non-fake port implementer (reuse/polarity shaped like JERE) flows identically."""

    schema = compile_schema(release_v1())
    operation, captured = operation_for("Ada works at Acme", schema)
    base = CapitalizedMentionFake(schema).propose(operation, run_id="run:1")
    assert base.relations, "corpus needs two mentions for a relation"

    class PolarityStub:
        def propose(self, op, *, run_id):
            flipped = base.relations[0].model_copy(update={"polarity": ClaimPolarity.NEGATIVE})
            return ExtractionCandidates(
                operation=op, run_id=run_id, entities=base.entities, relations=(flipped,)
            )

    valid, gaps = propose_and_validate(
        operation, PolarityStub(), schema, captured.data, run_id="run:9"
    )
    assert gaps == ()
    assert valid.relations[0].polarity == ClaimPolarity.NEGATIVE
    assert valid.run_id == "run:9"


def test_generic_runner_rejects_lineage_mismatch_and_bad_port():
    schema = compile_schema(release_v1())
    operation, captured = operation_for("Ada works at Acme", schema)

    class WrongOperation:
        def propose(self, op, *, run_id):
            other, _ = operation_for("Other text here", schema, release="v1")
            return CapitalizedMentionFake(schema).propose(other, run_id=run_id)

    with pytest.raises(ValueError, match="different operation"):
        propose_and_validate(operation, WrongOperation(), schema, captured.data, run_id="run:1")

    class NotAnExtractor:
        pass

    with pytest.raises(TypeError, match="neutral Extractor port"):
        propose_and_validate(operation, NotAnExtractor(), schema, captured.data, run_id="run:1")
    with pytest.raises(ValueError, match="nonblank run_id"):
        propose_and_validate(
            operation, CapitalizedMentionFake(schema), schema, captured.data, run_id="  "
        )


def test_release_change_invalidates_allowlist_and_operations():
    v1 = compile_schema(release_v1())
    registry = OntologyRegistry(updated_at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=PERSON, name="Person"), at=NOW)
    registry, _ = registry.register_class(OntologyClass(class_id=ORG, name="Organization"), at=NOW)
    registry, _ = registry.register_class(
        OntologyClass(class_id="onto:concept", name="Concept"), at=NOW
    )
    registry, _ = registry.register_property(
        OntologyProperty(property_id=WORKS, name="worksFor", domains=(PERSON,), ranges=(ORG,)),
        at=NOW,
    )
    v2 = compile_schema(registry.release("v2", at=NOW, created_by="test"))
    assert allowlist_for_schema(v2)[0] != allowlist_for_schema(v1)[0]
    assert v2.fingerprint != v1.fingerprint
    operation_v1, captured = operation_for("Ada works at Acme", v1, release="v1")
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        propose_and_validate(
            operation_v1, CapitalizedMentionFake(v2), v2, captured.data, run_id="run:1"
        )


def test_seam_module_has_no_agent_storage_or_model_imports():
    code = (
        "import sys\n"
        "from synirmos.extraction.profiles import "
        "allowlist_for_schema, profile_for_schema, propose_and_validate\n"
        "for name in sys.modules:\n"
        "    assert not name.startswith(("
        "'synirmos.storage', 'synirmos.processing', 'synirmos.sources.git', "
        "'synirmos.sources.github', 'langchain', 'langgraph', 'langchain_openai'"
        ")), name\n"
    )
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "src")),
        check=True,
    )


@pytest.mark.parametrize(
    ("encoding", "text", "raw"),
    [
        ("latin-1", "Café Ada works at Acme", "Café Ada works at Acme".encode("latin-1")),
        ("utf-8-sig", "Ada works at Acme", b"\xef\xbb\xbfAda works at Acme"),
    ],
)
def test_capitalized_mention_fake_respects_subject_encoding(encoding, text, raw):
    from synirmos.core.documents import ContentReference, DocumentRevision, SourceSpan

    schema = compile_schema(release_v1())
    base_op, _ = operation_for("Ada works at Acme", schema, source="seam:enc")
    revision = DocumentRevision(
        document=TextDocument(key=SourceKey(source_instance="seam:enc", native_key=encoding)),
        content=ContentReference.from_bytes(raw),
        timing=TIMING,
        media_type="text/plain",
        encoding=encoding,
    )
    span = SourceSpan(
        revision_id=revision.revision_id, content=revision.content, start=0, end=len(raw)
    )
    vis = Visibility(
        source_instance="seam:enc",
        collection_ids=("seam:enc:col",),
        approval=ApprovalStatus.APPROVED,
        timing=TIMING,
    )
    subject = subject_for_span(revision, span, text, vis)
    subject.verify(raw)
    operation = ExtractionOperation(
        subject=subject, profile=base_op.profile, exposure=base_op.exposure
    )
    valid, gaps = propose_and_validate(
        operation, CapitalizedMentionFake(schema), schema, raw, run_id="run:enc"
    )
    assert gaps == ()
    assert valid.entities and valid.relations
    for candidate in (*valid.entities, *valid.relations):
        for evidence in candidate.evidence:
            assert evidence.encoding == encoding
            evidence.verify(raw)


def test_attribute_rule_requires_onto_prefix():
    from synirmos.core.attributes import DatatypeProperty
    from synirmos.extraction.schema import AttributeRule

    dtype = DatatypeProperty(kind="string")
    valid = AttributeRule(property_id="onto:role", datatype=dtype, entity_classes=(PERSON,))
    assert valid.property_id == "onto:role"
    with pytest.raises(ValueError, match="must start with 'onto:'"):
        AttributeRule(property_id="role", datatype=dtype, entity_classes=(PERSON,))
