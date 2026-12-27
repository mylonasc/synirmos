"""A structural observation reopens with the parser and vocabulary it used."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from synirmos import KnowledgeBase, Ontology
from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.enrichment import parse_enriched
from synirmos.parsing.structural import enrich_paths
from synirmos.storage.backends.gestaltdb_writes import WriteConflictError
from synirmos.storage.local_supports import SupportStats

AT = datetime(2026, 1, 1, tzinfo=UTC)


def _ingest(kb, revision_id, *, at=AT, **options):
    return kb.ingest(
        ["src/main.py"],
        parser=enrich_paths,
        source_instance="repo",
        revision_id=revision_id,
        observed_at=at,
        **options,
    )


def _replayed(kb, first, revision_id, *, at=AT, **options):
    """An exact replay is identical except that its supports are already recorded."""
    replay = _ingest(kb, revision_id, at=at, **options)
    already = first.supports.new + first.supports.supported
    assert replay.supports == SupportStats(new=0, supported=0, recorded=already)
    assert replace(replay, supports=first.supports) == first


def test_definition_reused_and_old_observations_keep_their_ontology(tmp_path):
    old = Ontology.from_dict({"entities": ["Service"]})
    new = Ontology.from_dict({"entities": ["Service", "Module"]})
    future = AT + timedelta(days=1)
    with KnowledgeBase.open(tmp_path, ontology=old) as kb:
        assert not kb.cypher("MATCH (n:LocalOntologyDefinition) RETURN n.id").records
        first = _ingest(kb, "v1")
        _replayed(kb, first, "v1")
        _ingest(kb, "v2", at=future)
        assert kb.cypher("MATCH (n:LocalOntologyDefinition) RETURN count(n) AS n").records == [
            {"n": 1}
        ]
    with KnowledgeBase.open(tmp_path, ontology=new) as kb:
        with pytest.raises(WriteConflictError):
            _ingest(kb, "v1")
        assert kb.cypher("MATCH (n:LocalOntologyDefinition) RETURN count(n) AS n").records == [
            {"n": 1}
        ]
        _ingest(kb, "v3", at=future)
        assert kb.observation("repo", "v2", at=AT) is None
        assert kb.observation("repo", "v1", at=AT - timedelta(microseconds=1)) is None
    with KnowledgeBase.open(tmp_path) as kb:
        observation = kb.observation("repo", "v1", at=AT)
        assert observation.ontology.fingerprint == old.fingerprint
        assert observation.ontology.schema.allowed_classes == ("onto:service",)
        assert (
            observation.parser_artifact.implementation == "synirmos.parsing.structural.enrich_paths"
        )
        assert kb.observation("repo", "v3").ontology.fingerprint == new.fingerprint
    with KnowledgeBase.open(tmp_path, ontology=observation.ontology) as kb:
        _replayed(kb, first, "v1")


def test_backdated_delivery_reuses_bytes_without_leaking_binding_before_observation(tmp_path):
    ontology = Ontology.from_dict({"entities": ["Repository"]})
    with KnowledgeBase.open(tmp_path, ontology=ontology) as kb:
        later = _ingest(kb, "later", at=AT + timedelta(days=1))
        _ingest(kb, "earlier")
        assert kb.observation("repo", "earlier", at=AT).ontology.fingerprint == ontology.fingerprint
        assert kb.observation("repo", "later", at=AT) is None
        _replayed(kb, later, "later", at=AT + timedelta(days=1))
        assert kb.cypher("MATCH (n:LocalOntologyDefinition) RETURN count(n) AS n").records == [
            {"n": 1}
        ]


def test_custom_parser_config_is_preserved_and_changed_config_cannot_replay(tmp_path):
    artifact = ArtifactSpec(
        implementation="custom",
        implementation_version="1",
        config_fingerprint=json_fingerprint({"dialect": "a"}),
    )
    changed = artifact.model_copy(update={"config_fingerprint": json_fingerprint({"dialect": "b"})})
    batch = parse_enriched(
        ["src/main.py"],
        enrich_paths,
        source_instance="repo",
        revision_id="v1",
        parser_artifact=artifact,
    )
    assert batch.parser_artifact == artifact
    with KnowledgeBase.open(tmp_path) as kb:
        kb.ingest(batch, observed_at=AT)
        with pytest.raises(ValueError, match="already supplies"):
            kb.ingest(batch, parser_artifact=changed, observed_at=AT)
        with pytest.raises(WriteConflictError):
            _ingest(kb, "v1", parser_artifact=changed)
        observation = kb.observation("repo", "v1")
        assert observation.ontology is None and observation.parser_artifact == artifact
        kb.ingest(
            ["src/main.py"],
            parser=lambda rows, out: None,
            source_instance="repo",
            revision_id="undocumented",
            observed_at=AT,
        )
        assert kb.observation("repo", "undocumented").parser_artifact is None


def test_reject_non_ontology_without_creating_workspace(tmp_path):
    path = tmp_path / "absent"
    with (
        pytest.raises(TypeError, match="Ontology definition"),
        KnowledgeBase.open(path, ontology={}),
    ):
        pytest.fail("accepted a non-ontology")
    assert not path.exists()
