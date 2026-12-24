"""Extraction, explicit review, and approved same-pin graph projections."""

import json
from dataclasses import asdict
from uuid import uuid4

from langsmith import tracing_context

from synirmos.context.providers import GraphContextProvider
from synirmos.core.context import ContextRequest, ExposureSet, KnowledgeQuery
from synirmos.core.extraction import ExtractionCandidates, ExtractionLimits, ReviewDecision
from synirmos.core.graph import ApprovalStatus
from synirmos.core.linking import LinkingContext, LinkingPolicy
from synirmos.core.logging import get_logger, log_stage
from synirmos.core.models import LLMSettings
from synirmos.extraction.correction import CorrectingExtractor
from synirmos.extraction.fakes import (
    CapitalizedMentionFake,
    FakeChatMessage,
    FakeToolCall,
    scripted_chat_model,
)
from synirmos.extraction.profiles import allowlist_for_schema
from synirmos.facade import ValidatedProposal
from synirmos.processing.agentic import JereExtractor, ProposerVocabulary
from synirmos.processing.agentic.common import AgentCache
from synirmos.processing.agentic.limits import JereLimits
from synirmos.processing.ontology.compiler import correction_policy_for_release
from synirmos.resolution import (
    CompositeEntityLinker,
    ExactNameEntityLinker,
    FuzzyNameEntityLinker,
    apply_link_proposals,
    canonical_representatives,
)
from synirmos.staging.store import StagingStore

from . import models
from .demo import CHAPTERS, METHOD, ORG, PERSON, REPORT_SAMPLE, SAMPLES, WORKS
from .structure import approved_structure
from .workspace import ACTOR, APPROVED, POLICY, RESOLVED, Missing, Workbench, now, point

_LOGGER = get_logger("kg_onto_studio_full.workflow")


def staging(w: Workbench) -> StagingStore:
    return StagingStore(w.root / "staging.jsonl")


def context(session, query: KnowledgeQuery | None = None):
    return GraphContextProvider().select(
        ContextRequest(subject_id="studio", scope=session.scope, query=query or KnowledgeQuery()),
        reader=session.reader,
    )


_DEFAULT_STUDIO_LINKING_POLICY = LinkingPolicy(
    auto_link_threshold=0.90,
    min_candidate_score=0.45,
    ambiguity_margin=0.10,
    max_alternatives=5,
    require_same_class=True,
    respect_existing_reuse=True,
)


def _class_ancestors(release) -> dict[str, tuple[str, ...]]:
    parents = {cls.class_id: cls.parent_ids for cls in release.classes}
    ancestors: dict[str, tuple[str, ...]] = {}
    for class_id in parents:
        seen: list[str] = []
        queue = list(parents.get(class_id, ()))
        while queue:
            parent = queue.pop(0)
            if parent in seen:
                continue
            seen.append(parent)
            queue.extend(parents.get(parent, ()))
        if seen:
            ancestors[class_id] = tuple(seen)
    return ancestors


def _same_document_entities(available, source_id: str) -> tuple[str, ...]:
    chunk_ids = {
        e.entity_id
        for e in available.entities
        if "Chunk" in e.labels and e.properties.to_dict().get("revision_id") == source_id
    }
    if not chunk_ids:
        return ()
    return tuple(
        sorted(
            {
                rel.target_id
                for rel in available.relationships
                if rel.predicate_id == "MENTIONS" and rel.source_id in chunk_ids
            }
        )
    )


def _default_linker() -> CompositeEntityLinker:
    return CompositeEntityLinker((ExactNameEntityLinker(), FuzzyNameEntityLinker()))


def _link_targets_view(available) -> list[dict]:
    resolved = [e for e in available.entities if e.visibility.source_instance == RESOLVED]
    decisions = [e for e in available.entities if e.labels == ("ReviewedSameAs",)]
    _, members_by_rep = canonical_representatives(resolved, decisions)
    by_id = {e.entity_id: e for e in resolved}
    targets = []
    for rep_id, members in sorted(members_by_rep.items()):
        rec = by_id[rep_id]
        fields = rec.properties.to_dict()
        aliases = []
        for member_id in members:
            member_name = by_id[member_id].properties.to_dict().get("name") or member_id
            if member_name not in aliases:
                aliases.append(member_name)
        targets.append(
            {
                "entity_id": rep_id,
                "name": fields.get("name") or rep_id,
                "class_id": fields.get("class_id") or "untyped",
                "aliases": aliases,
                "merged_count": len(members),
            }
        )
    targets.sort(key=lambda item: (item["name"].casefold(), item["entity_id"]))
    return targets


