"""Offline integration of the actual tool-calling JERE provider with ONTO-KG."""

import json
from functools import partial

import pytest
from langchain_core.messages import AIMessage

from synirmos.core.context import ContextRequest, ExposureSet
from synirmos.core.extraction import ExtractionOperation
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest
from synirmos.core.models import GraphSettings
from synirmos.extraction.profiles import (
    allowlist_for_schema,
    profile_for_schema,
    propose_and_validate,
)
from synirmos.processing.agentic import JereLimits, ProposerVocabulary
from synirmos.resolution import ResolutionMap
from synirmos.runtime.publication import PublicationError, publish_approved
from synirmos.staging.store import StagingStore
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.mappings.evidence import EvidenceMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy
from tests.test_jere_basic import fake_tool_model, provider, tool_call
from tests.test_publication import ORG, PERSON, WORKS, _review, _spec, build


def _reply(outcome):
    if outcome == "abstained":
        return {"abstained": True}
    return {
        "entities": [
            {"key": "ada", "name": "Ada", "class_id": PERSON, "evidence_quotes": ["Ada"]},
            {"key": "acme", "name": "Acme", "class_id": ORG, "evidence_quotes": ["Acme"]},
        ],
        "relations": [
            {
                "source": "acme" if outcome == "domain-gap" else "ada",
                "target": "ada" if outcome == "domain-gap" else "acme",
                "predicate_id": WORKS,
                "polarity": "positive",
                "evidence_quotes": ["Ada works at Acme"],
            }
        ],
    }


@pytest.mark.parametrize("outcome", ["approved", "rejected", "domain-gap", "abstained"])
def test_jere_to_reviewed_publication(tmp_path, outcome):
    release, schema, captured, _, _, fixture = build()
    # Use the captured span as a standalone subject; no lexical chunk endpoint needed.
    subject = fixture.subject.model_copy(update={"chunk_occurrence_id": None})
    resolved = ResolvedMapper(domain_predicates=(WORKS,))
    evidence = EvidenceMapper()
    profile = profile_for_schema(
        schema,
        ontology_release=release.version,
        task=_spec("task"),
        model=_spec("scripted-model"),
        prompt=_spec("prompt"),
        tools=_spec("tools"),
    )
    grant = fixture.exposure.scope
    point = grant.snapshot.point
    source_instances = (subject.visibility.source_instance, resolved.source_instance)
    collection_ids = (*subject.visibility.collection_ids, resolved.collection_id)
    authority = dict(
        principal_id=grant.principal_id,
        authorization_fingerprint=grant.authorization_fingerprint,
        source_instances=source_instances,
        collection_ids=collection_ids,
        approvals=(ApprovalStatus.APPROVED,),
    )
    with GestaltGraphStore.create(
        GraphSettings(path=str(tmp_path / "graph")), run_id="test", node_indexes=("prov_run_id",)
    ) as store:
        factory = GestaltReadSessionFactory(store)

        def scope():
            pin = factory.pin(
                graph_profile_fingerprint=resolved.profile.fingerprint,
                point=point,
                ontology_release=release.version,
            )
            return ScopeGrant(snapshot=pin, **authority).restrict(ScopeRequest(point=point))

        operation = ExtractionOperation(
            subject=subject, profile=profile, exposure=ExposureSet(scope=scope())
        )
        classes, predicates = allowlist_for_schema(schema)
        model = fake_tool_model(
            tool_call("search_entities", {"query": "Ada"}),
            AIMessage(content=json.dumps(_reply(outcome))),
        )
        agent = provider(
            model,
            tmp_path,
            vocab=ProposerVocabulary(allowed_classes=classes, allowed_predicates=predicates),
            limits=JereLimits(enable_subject_tools=True),
        )
        subject.verify(captured.data)
        run = partial(propose_and_validate, operation, agent, schema, captured.data)
        candidates, gaps = run(run_id="initial")
        assert agent.invocations == 1
        assert agent.report.tool_steps == 1
        staging = StagingStore(tmp_path / "staging.jsonl")
        if outcome == "abstained":
            assert agent.report.abstained and agent.report.reason == "model abstained"
            assert not (candidates.entities or candidates.relations or gaps)
            assert store.label_counts(("Entity",)) == {"Entity": 0}
            return  # Host does not stage an abstention as a successful result.

        staged_id = staging.stage(candidates, gaps)
        retry, retry_gaps = run(run_id="redelivery")
        assert retry.run_id == "redelivery" and retry.operation == operation
        assert retry.entities == candidates.entities and retry.relations == candidates.relations
        assert retry_gaps == gaps and agent.report.cached and agent.invocations == 1
        assert staging.stage(retry, retry_gaps) == staged_id
        assert staging.get(staged_id)["run_ids"] == ("initial", "redelivery")
        policy = WritePolicy(**authority)
        publish = partial(
            publish_approved,
            staging=staging,
            staged_id=staged_id,
            resolution=ResolutionMap(),
            mapper=resolved,
            evidence_mapper=evidence,
            resolved_writer=store.writer(profile=resolved.profile, policy=policy),
            evidence_writer=store.writer(profile=evidence.profile, policy=policy),
            schema=schema,
            reads={captured.revision.revision_id: captured.data},
        )
        with pytest.raises(PublicationError, match="approved"):
            publish(run_id="pending")
        if outcome != "approved":
            if outcome == "domain-gap":
                assert len(candidates.entities) == 2 and not candidates.relations
                assert [gap.code for gap in gaps] == ["extraction-schema-violation"]
                assert staging.get(staged_id)["gaps"] == gaps
            staging.review(staged_id, _review("review:rejected", ApprovalStatus.REJECTED))
            with pytest.raises(PublicationError, match="approved"):
                publish(run_id="rejected")
            assert store.label_counts(("Entity", "Evidence")) == {"Entity": 0, "Evidence": 0}
            return

        assert not gaps
        staging.review(staged_id, _review("review:approved"))
        receipt = publish(run_id="test")
        pin_after_publication = scope().snapshot
        assert publish(run_id="test") == receipt
        assert scope().snapshot == pin_after_publication
        store.prepare_reads()
        with factory.open(scope()) as session:
            result = session.reader.read(
                ContextRequest(subject_id="verify", scope=session.reader.scope)
            )
        assert len(result.entities) == 2 and len(result.relationships) == 1
        claim = result.relationships[0]
        assert claim.predicate_id == WORKS
        assert claim.properties.to_dict()["polarity"] == "positive"
        assert claim.properties.to_dict()["review_decision_id"] == "review:approved"
        support = next(item for item in result.evidence if item.evidence_id in claim.evidence_ids)
        assert support.span is not None
        assert support.span.extract(captured.data).decode() == support.properties.to_dict()["quote"]
