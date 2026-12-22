"""Extraction, explicit review, and approved same-pin graph projections."""

import json
from dataclasses import asdict
from uuid import uuid4

from langsmith import tracing_context

from synirmos.context.providers import GraphContextProvider
from synirmos.core.context import ContextRequest, ExposureSet, KnowledgeQuery
from synirmos.core.extraction import ExtractionLimits, ReviewDecision
from synirmos.core.graph import ApprovalStatus
from synirmos.core.models import LLMSettings
from synirmos.extraction.fakes import (
    CapitalizedMentionFake,
    FakeChatMessage,
    FakeToolCall,
    scripted_chat_model,
)
from synirmos.extraction.profiles import allowlist_for_schema
from synirmos.processing.agentic import JereExtractor, ProposerVocabulary
from synirmos.processing.agentic.common import AgentCache
from synirmos.staging.store import StagingStore

from .demo import METHOD, ORG, PERSON, WORKS
from .workspace import ACTOR, APPROVED, POLICY, RESOLVED, Missing, Workbench, now, point


def staging(w: Workbench) -> StagingStore:
    return StagingStore(w.root / "staging.jsonl")


def context(session, query: KnowledgeQuery | None = None):
    return GraphContextProvider().select(
        ContextRequest(subject_id="studio", scope=session.scope, query=query or KnowledgeQuery()),
        reader=session.reader,
    )


def _entity(key, name, class_id, known, *, reuse=False):
    out = {"key": key, "name": name, "class_id": class_id, "evidence_quotes": [name]}
    matches = []
    for item in known:
        fields = item.properties.to_dict()
        if fields.get("name") == name and fields.get("class_id") == class_id:
            matches.append(item)
    if reuse and len(matches) == 1:
        out["reuse"] = matches[0].entity_id
    return out


def _script(sample, schema, known, text):
    """An explicitly fictional model reply; the real JERE runner handles tools."""
    if sample == "method":
        records = [_entity("method", "Aurora method", METHOD, known)]
        if (
            "onto:date" in schema.allowed_classes
            and "onto:proposed_in" in schema.allowed_predicates
        ):
            records.append(_entity("date", "2020", "onto:date", known))
            edges = [
                {
                    "source": "method",
                    "target": "date",
                    "predicate_id": "onto:proposed_in",
                    "evidence_quotes": [text],
                }
            ]
        else:
            edges = []
        tool = FakeToolCall(name="get_subject_excerpt", args={"start": 0, "length": 100})
    else:
        name = "A. Vale" if sample == "alias" else "Ada Vale"
        records = [
            _entity("person", name, PERSON, known, reuse=sample == "bulletin"),
            _entity("org", "North Observatory", ORG, known, reuse=sample in {"bulletin", "alias"}),
        ]
        left, right = ("org", "person") if sample == "gap" else ("person", "org")
        edges = [
            {"source": left, "target": right, "predicate_id": WORKS, "evidence_quotes": [text]}
        ]
        tool = FakeToolCall(name="search_entities", args={"query": "Observatory", "limit": 5})
    return (
        FakeChatMessage(tool_calls=(tool,)),
        FakeChatMessage(content=json.dumps({"entities": records, "relations": edges})),
    )


