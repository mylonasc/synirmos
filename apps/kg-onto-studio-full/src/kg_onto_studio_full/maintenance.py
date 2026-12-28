"""Reviewed ontology evolution, identity decisions and support amendments."""

import json
from uuid import uuid4

from langsmith import tracing_context

from synirmos.core.context import KnowledgeQuery
from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.graph import ApprovedVersionReview, ReadView
from synirmos.core.logging import get_logger, log_stage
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
from synirmos.processing.ontology.induction import CorpusPassage, InductionLimits, run_induction
from synirmos.processing.ontology.induction_review import (
    InductionReview,
    StagedInduction,
    TermDecision,
    stage_induction,
)
from synirmos.processing.ontology.rdf import DEFAULT_BASE_IRI
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.runtime.equality import merge_reviewed_equality, unmerge_reviewed_equality
from synirmos.runtime.supports import revise_published_support
from synirmos.storage.mappings.equality import EqualityMapper
from synirmos.storage.mappings.induced_release import publish_induced_release
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.mappings.ontology_bundle import OntologyBundleMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.point_reasoning import GestaltPointReasoningSession
from synirmos.storage.readers import GestaltReadSessionFactory

from . import models
from .demo import METHOD, SAMPLES
from .workflow import context
from .workspace import ACTOR, READ_LIMITS, RESOLVED, RUN, Workbench, now, point

_LOGGER = get_logger("kg_onto_studio_full.maintenance")
IDENTITY = EqualityMapper()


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


def induce(
    w: Workbench,
    source_id: str,
    *,
    engine,
    consent,
    brief,
    chunks,
    provider_id: str | None = None,
) -> dict:
    source = w.get("source", source_id)
    live = engine in {"ollama", "llm"}
    if engine == "llm" and not provider_id:
        raise ValueError("Select a configured LLM provider first")
    if live and not consent:
        target = (
            models.get_provider(w, provider_id).name if provider_id else "the local Ollama server"
        )
        raise ValueError(f"Confirm sharing the selected passages with {target}")
    if not live and (source["sample"] != "method" or chunks != [0]):
        raise ValueError("The offline induction fixture uses the bundled Research note")
    if len(set(chunks)) != len(chunks):
        raise ValueError("Choose distinct chunks for the induction sample")
    w.require_capacity("induction")
    sample = tuple(CorpusPassage(*w.subject(source, chunk)) for chunk in chunks)
    spec = ArtifactSpec(
        implementation="onto-studio:offline-induction",
        implementation_version="1",
        config_fingerprint=json_fingerprint("v1"),
    )
    backend = _induction_reply
    model_spec = spec
    if live:
        config = models.get(w)
        profile, descriptor, backend = models.induction(
            config, w=w, provider_id=provider_id if engine == "llm" else None
        )
        model_spec = ArtifactSpec(
            implementation=f"{profile.kind}:{descriptor.name}",
            implementation_version="1",
            config_fingerprint=json_fingerprint(
                {
                    "provider_id": profile.id,
                    "revision": descriptor.revision,
                    "decoding": config.ollama.model_dump(),
                }
            ),
        )
        spec = ArtifactSpec(
            implementation="onto-studio:llm-induction",
            implementation_version="1",
            config_fingerprint=json_fingerprint("induction-chat-backend-v1"),
        )
    with (
        log_stage("studio.induce", engine=engine, source_id=source_id),
        w.session(None) as (session, selected),
        tracing_context(enabled=False),
    ):
        _LOGGER.info(
            "Running ontology induction: source=%r engine=%s chunks=%s",
            source["title"],
            engine,
            chunks,
        )
        run = run_induction(
            sample,
            scope=session.scope,
            release=selected.release,
            release_id=selected.activation_id,
            model=model_spec,
            prompt=spec,
            propose=backend,
            brief=brief,
            limits=InductionLimits(max_passages=8, max_request_bytes=20_000),
        )
        if run.abstention or not run.proposals:
            _LOGGER.warning("Ontology induction abstained: %s", run.abstention or "no proposals")
            return {"id": None, "reason": run.abstention or "No grounded new terms were suggested"}
        stage = stage_induction(run, base=selected.release, activation_id=selected.activation_id)
        _LOGGER.info("Staged %d induced term proposal(s)", len(run.proposals))
    return w.put(
        "induction",
        stage.fingerprint,
        {"id": stage.fingerprint, "stage": stage.model_dump(mode="json"), "engine": engine},
    )