def _link_candidates(session, ontology, candidates, *, source_id: str, run_id: str):
    available = context(session)
    resolved = tuple(e for e in available.entities if e.visibility.source_instance == RESOLVED)
    decisions = tuple(e for e in available.entities if e.labels == ("ReviewedSameAs",))
    if not candidates.entities:
        return candidates, None, _link_targets_view(available)
    linking_ctx = LinkingContext(
        candidates=candidates,
        known_entities=resolved,
        identity_decisions=decisions,
        class_ancestors=_class_ancestors(ontology.release),
        same_document_entity_ids=_same_document_entities(available, source_id),
        policy=_DEFAULT_STUDIO_LINKING_POLICY,
    )
    link_report = _default_linker().link(linking_ctx, run_id=f"link:{run_id}")
    linked = apply_link_proposals(
        candidates,
        link_report,
        known_entities=resolved,
        known_evidence=available.evidence,
    )
    return linked, link_report, _link_targets_view(available)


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
    if sample == REPORT_SAMPLE:
        claims = next(
            (claims for heading, _, claims in CHAPTERS if text.startswith(f"# {heading}\n")), ()
        )
        entities = dict.fromkeys(item for left, _, right, _ in claims for item in (left, right))
        if not claims or any(quote not in text for _, _, _, quote in claims):
            raise ValueError("Choose a complete chapter from the bundled Aurora field report")
        if set(class_id for _, class_id in entities) - set(schema.allowed_classes) or any(
            predicate not in schema.allowed_predicates for _, predicate, _, _ in claims
        ):
            raise ValueError("Load and publish the bundled ontology template for the field report")
        keys = {item: f"e{i}" for i, item in enumerate(entities)}
        records = [
            _entity(key, name, class_id, known, reuse=True)
            for (name, class_id), key in keys.items()
        ]
        edges = [
            {
                "source": keys[left],
                "target": keys[right],
                "predicate_id": predicate,
                "evidence_quotes": [quote],
            }
            for left, predicate, right, quote in claims
        ]
        tool = FakeToolCall(name="get_subject_excerpt", args={"start": 0, "length": 100})
    elif sample == "method":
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


def _jere(
    w,
    publisher,
    session,
    source,
    subject,
    *,
    live,
    provider_id,
    share_context,
    config,
):
    known = None
    if not live or share_context:
        available = context(session)
        ids = tuple(
            e.entity_id for e in available.entities if e.visibility.source_instance == RESOLVED
        )[:48]
        known = context(session, KnowledgeQuery(entity_ids=ids, relationship_ids=()))
    exposed = known.entities if known else ()
    report = {
        "context_status": known.status if known else "not shared",
        "exposed_entities": [e.properties.to_dict().get("name") for e in exposed],
    }
    classes, predicates = allowlist_for_schema(publisher.schema)
    vocabulary = ProposerVocabulary(allowed_classes=classes, allowed_predicates=predicates)
    cache = AgentCache(w.root / "agent-cache.json")
    if live:
        profile, provider, chat_config, descriptor = models.resolve_chat_provider(
            w, config, provider_id=provider_id, induction=False
        )
        options = config.ollama.model_dump()
        settings = LLMSettings(
            provider=provider.name,
            model=descriptor.name,
            temperature=chat_config.temperature or 0.0,
            max_attempts=config.jere.max_attempts,
        )
        limits = JereLimits(**config.jere.model_dump(exclude={"max_attempts"}))
        extractor = JereExtractor.from_provider(
            provider,
            chat_config,
            settings=settings,
            cache=cache,
            vocabulary=vocabulary,
            known_entities=exposed,
            limits=limits,
            schema_fingerprint=publisher.schema.fingerprint,
            model_revision=descriptor.revision,
        )
        report.update(
            provider_id=profile.id,
            provider_name=profile.name,
            provider_kind=profile.kind,
            base_url=profile.base_url,
            model=descriptor.name,
            revision=descriptor.revision,
            **(
                {"digest": descriptor.revision, "device": "cpu"} if profile.kind == "ollama" else {}
            ),
            decoding=options,
            jere=config.jere.model_dump(),
        )
    else:
        if source["sample"] not in SAMPLES:
            raise ValueError("Scripted JERE is only available for the fictional demo samples")
        script = _script(source["sample"], publisher.schema, exposed, subject.text)
        chat = scripted_chat_model(script)
        settings = LLMSettings(provider="offline-fixture", model="studio-script", max_attempts=1)
        limits = JereLimits()
        report["scripted_tool"] = script[0].tool_calls[0].name
        extractor = JereExtractor(
            chat,
            settings,
            cache=cache,
            vocabulary=vocabulary,
            known_entities=exposed,
            limits=limits,
            schema_fingerprint=publisher.schema.fingerprint,
        )
    return (
        extractor,
        ExposureSet(scope=session.scope, contexts=(known.exposure(),) if known else ()),
        report,
    )


