"""Reviewed ontology evolution, identity decisions and support amendments."""

import json
from uuid import uuid4

from synirmos.core.context import KnowledgeQuery
from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.graph import ApprovedVersionReview, ScopeGrant, ScopeRequest
from synirmos.core.reasoning import EqualityPolicy
from synirmos.core.supports import (
    PublishedEqualityRef,
    PublishedSupportRef,
    ReviewedEqualityMerge,
    ReviewedEqualityUnmerge,
    ReviewedSupportChange,
)
from synirmos.core.temporal import ValidInterval
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.induction import CorpusPassage, run_induction
from synirmos.processing.ontology.induction_review import (
    InductionReview,
    StagedInduction,
    TermDecision,
    stage_induction,
)
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.storage.mappings.induced_release import publish_induced_release
from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
from synirmos.storage.readers import GestaltReadSessionFactory

from .demo import METHOD, SAMPLES
from .workflow import context
from .workspace import ACTOR, APPROVED, POLICY, RUN, Workbench, now, point


def _induction_reply(_request, _limit):
    terms = [
        {
            "kind": "class",
            "name": "Date",
            "definition": "A calendar date or year.",
            "citations": [{"passage": 0, "quote": "2020"}],
        },
        {
            "kind": "property",
            "name": "proposed in",
            "definition": "The year a method was first proposed.",
            "domains": [METHOD],
            "ranges": ["Date"],
            "citations": [{"passage": 0, "quote": SAMPLES["method"][1]}],
        },
    ]
    return json.dumps({"proposals": terms}).encode()


def induce(w: Workbench, source_id: str) -> dict:
    source = w.get("source", source_id)
    if source["sample"] != "method":
        raise ValueError("The offline induction fixture uses the bundled Research note")
    w.require_room("induction")
    subject, raw = w.subject(source, 0)
    spec = ArtifactSpec(
        implementation="onto-studio:offline-induction",
        implementation_version="1",
        config_fingerprint=json_fingerprint("v1"),
    )
    with w.session(None) as (session, selected):
        run = run_induction(
            (CorpusPassage(subject, raw),),
            scope=session.scope,
            release=selected.release,
            release_id=selected.activation_id,
            model=spec,
            prompt=spec,
            propose=_induction_reply,
        )
        stage = stage_induction(run, base=selected.release, activation_id=selected.activation_id)
    return w.put(
        "induction",
        stage.fingerprint,
        {"id": stage.fingerprint, "stage": stage.model_dump(mode="json")},
    )


def evolve(w: Workbench, handle: str, *, version: str, decisions: list[TermDecision]) -> dict:
    row = w.get("induction", handle)
    stage = StagedInduction.model_validate(row["stage"])
    w.require_room("release")
    if row.get("release_id") or any(r["version"] == version for r in w.rows("release")):
        raise ValueError("Use a fresh stage and a new immutable version")
    at = now()
    mapper = OntologyBundleMapper()
    pin = GestaltReadSessionFactory(w.store).pin(
        point=point(at), graph_profile_fingerprint=mapper.profile.fingerprint
    )
    scope = ScopeGrant(
        principal_id=ACTOR,
        authorization_fingerprint=POLICY.authorization_fingerprint,
        source_instances=(mapper.source_instance,),
        collection_ids=(mapper.collection_id,),
        approvals=(APPROVED,),
        snapshot=pin,
    ).restrict(ScopeRequest(point=point(at)))
    review = InductionReview(
        stage_fingerprint=handle, reviewer=ACTOR, reviewed_at=at, decisions=tuple(decisions)
    )
    artifact_id = uuid4().hex
    target = w.root / "artifacts" / artifact_id
    target.mkdir(parents=True)
    result = publish_induced_release(
        w.store,
        stage,
        review,
        current_scope=scope,
        mapper=mapper,
        policy=POLICY,
        version=version,
        at=at,
        audit_path=target / "review.json",
        run_id=RUN,
    )
    release = result.release
    registry = OntologyRegistry(
        classes=release.classes, properties=release.properties, updated_at=at
    )
    document = OntologyDocument.from_registry(
        registry, version=version, supersedes=release.supersedes
    )
    w.kg.ontologies.export(document, target, "ontology")
    release_id = mapper.release_id(version)
    record = w.put(
        "release",
        release_id,
        {
            "id": release_id,
            "version": version,
            "fingerprint": release.fingerprint,
            "artifact": artifact_id,
            "published_at": at.isoformat(),
            "supersedes": release.supersedes,
        },
    )
    w.put(
        "induction",
        handle,
        {**row, "release_id": release_id, "review": review.model_dump(mode="json")},
    )
    return record


def _review(rationale):
    return ApprovedVersionReview(
        decision_id=f"review:{uuid4().hex}", actor_id=ACTOR, rationale=rationale, decided_at=now()
    )


def retract_support(w, relationship_id, version_id, rationale):
    with w.session(None) as (session, release):
        result = context(session, KnowledgeQuery(relationship_ids=(relationship_id,)))
        edge = next((r for r in result.relationships if r.relationship_id == relationship_id), None)
        if edge is None or edge.version_id != version_id:
            raise ValueError("Support is no longer visible at this version; refresh the graph")
        change = ReviewedSupportChange(
            target=PublishedSupportRef.from_record(edge),
            review=_review(rationale),
            valid=edge.visibility.timing.valid,
        )
        w.kg.revise_support(
            session,
            change,
            policy=POLICY.model_copy(update={"ontology_release": release.activation_id}),
        )
    w.store.prepare_reads()
    return {"decision": change.review, "target": change.target}


def decide_identity(w, *, left, right, rationale):
    with w.session(None) as (session, release):
        review = _review(rationale)
        decision = ReviewedEqualityMerge(
            left_id=left,
            right_id=right,
            review=review,
            valid=ValidInterval(start=session.scope.snapshot.point.valid_time),
        )
        w.kg.merge_entities(
            session,
            decision,
            policy=POLICY.model_copy(update={"ontology_release": release.activation_id}),
        )
    w.store.prepare_reads()
    return {"decision": decision.decision}


def undo_identity(w, *, record_id, version_id, rationale):
    with w.session(None) as (session, release):
        result = context(session, KnowledgeQuery(entity_ids=(record_id,)))
        record = next(
            (
                e
                for e in result.entities
                if e.entity_id == record_id and e.labels == ("ReviewedSameAs",)
            ),
            None,
        )
        if record is None or record.version_id != version_id:
            raise ValueError(
                "Identity decision is no longer visible at this version; refresh the graph"
            )
        change = ReviewedEqualityUnmerge(
            target=PublishedEqualityRef(entity_id=record_id, version_id=version_id),
            review=_review(rationale),
            valid=record.visibility.timing.valid,
        )
        w.kg.unmerge_entities(
            session,
            change,
            policy=POLICY.model_copy(update={"ontology_release": release.activation_id}),
        )
    w.store.prepare_reads()
    return {"decision": change.review, "target": change.target}


def reason(w, session, predicate):
    frozen = {r["id"]: r["text"].encode("utf-8") for r in w.rows("source")}
    return session.reasoning(frozen_reads=frozen).evaluate(
        predicate=predicate, equality=EqualityPolicy()
    )