def propose(w: Workbench, *, source_id, chunk, activation, engine) -> dict:
    w.require_room("proposal")
    source = w.get("source", source_id)
    subject, raw = w.subject(source, chunk)
    report = {}
    with w.session(activation) as (session, ontology):
        publisher = w.kg.publisher(ontology=ontology, policy=POLICY, staging_path=staging(w).path)
        exposure = ExposureSet(scope=session.scope)
        if engine == "jere":
            if not source["sample"]:
                raise ValueError("The scripted JERE model only understands the bundled sources")
            available = context(session)
            ids = tuple(
                e.entity_id for e in available.entities if e.visibility.source_instance == RESOLVED
            )[:16]
            known = context(session, KnowledgeQuery(entity_ids=ids, relationship_ids=()))
            exposed = known.entities
            script = _script(source["sample"], publisher.schema, exposed, subject.text)
            classes, predicates = allowlist_for_schema(publisher.schema)
            extractor = JereExtractor(
                scripted_chat_model(script),
                LLMSettings(provider="offline-fixture", model="studio-script", max_attempts=1),
                cache=AgentCache(w.root / "agent-cache.json"),
                vocabulary=ProposerVocabulary(
                    allowed_classes=classes, allowed_predicates=predicates
                ),
                known_entities=exposed,
                schema_fingerprint=publisher.schema.fingerprint,
            )
            exposure = ExposureSet(scope=session.scope, contexts=(known.exposure(),))
            report = {
                "context_status": known.status,
                "exposed_entities": [e.properties.to_dict().get("name") for e in exposed],
                "scripted_tool": script[0].tool_calls[0].name,
            }
        else:
            extractor = CapitalizedMentionFake(publisher.schema)
        # Global LangChain tracing environment variables must not send fixture
        # source text or scoped graph context to a third-party service.
        with tracing_context(enabled=False):
            result = publisher.propose(
                subject,
                extractor,
                original=raw,
                session=session,
                exposure=exposure,
                limits=ExtractionLimits(max_entities=32, max_relations=48, max_evidence_spans=112),
                run_id=f"proposal:{uuid4().hex}",
            )
        if engine == "jere":
            report.update(asdict(extractor.report))
            if extractor.report.abstained:
                return {"id": None, "engine": engine, "report": report}
        if not (result.candidates.entities or result.candidates.relations or result.gaps):
            return {"id": None, "engine": engine, "report": {**report, "reason": "No candidates"}}
        staged_id = publisher.stage(result)
    w.put("proposal", staged_id, {"id": staged_id, "engine": engine, "report": report})
    return proposal_view(w, staging(w).get(staged_id))


def proposal_view(w, record) -> dict:
    candidates = record["candidates"]
    handle = record["staged_id"]
    subject = candidates.operation.subject
    try:
        metadata = w.get("proposal", handle)
    except Missing:
        # The staging journal is authoritative even if a crash interrupted
        # writing optional UI diagnostics to the catalog.
        metadata = {
            "id": handle,
            "engine": candidates.operation.profile.model.implementation,
            "report": {},
        }
    return {
        **metadata,
        "source_id": subject.revision.revision_id,
        "release_id": candidates.operation.profile.ontology_release,
        "subject_text": subject.text,
        "snapshot": candidates.operation.exposure.scope.snapshot,
        "entities": candidates.entities,
        "relations": candidates.relations,
        "gaps": record["gaps"],
        "reviews": record["reviews"],
        "published": any(row["id"] == handle for row in w.rows("receipt")),
    }


def review(w, staged_id, *, status, rationale):
    record = staging(w).get(staged_id)
    records = record["reviews"]
    if records and records[-1].status.value == status and records[-1].rationale == rationale:
        return proposal_view(w, record)
    if records and records[-1].status == APPROVED:
        raise ValueError("Use published support maintenance for approved work")
    decision = ReviewDecision(
        decision_id=f"review:{uuid4().hex}",
        actor_id=ACTOR,
        decided_at=now(),
        status=ApprovalStatus(status),
        rationale=rationale,
    )
    return proposal_view(w, staging(w).review(staged_id, decision))


def publish(w, staged_id) -> dict:
    record = staging(w).get(staged_id)
    reviews = record["reviews"]
    if not reviews or reviews[-1].status != APPROVED:
        raise ValueError("Publication requires a recorded approved review")
    candidates = record["candidates"]
    if not (candidates.entities or candidates.relations):
        raise ValueError("There are no validated candidates to publish")
    activation = candidates.operation.profile.ontology_release
    ontology = w.release(activation, at=point())
    source = w.get("source", candidates.operation.subject.revision.revision_id)
    publisher = w.kg.publisher(ontology=ontology, policy=POLICY, staging_path=staging(w).path)
    trace = publisher.publish(
        staged_id, decision=reviews[-1], original=source["text"].encode("utf-8")
    )
    return w.put("receipt", staged_id, {"id": staged_id, **asdict(trace)})


def graph_view(session, ontology) -> dict:
    result = context(session)
    entities = [item for item in result.entities if item.visibility.source_instance == RESOLVED]
    supports = [
        item
        for item in result.relationships
        if item.visibility.source_instance == RESOLVED and item.predicate_id != "MENTIONS"
    ]
    evidence_ids = {eid for item in [*entities, *supports] for eid in item.evidence_ids}
    return {
        "snapshot": session.scope.snapshot,
        "release": ontology.release.version,
        "status": result.status,
        "gaps": result.gaps,
        "entities": entities,
        "supports": supports,
        "evidence": [item for item in result.evidence if item.evidence_id in evidence_ids],
        "identity_decisions": [
            item for item in result.entities if item.labels == ("ReviewedSameAs",)
        ],
    }