def _require_consented(
    w: Workbench,
    engine: str,
    consent: bool,
    *,
    provider_id: str | None = None,
    plural: bool = False,
) -> None:
    if engine == "llm" and not provider_id:
        raise ValueError("Select a configured LLM provider first")
    if engine in {"ollama", "llm"} and not consent:
        target = (
            models.get_provider(w, provider_id).name if provider_id else "the local Ollama server"
        )
        noun = "passages" if plural else "passage"
        raise ValueError(f"Confirm sharing the selected {noun} with {target}")


def _stage_candidates(
    w,
    session,
    ontology,
    *,
    source,
    chunk: int,
    subject,
    raw,
    engine,
    provider_id,
    share_context,
    config,
) -> tuple[str | None, dict]:
    """Run one proposer + pipeline entity linker over one chunk and stage admitted candidates."""
    live_llm = engine in {"ollama", "llm"}
    with log_stage(
        "studio.propose",
        engine=engine,
        provider_id=provider_id or "",
        source_id=source["id"],
        chunk=chunk,
    ):
        _LOGGER.info(
            "Starting proposal: source=%r chunk=%d engine=%s share_context=%s",
            source["title"],
            chunk,
            engine,
            share_context,
        )
        publisher = w.kg.publisher(ontology=ontology, policy=POLICY, staging_path=staging(w).path)
        exposure = ExposureSet(scope=session.scope)
        report: dict = {}
        if engine in {"jere", "ollama", "llm"}:
            extractor, exposure, report = _jere(
                w,
                publisher,
                session,
                source,
                subject,
                live=live_llm,
                provider_id=provider_id if engine == "llm" else None,
                share_context=share_context,
                config=config,
            )
        elif engine in {"gliner", "gliner-relex"}:
            extractor = models.local_gliner(config, ontology.release, engine)
            report = {
                "model": extractor.model_id,
                "device": "cpu",
                "threshold": extractor.threshold,
                "decoding": config.relex.model_dump()
                if engine == "gliner-relex"
                else config.gliner.model_dump(),
            }
        else:
            extractor = CapitalizedMentionFake(publisher.schema)
        resolved_known = tuple(
            e for e in context(session).entities if e.visibility.source_instance == RESOLVED
        )
        correcting = (
            CorrectingExtractor(
                extractor,
                publisher.schema,
                policy=correction_policy_for_release(ontology.release),
                known_entities=resolved_known,
            )
            if engine != "lexical"
            else None
        )
        # Global LangChain tracing must not send source text or graph context elsewhere.
        with tracing_context(enabled=False):
            result = publisher.propose(
                subject,
                correcting if correcting is not None else extractor,
                original=raw,
                session=session,
                exposure=exposure,
                limits=ExtractionLimits(**config.candidates.model_dump()),
                run_id=f"proposal:{uuid4().hex}",
            )
        if engine != "lexical":
            report.update(asdict(extractor.report))
            if correcting is not None and correcting.correction_report.actions:
                report["correction"] = correcting.correction_report.model_dump(mode="json")
            if extractor.report.abstained:
                _LOGGER.warning("Proposal abstained: %s", extractor.report.reason)
                return None, report
        if not (result.candidates.entities or result.candidates.relations or result.gaps):
            _LOGGER.info("Proposal produced no candidates")
            return None, {**report, "reason": "No candidates"}
        linked_candidates, link_report, link_targets = _link_candidates(
            session,
            ontology,
            result.candidates,
            source_id=source["id"],
            run_id=result.candidates.run_id,
        )
        if link_report is not None:
            report["linking"] = link_report.model_dump(mode="json")
            report["link_targets"] = link_targets
        staged_id = publisher.stage(
            ValidatedProposal(
                candidates=linked_candidates,
                gaps=result.gaps,
                original=raw,
            )
        )
        _LOGGER.info(
            "Staged proposal %s: entities=%d relations=%d gaps=%d linked=%d ambiguous=%d",
            staged_id[:16],
            len(linked_candidates.entities),
            len(linked_candidates.relations),
            len(result.gaps),
            link_report.linked_count if link_report is not None else 0,
            link_report.ambiguous_count if link_report is not None else 0,
        )
        return staged_id, report