def evolve(w: Workbench, handle: str, *, version: str, decisions: list[TermDecision]) -> dict:
    row = w.get("induction", handle)
    stage = StagedInduction.model_validate(row["stage"])
    w.require_capacity("release")
    if row.get("release_id") or any(r["version"] == version for r in w.rows("release")):
        raise ValueError("Use a fresh stage and a new immutable version")
    at = now()
    mapper = OntologyBundleMapper()
    pin = GestaltReadSessionFactory(w.store).pin(
        point=point(at), graph_profile_fingerprint=mapper.profile.fingerprint
    )
    scope = ReadView(snapshot=pin, limits=READ_LIMITS)
    review = InductionReview(
        stage_fingerprint=handle, reviewer=ACTOR, reviewed_at=at, decisions=tuple(decisions)
    )
    artifact_id = uuid4().hex
    target = w.root / "artifacts" / artifact_id
    target.mkdir(parents=True)
    base_iri = w.get("release", stage.run.snapshot.ontology_release).get(
        "base_iri", DEFAULT_BASE_IRI
    )
    result = publish_induced_release(
        w.store,
        stage,
        review,
        current_scope=scope,
        mapper=mapper,
        version=version,
        at=at,
        audit_path=target / "review.json",
        run_id=RUN,
        base_iri=base_iri,
    )
    release = result.release
    registry = OntologyRegistry(
        classes=release.classes, properties=release.properties, updated_at=at
    )
    document = OntologyDocument.from_registry(
        registry,
        version=version,
        supersedes=release.supersedes,
        base_iri=base_iri,
    )
    document.write(target, "ontology")
    release_id = mapper.release_id(version)
    record = w.put(
        "release",
        release_id,
        {
            "id": release_id,
            "version": version,
            "fingerprint": release.fingerprint,
            "artifact": artifact_id,
            "base_iri": base_iri,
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


def _current_decision(session, left, right):
    """The pair's active reviewed identity decision record at the current head, if any."""
    record_id = IDENTITY.link_id(left, right)
    result = context(session, KnowledgeQuery(entity_ids=(record_id,)))
    return next(
        (
            item
            for item in result.entities
            if item.entity_id == record_id and item.labels == ("ReviewedSameAs",)
        ),
        None,
    )


def retract_support(w, relationship_id, version_id, rationale):
    with w.session(None) as (session, _release):
        result = context(session, KnowledgeQuery(relationship_ids=(relationship_id,)))
        edge = next((r for r in result.relationships if r.relationship_id == relationship_id), None)
        if edge is None or edge.version_id != version_id:
            raise ValueError("Support is no longer visible at this version; refresh the graph")
        change = ReviewedSupportChange(
            target=PublishedSupportRef.from_record(edge),
            review=_review(rationale),
            valid=edge.visibility.timing.valid,
        )
        ont = GraphOntologyContextProvider().select_pinned(reader=session.reader)
        predicates = tuple(sorted(p.property_id for p in ont.release.properties))
        mapper = ResolvedMapper(source_instance=RESOLVED, domain_predicates=predicates)
        writer = w.store.writer(profile=mapper.profile)
        revise_published_support(
            change,
            reader=session.reader,
            ontology=ont,
            mapper=mapper,
            writer=writer,
            run_id=RUN,
        )
    w.store.prepare_reads()
    return {"decision": change.review, "target": change.target}


def decide_identity(w, *, left, right, rationale, revision=None):
    """Record one reviewed identity decision, or revise that pair's current decision.

    A second decision for a pair already under review is only accepted when the
    caller names the exact current decision version it replaces. This keeps a
    stale UI state from silently superseding a newer reviewed decision.
    """
    if left == right:
        raise ValueError("Choose two different individuals for an identity decision")
    pair = IDENTITY.link_id(left, right)
    if revision and revision.get("entity_id") != pair:
        raise ValueError("That revision target belongs to a different identity decision")
    with w.session(None) as (session, _release):
        current = _current_decision(session, left, right)
        if current is None and revision:
            raise ValueError(
                "This pair has no current approved decision to revise; undo the earlier "
                "decision or stage a fresh one without a revision target"
            )
        if current is not None and not revision:
            raise ValueError(
                "This pair already has an approved identity decision "
                f"(record …{current.entity_id[-10:]}, version …{current.version_id[-10:]}). "
                "Resubmit targeting that decision to revise it, or undo the current decision first"
            )
        if revision and revision["version_id"] != current.version_id:
            raise ValueError(
                "That revision targets an older decision version; refresh Maintain and retry"
            )
        review = _review(rationale)
        decision = ReviewedEqualityMerge(
            left_id=left,
            right_id=right,
            review=review,
            valid=ValidInterval(start=session.scope.snapshot.point.valid_time),
            revision=PublishedEqualityRef.model_validate(revision) if revision else None,
        )
        ont = GraphOntologyContextProvider().select_pinned(reader=session.reader)
        writer = w.store.writer(profile=IDENTITY.profile)
        merge_reviewed_equality(
            decision,
            reader=session.reader,
            ontology=ont,
            mapper=IDENTITY,
            writer=writer,
            run_id=RUN,
        )
    w.store.prepare_reads()
    return {"decision": decision.decision, "revised": current is not None}


def undo_identity(w, *, record_id, version_id, rationale):
    with w.session(None) as (session, _release):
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
        ont = GraphOntologyContextProvider().select_pinned(reader=session.reader)
        writer = w.store.writer(profile=IDENTITY.profile)
        unmerge_reviewed_equality(
            change,
            reader=session.reader,
            ontology=ont,
            mapper=IDENTITY,
            writer=writer,
            run_id=RUN,
        )
    w.store.prepare_reads()
    return {"decision": change.review, "target": change.target}


def reason(w, session, predicate):
    frozen = {r["id"]: r["text"].encode("utf-8") for r in w.rows("source")}
    return GestaltPointReasoningSession(
        session.reader, GraphOntologyContextProvider(), frozen_reads=frozen
    ).evaluate(predicate=predicate, equality=EqualityPolicy())