def _auto_approve_and_publish(w: Workbench, staged_id: str, *, source: dict, ontology) -> bool:
    """Record an explicit demo auto-review decision and publish admitted candidates."""
    ledger = staging(w)
    record = ledger.get(staged_id)
    candidates = record["candidates"]
    if not (candidates.entities or candidates.relations):
        return False
    decision = ReviewDecision(
        decision_id=f"review:auto:{uuid4().hex}",
        actor_id=f"{ACTOR} (auto)",
        decided_at=now(),
        status=APPROVED,
        rationale="Auto-approved in Studio fast-iteration mode.",
    )
    ledger.review(staged_id, decision)
    publisher = w.kg.publisher(ontology=ontology, policy=POLICY, staging_path=ledger.path)
    trace = publisher.publish(staged_id, decision=decision, original=source["text"].encode("utf-8"))
    w.store.prepare_reads()
    w.put("receipt", staged_id, {"id": staged_id, **asdict(trace)})
    _LOGGER.info(
        "Auto-approved and published proposal %s: entities=%d relations=%d",
        staged_id[:16],
        len(candidates.entities),
        len(candidates.relations),
    )
    return True


def propose(
    w: Workbench,
    *,
    source_id,
    chunk,
    activation,
    engine,
    provider_id=None,
    consent=False,
    share_context=False,
    auto_approve=False,
) -> dict:
    _require_consented(w, engine, consent, provider_id=provider_id)
    w.require_room("proposal")
    source = w.get("source", source_id)
    subject, raw = w.subject(source, chunk)
    config = models.get(w)
    with w.session(activation) as (session, ontology):
        staged_id, report = _stage_candidates(
            w,
            session,
            ontology,
            source=source,
            chunk=chunk,
            subject=subject,
            raw=raw,
            engine=engine,
            provider_id=provider_id,
            share_context=share_context,
            config=config,
        )
        if staged_id is None:
            return {"id": None, "engine": engine, "report": report}
        w.put("proposal", staged_id, {"id": staged_id, "engine": engine, "report": report})
        if auto_approve:
            _auto_approve_and_publish(w, staged_id, source=source, ontology=ontology)
    return proposal_view(w, staging(w).get(staged_id))


def _stage_one_batch_chunk(
    w: Workbench,
    session,
    ontology,
    *,
    source: dict,
    chunk: int,
    engine: str,
    provider_id: str | None,
    share_context: bool,
    config,
    auto_approve: bool,
) -> dict:
    subject, raw = w.subject(source, chunk)
    try:
        staged_id, report = _stage_candidates(
            w,
            session,
            ontology,
            source=source,
            chunk=chunk,
            subject=subject,
            raw=raw,
            engine=engine,
            provider_id=provider_id,
            share_context=share_context,
            config=config,
        )
    except ValueError as exc:
        # Earlier passages stay durable; report this one honestly.
        return {
            "chunk": chunk,
            "id": None,
            "engine": engine,
            "report": {"reason": str(exc)},
            "failed": True,
        }
    if staged_id is None:
        return {"chunk": chunk, "id": None, "engine": engine, "report": report}
    w.put("proposal", staged_id, {"id": staged_id, "engine": engine, "report": report})
    if auto_approve:
        _auto_approve_and_publish(w, staged_id, source=source, ontology=ontology)
    return proposal_view(w, staging(w).get(staged_id))


def propose_batch(
    w: Workbench,
    *,
    source_id,
    chunks,
    activation,
    engine,
    provider_id=None,
    consent=False,
    share_context=False,
    auto_approve=False,
) -> dict:
    """Stage (and optionally auto-approve & publish) one proposal per chunk.

    When ``auto_approve=False`` (explicit review mode), all chunks are read from
    a single snapshot and nothing is written to the graph until reviewed.

    When ``auto_approve=True`` (demo fast-iteration mode), chunks are processed
    sequentially in reading order, opening a fresh read session for each chunk
    after publishing the previous one so progressive graph context and entity
    linking automatically carry across chapters.
    """
    _require_consented(w, engine, consent, provider_id=provider_id, plural=True)
    if len(set(chunks)) != len(chunks):
        raise ValueError("Choose distinct chunks for the batch run")
    source = w.get("source", source_id)
    for chunk in chunks:
        if not 0 <= chunk < len(source["chunks"]):
            raise ValueError("Choose existing source chunks")
    w.require_room("proposal", needed=len(chunks))
    config = models.get(w)
    results = []
    if auto_approve:
        for chunk in chunks:
            with w.session(activation) as (session, ontology):
                results.append(
                    _stage_one_batch_chunk(
                        w,
                        session,
                        ontology,
                        source=source,
                        chunk=chunk,
                        engine=engine,
                        provider_id=provider_id,
                        share_context=share_context,
                        config=config,
                        auto_approve=True,
                    )
                )
    else:
        with w.session(activation) as (session, ontology):
            for chunk in chunks:
                results.append(
                    _stage_one_batch_chunk(
                        w,
                        session,
                        ontology,
                        source=source,
                        chunk=chunk,
                        engine=engine,
                        provider_id=provider_id,
                        share_context=share_context,
                        config=config,
                        auto_approve=False,
                    )
                )
    return {
        "source_id": source_id,
        "chunks": list(chunks),
        "auto_approved": bool(auto_approve),
        "staged": sum(1 for row in results if row["id"]),
        "published": sum(1 for row in results if row.get("published")),
        "empty": sum(1 for row in results if not row["id"] and not row.get("failed")),
        "failed": sum(1 for row in results if row.get("failed")),
        "results": results,
    }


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
        "subject_span": subject.span,
        "chunk_index": _chunk_index(w, subject),
        "snapshot": candidates.operation.exposure.scope.snapshot,
        "entities": candidates.entities,
        "relations": candidates.relations,
        "gaps": record["gaps"],
        "reviews": record["reviews"],
        "published": any(row["id"] == handle for row in w.rows("receipt")),
    }


def _chunk_index(w, subject) -> int | None:
    """Locate the staged subject inside the captured source's own chunk list."""
    try:
        source = w.get("source", subject.revision.revision_id)
    except Missing:
        return None
    span = subject.span.model_dump(mode="json")
    return next((i for i, row in enumerate(source["chunks"]) if row["span"] == span), None)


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


def select_candidates(w, staged_id, *, entity_keys, relation_keys):
    ledger = staging(w)
    record = ledger.get(staged_id)
    if record["reviews"] and record["reviews"][-1].status == APPROVED:
        raise ValueError("Choose candidates before approval")
    proposed = record["candidates"]
    entities = tuple(e for e in proposed.entities if e.local_key in entity_keys)
    relations = tuple(r for r in proposed.relations if r.local_key in relation_keys)
    if not entities:
        raise ValueError("Keep at least one entity candidate")
    if len(entities) != len(entity_keys) or len(relations) != len(relation_keys):
        raise ValueError("Candidate selections must be unique keys from this proposal")
    if (entities, relations) == (proposed.entities, proposed.relations):
        return proposal_view(w, record)
    selected = ExtractionCandidates(
        operation=proposed.operation,
        run_id=f"selection:{uuid4().hex}",
        entities=entities,
        relations=relations,
    )
    w.require_room("proposal")
    identifier = ledger.stage(selected, record["gaps"])
    if not any(row["id"] == identifier for row in w.rows("proposal")):
        parent = proposal_view(w, record)
        w.put(
            "proposal",
            identifier,
            {
                "id": identifier,
                "engine": parent["engine"],
                "report": {**parent["report"], "selected_from": staged_id},
            },
        )
    return proposal_view(w, ledger.get(identifier))


def update_links(w: Workbench, staged_id: str, *, links: dict[str, str | None]) -> dict:
    """Apply explicit reviewer entity-link overrides to an unapproved proposal."""
    with log_stage("studio.links", staged_id=staged_id):
        ledger = staging(w)
        record = ledger.get(staged_id)
        if record["reviews"] and record["reviews"][-1].status == APPROVED:
            raise ValueError("Update entity links before approval")
        proposed = record["candidates"]
        activation = proposed.operation.profile.ontology_release
        with w.session(activation) as (session, _):
            available = context(session)
            resolved = tuple(
                e for e in available.entities if e.visibility.source_instance == RESOLVED
            )
            link_targets = _link_targets_view(available)
            # Align candidate operation scope with the fresh session if new targets were published.
            updated = apply_link_proposals(
                proposed,
                known_entities=resolved,
                known_evidence=available.evidence,
                overrides=links,
            )
        updated = updated.model_copy(update={"run_id": f"links:{uuid4().hex}"})
        w.require_room("proposal")
        identifier = ledger.stage(updated, record["gaps"])
        parent = proposal_view(w, record)
        parent_report = dict(parent["report"])
        linking = parent_report.get("linking")
        if isinstance(linking, dict) and isinstance(linking.get("proposals"), list):
            target_names = {item["entity_id"]: item["name"] for item in link_targets}
            patched = []
            for item in linking["proposals"]:
                key = item.get("local_key")
                if key in links:
                    chosen = links[key]
                    patched.append(
                        {
                            **item,
                            "status": "linked" if chosen else "new",
                            "target_entity_id": chosen,
                            "confidence": 1.0 if chosen else 0.0,
                            "strategy": "reviewer_override",
                            "rationale": (
                                f"Reviewer linked to {target_names.get(chosen, chosen)}."
                                if chosen
                                else "Reviewer chose to create a new canonical entity."
                            ),
                        }
                    )
                else:
                    patched.append(item)
            parent_report["linking"] = {**linking, "proposals": patched}
        parent_report["link_targets"] = link_targets
        parent_report["links_updated_from"] = staged_id
        w.put(
            "proposal",
            identifier,
            {"id": identifier, "engine": parent["engine"], "report": parent_report},
        )
        _LOGGER.info(
            "Updated entity links for %s -> %s (%d overrides)",
            staged_id[:16],
            identifier[:16],
            len(links),
        )
        return proposal_view(w, ledger.get(identifier))


def publish(w, staged_id) -> dict:
    with log_stage("studio.publish", staged_id=staged_id):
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
        w.store.prepare_reads()
        _LOGGER.info("Published staged proposal %s", staged_id[:16])
        return w.put("receipt", staged_id, {"id": staged_id, **asdict(trace)})


def graph_view(session, ontology) -> dict:
    result = context(session)
    raw_entities = [item for item in result.entities if item.visibility.source_instance == RESOLVED]
    mentions = [
        item
        for item in result.relationships
        if item.visibility.source_instance == RESOLVED and item.predicate_id == "MENTIONS"
    ]
    supports = [
        item
        for item in result.relationships
        if item.visibility.source_instance == RESOLVED and item.predicate_id != "MENTIONS"
    ]
    # Reused entities carry only their latest publication's evidence_ids on the
    # node itself, while per-chapter spans are preserved on MENTIONS edges.
    mention_eids: dict[str, list[str]] = {}
    for edge in mentions:
        bucket = mention_eids.setdefault(edge.target_id, [])
        for eid in edge.evidence_ids:
            if eid not in bucket:
                bucket.append(eid)
    entities = [
        item.model_copy(
            update={
                "evidence_ids": tuple(
                    dict.fromkeys((*item.evidence_ids, *mention_eids.get(item.entity_id, ())))
                )
            }
        )
        for item in raw_entities
    ]
    evidence_ids = {eid for item in [*entities, *supports, *mentions] for eid in item.evidence_ids}
    return {
        "snapshot": session.scope.snapshot,
        "release": ontology.release.version,
        "status": result.status,
        "gaps": result.gaps,
        "classes": [
            {"id": item.class_id, "name": item.name, "definition": item.definition}
            for item in ontology.release.classes
        ],
        "predicates": [
            {"id": item.property_id, "name": item.name, "definition": item.definition}
            for item in ontology.release.properties
        ],
        "entities": entities,
        "supports": supports,
        "evidence": [item for item in result.evidence if item.evidence_id in evidence_ids],
        "structure": approved_structure(result, entities),
        "identity_decisions": [
            item for item in result.entities if item.labels == ("ReviewedSameAs",)
        ],
    }
