"""S6 tests: context-assisted ingestion, conservative linking (#121), feedback safety, and strategy comparison."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from time import perf_counter

import pytest

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import ExtractionCandidates, ExtractionOperation
from synirmos.core.ports.extraction import Extractor
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.parsing.enrichment import Enricher
from synirmos.retrieval.context import estimate_tokens
from synirmos.sources.text_document import capture_text
from synirmos.storage.hybrid import StaleIndexError

T1 = datetime(2025, 2, 1, tzinfo=UTC)
T2 = datetime(2025, 6, 1, tzinfo=UTC)
T3 = datetime(2025, 10, 1, tzinfo=UTC)


def _apollo_ontology() -> Ontology:
    return Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": ["Person", "Project", "Service"],
                "relations": {
                    "LEADS": {"domain": "Person", "range": "Project"},
                    "MAINTAINS": {"domain": "Person", "range": "Project"},
                    "INTRODUCED": {"domain": "Person", "range": "Service"},
                    "UPDATED": {"domain": "Person", "range": "Service"},
                },
            }
        ),
    )


def _note_parser(payload: tuple[str, str], out: Enricher) -> None:
    key, text = payload
    owner = out.entity("Note", key=key, evidence=f"note:{key}", metadata={"key": key})
    out.native_passage(text, owner=owner, locator=f"note:{key}")


def _apollo_extractor(passage, schema, context=None):
    text = passage.text
    entities, relations = [], []
    if "John Smith leads Apollo" in text:
        entities = [
            {"key": "p1", "name": "John Smith", "label": "Person", "quote": "John Smith"},
            {"key": "pr1", "name": "Apollo", "label": "Project", "quote": "Apollo"},
        ]
        relations = [
            {
                "subject": "p1",
                "predicate": "LEADS",
                "object": "pr1",
                "quote": "John Smith leads Apollo",
            }
        ]
    elif "Jane Smith maintains Apollo" in text:
        entities = [
            {"key": "p2", "name": "Jane Smith", "label": "Person", "quote": "Jane Smith"},
            {"key": "pr1", "name": "Apollo", "label": "Project", "quote": "Apollo"},
        ]
        relations = [
            {
                "subject": "p2",
                "predicate": "MAINTAINS",
                "object": "pr1",
                "quote": "Jane Smith maintains Apollo",
            }
        ]
    elif "Hermes Smith leads Hermes" in text:
        entities = [
            {"key": "p3", "name": "Hermes Smith", "label": "Person", "quote": "Hermes Smith"},
            {"key": "pr2", "name": "Hermes", "label": "Project", "quote": "Hermes"},
        ]
        relations = [
            {
                "subject": "p3",
                "predicate": "LEADS",
                "object": "pr2",
                "quote": "Hermes Smith leads Hermes",
            }
        ]
    elif "Future Smith leads Apollo" in text:
        entities = [
            {"key": "pf", "name": "Future Smith", "label": "Person", "quote": "Future Smith"},
            {"key": "pr1", "name": "Apollo", "label": "Project", "quote": "Apollo"},
        ]
        relations = [
            {
                "subject": "pf",
                "predicate": "LEADS",
                "object": "pr1",
                "quote": "Future Smith leads Apollo",
            }
        ]
    elif "Smith introduced the gateway" in text:
        entities = [
            {"key": "m1", "name": "Smith", "label": "Person", "quote": "Smith"},
            {"key": "s1", "name": "gateway", "label": "Service", "quote": "gateway"},
        ]
        relations = [
            {
                "subject": "m1",
                "predicate": "INTRODUCED",
                "object": "s1",
                "quote": "Smith introduced the gateway",
            }
        ]
    elif "Smith updated the gateway" in text:
        entities = [
            {"key": "m2", "name": "Smith", "label": "Person", "quote": "Smith"},
            {"key": "s1", "name": "gateway", "label": "Service", "quote": "gateway"},
        ]
        relations = [
            {
                "subject": "m2",
                "predicate": "UPDATED",
                "object": "s1",
                "quote": "Smith updated the gateway",
            }
        ]
    return {"entities": entities, "relations": relations}


def test_smith_apollo_candidate_linking_ambiguity_and_exact_id_reuse(tmp_path):
    """Coordinate #121: eligible candidate with features, ambiguity with 2nd Smith, no auto-merge."""
    ontology = _apollo_ontology()
    embedder = HashEmbeddings(dimension=32)
    root = tmp_path / "kb"
    seen_contexts: list[dict] = []

    def recording_extractor(passage, schema, context=None):
        if context is not None:
            seen_contexts.append(context)
        return _apollo_extractor(passage, schema, context)

    # Default context is 'structural' per S6A.
    assert Pipeline().context == "structural"

    with KnowledgeBase.open(root, ontology=ontology, embeddings=embedder) as kb:
        # 1. Empty first batch with context="hybrid" succeeds cleanly with effective_context="empty".
        r1 = kb.ingest(
            ("n1", "John Smith leads Apollo."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="r1",
            observed_at=T1,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=recording_extractor,
                context="hybrid",
                context_filters={"project": "Apollo"},
            ),
        )
        assert r1.effective_context == "empty"
        assert "prior-context-empty-store" in r1.diagnostics

        # 2. Missing index on non-empty store fails closed under default on_missing_index='error',
        #    and explicitly degrades under on_missing_index='degrade'.
        with pytest.raises(StaleIndexError):
            kb.ingest(
                ("n2-err", "Smith introduced the gateway."),
                parser=_note_parser,
                source_instance="notes",
                revision_id="r2-err",
                observed_at=T2,
                metadata={"project": "Apollo"},
                pipeline=Pipeline(
                    extractor=recording_extractor,
                    context="hybrid",
                    context_filters={"project": "Apollo"},
                ),
            )

        degraded = kb.ingest(
            ("n2-deg", "Smith introduced the gateway."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="r2-deg",
            observed_at=T2,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=recording_extractor,
                context="hybrid",
                context_filters={"project": "Apollo"},
                on_missing_index="degrade",
            ),
        )
        assert degraded.effective_context == "graph"
        assert "prior-context-index-missing" in degraded.diagnostics
        smith_sug = next(s for s in degraded.link_candidates if s.mention_name == "Smith")
        assert smith_sug.status == "candidate"
        assert smith_sug.candidates[0].name == "John Smith"
        assert "surname_token_match" in smith_sug.candidates[0].features
        assert "shared_project:Apollo" in smith_sug.candidates[0].features

        # No implicit physical merge: 'Smith' and 'John Smith' remain distinct proposed Person nodes!
        people = kb.cypher("MATCH (p:Person) RETURN p.name AS name").records
        assert {"John Smith", "Smith"}.issubset({row["name"] for row in people})

        # 3. Sync index -> hybrid prior context supplies separate source/prior fields + prior passages!
        kb.sync_index()
        seen_contexts.clear()
        hyb = kb.ingest(
            ("n2-hyb", "Smith updated the gateway."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="r2-hyb",
            observed_at=T2,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=recording_extractor,
                context="hybrid",
                context_filters={"project": "Apollo"},
            ),
        )
        assert hyb.effective_context == "hybrid"
        assert hyb.exposure_fingerprint is not None
        assert len(seen_contexts) == 1
        assert "source" in seen_contexts[0] and "prior" in seen_contexts[0]
        assert any(
            "John Smith leads Apollo" in p["text"] for p in seen_contexts[0]["prior"]["passages"]
        )

        # 4. Second Smith ('Jane Smith' in Apollo) in a workspace with two Smiths -> preserves ambiguity!
    with KnowledgeBase.open(tmp_path / "ambig_kb", ontology=ontology, embeddings=embedder) as kb2:
        kb2.ingest(
            ("n1", "John Smith leads Apollo."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="r1",
            observed_at=T1,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(extractor=_apollo_extractor, context="structural"),
        )
        kb2.ingest(
            ("n3", "Jane Smith maintains Apollo."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="r3",
            observed_at=T2,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(extractor=_apollo_extractor, context="structural"),
        )
        ambig = kb2.ingest(
            ("n4", "Smith updated the gateway."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="r4",
            observed_at=T3,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=_apollo_extractor,
                context="graph",
                context_filters={"project": "Apollo"},
            ),
        )
        ambig_sug = next(s for s in ambig.link_candidates if s.mention_name == "Smith")
        assert ambig_sug.status == "ambiguous"
        assert {"John Smith", "Jane Smith"}.issubset({c.name for c in ambig_sug.candidates})

        # 5. Exact source/entity ID supports deterministic reuse (unlike name alone)!
        john_id = next(c.entity_id for c in ambig_sug.candidates if c.name == "John Smith")

        def exact_id_extractor(passage, schema, context=None):
            return {
                "entities": [
                    {
                        "key": "m-exact",
                        "name": "John Smith",
                        "label": "Person",
                        "quote": "Smith",
                        "reuse_entity_id": john_id,
                    },
                    {"key": "s-exact", "name": "gateway", "label": "Service", "quote": "gateway"},
                ],
                "relations": [
                    {
                        "subject": "m-exact",
                        "predicate": "INTRODUCED",
                        "object": "s-exact",
                        "quote": "Smith introduced the gateway",
                    }
                ],
            }

        reused = kb2.ingest(
            ("n5", "Smith introduced the gateway."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="r5",
            observed_at=T3,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=exact_id_extractor,
                context="graph",
                context_filters={"project": "Apollo"},
            ),
        )
        exact_sug = next(s for s in reused.link_candidates if s.mention_key == "m-exact")
        assert exact_sug.status == "reused_exact_id"
        assert exact_sug.candidates[0].entity_id == john_id
        assert "exact_entity_id" in exact_sug.candidates[0].features
        # Deterministic reuse added a new support to the existing John Smith entity!
        assert reused.supports.supported >= 1


def test_feedback_safety_excludes_future_withdrawn_and_out_of_scope_and_invalidates_exposure(
    tmp_path,
):
    ontology = _apollo_ontology()
    embedder = HashEmbeddings(dimension=32)
    root = tmp_path / "safety"

    with KnowledgeBase.open(root, ontology=ontology, embeddings=embedder) as kb:
        # In-scope Apollo entity at T1
        kb.ingest(
            ("apollo-1", "John Smith leads Apollo."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="a1",
            observed_at=T1,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(extractor=_apollo_extractor, context="structural"),
        )
        # Out-of-scope Hermes entity at T1
        kb.ingest(
            ("hermes-1", "Hermes Smith leads Hermes."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="h1",
            observed_at=T1,
            metadata={"project": "Hermes"},
            pipeline=Pipeline(extractor=_apollo_extractor, context="structural"),
        )
        # Future Apollo entity at T3 (must NOT leak into a T2 observation!)
        kb.ingest(
            ("future-1", "Future Smith leads Apollo."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="f1",
            observed_at=T3,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(extractor=_apollo_extractor, context="structural"),
        )
        kb.sync_index()

        # Run at T2 with filters={'project': 'Apollo'} in BOTH hybrid and graph modes:
        for strategy in ("hybrid", "graph"):
            rep = kb.ingest(
                (f"t2-{strategy}", "Smith introduced the gateway."),
                parser=_note_parser,
                source_instance="notes",
                revision_id=f"t2-{strategy}",
                observed_at=T2,
                metadata={"project": "Apollo"},
                pipeline=Pipeline(
                    extractor=_apollo_extractor,
                    context=strategy,
                    context_filters={"project": "Apollo"},
                ),
            )
            sug = next(s for s in rep.link_candidates if s.mention_name == "Smith")
            cand_names = {c.name for c in sug.candidates}
            assert "John Smith" in cand_names
            assert "Hermes Smith" not in cand_names  # out-of-scope excluded!
            assert "Future Smith" not in cand_names  # future record excluded!

        fp_before_withdraw = rep.exposure_fingerprint

        # Withdraw John Smith's observation -> subsequent re-run invalidates exposure fingerprint
        # and drops John Smith as a candidate!
        kb.withdraw_observation("notes", "a1")
        after = kb.ingest(
            ("after-withdraw", "Smith updated the gateway."),
            parser=_note_parser,
            source_instance="notes",
            revision_id="aw1",
            observed_at=datetime.now(UTC),
            metadata={"project": "Apollo"},
            pipeline=Pipeline(
                extractor=_apollo_extractor,
                context="graph",
                context_filters={"project": "Apollo"},
            ),
        )
        assert after.exposure_fingerprint != fp_before_withdraw
        sug_after = next(s for s in after.link_candidates if s.mention_name == "Smith")
        assert all(c.name != "John Smith" for c in sug_after.candidates)


def test_extractor_port_receives_grounded_exposure_set_for_jere(tmp_path):
    """Verify neutral Extractor ports (e.g. JereExtractor) receive real ExposureParsingContext."""
    ontology = _apollo_ontology()
    root = tmp_path / "port_kb"
    captured_exposures: list[tuple[int, int, str]] = []

    class RecordingPortExtractor(Extractor):
        def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
            captured_exposures.append(
                (
                    len(operation.exposure.contexts),
                    len(operation.exposure.entity_ids),
                    operation.exposure.fingerprint,
                )
            )
            return ExtractionCandidates(
                operation=operation,
                run_id=run_id,
                entities=(),
                relations=(),
            )

    doc1 = capture_text(
        "John Smith leads Apollo.",
        document=TextDocument(key=SourceKey(source_instance="docs", native_key="d1.txt")),
        timing=RevisionTiming(valid=ValidInterval(start=T1), observed_at=T1, info_horizon=T1),
    )
    doc2 = capture_text(
        "Smith introduced the gateway.",
        document=TextDocument(key=SourceKey(source_instance="docs", native_key="d2.txt")),
        timing=RevisionTiming(valid=ValidInterval(start=T2), observed_at=T2, info_horizon=T2),
    )

    def plain_parser(src, out: Enricher) -> None:
        owner = out.entity(
            "Note", key=src.revision.document.key.native_key, evidence=src.revision.content.digest
        )
        from synirmos.core.documents import SourceSpan

        out.passage(
            SourceSpan(
                revision_id=src.revision.revision_id,
                content=src.revision.content,
                start=0,
                end=len(src.data),
            ),
            owner=owner,
        )

    with KnowledgeBase.open(root, ontology=ontology) as kb:
        kb.ingest(doc1, parser=plain_parser, pipeline=Pipeline(extractor=_apollo_extractor))
        kb.ingest(
            doc2,
            parser=plain_parser,
            pipeline=Pipeline(extractor=RecordingPortExtractor(), context="graph"),
        )
        assert len(captured_exposures) == 1
        assert captured_exposures[0][0] == 1  # 1 verified ContextExposure receipt
        assert captured_exposures[0][1] >= 1  # includes John Smith (and neighbor Apollo)
        assert captured_exposures[0][2].startswith("sha256:")


def test_strategy_comparison_stable_replay_and_batch_order_effects(tmp_path):
    """Compare none, structural, graph, hybrid strategies + verify stable replay and batch order."""
    ontology = _apollo_ontology()
    embedder = HashEmbeddings(dimension=32)
    metrics: dict[str, dict] = {}

    for strategy in ("none", "structural", "graph", "hybrid"):
        kb_root = tmp_path / f"strat_{strategy}"
        calls = 0
        ctx_tokens = 0

        def measured_extractor(passage, schema, context=None):
            nonlocal calls, ctx_tokens
            calls += 1
            if context is not None:
                ctx_tokens += estimate_tokens(json.dumps(context, sort_keys=True))
            return _apollo_extractor(passage, schema, context)

        with KnowledgeBase.open(kb_root, ontology=ontology, embeddings=embedder) as kb:
            kb.ingest(
                ("b1", "John Smith leads Apollo."),
                parser=_note_parser,
                source_instance="bench",
                revision_id="b1",
                observed_at=T1,
                metadata={"project": "Apollo"},
                pipeline=Pipeline(extractor=_apollo_extractor, context="structural"),
            )
            if strategy == "hybrid":
                kb.sync_index()
            started = perf_counter()
            report = kb.ingest(
                ("b2", "Smith introduced the gateway."),
                parser=_note_parser,
                source_instance="bench",
                revision_id="b2",
                observed_at=T2,
                metadata={"project": "Apollo"},
                pipeline=Pipeline(
                    extractor=measured_extractor,
                    context=strategy,
                    context_filters={"project": "Apollo"},
                ),
            )
            elapsed_ms = (perf_counter() - started) * 1000.0
            resolved_smith = any(
                s.mention_name == "Smith"
                and s.status == "candidate"
                and s.candidates[0].name == "John Smith"
                for s in report.link_candidates
            )
            metrics[strategy] = {
                "resolved_smith": resolved_smith,
                "relations": report.relationships,
                "calls": calls,
                "context_tokens": ctx_tokens,
                "latency_ms": elapsed_ms,
            }

            # Stable batch replay: re-ingesting identical b2 produces 0 new entities/edges!
            if strategy == "graph":
                replay = kb.ingest(
                    ("b2", "Smith introduced the gateway."),
                    parser=_note_parser,
                    source_instance="bench",
                    revision_id="b2",
                    observed_at=T2,
                    metadata={"project": "Apollo"},
                    pipeline=Pipeline(
                        extractor=measured_extractor,
                        context="graph",
                        context_filters={"project": "Apollo"},
                    ),
                )
                assert replay.supports.new == 0
                assert replay.supports.recorded >= 1

    # Independent & structural cannot resolve cross-document 'Smith'; graph & hybrid DO!
    assert metrics["none"]["resolved_smith"] is False
    assert metrics["structural"]["resolved_smith"] is False
    assert metrics["graph"]["resolved_smith"] is True
    assert metrics["hybrid"]["resolved_smith"] is True
    assert metrics["none"]["context_tokens"] == 0
    assert metrics["hybrid"]["context_tokens"] > metrics["structural"]["context_tokens"]

    # Batch-order effect: ingesting b2 FIRST into an empty workspace yields effective_context='empty'
    # and no prior candidate for 'Smith'.
    with KnowledgeBase.open(
        tmp_path / "reverse_order", ontology=ontology, embeddings=embedder
    ) as kb:
        first = kb.ingest(
            ("b2", "Smith introduced the gateway."),
            parser=_note_parser,
            source_instance="bench",
            revision_id="b2",
            observed_at=T1,
            metadata={"project": "Apollo"},
            pipeline=Pipeline(extractor=_apollo_extractor, context="graph"),
        )
        assert first.effective_context == "empty"
        assert all(s.status == "new" and s.candidates == () for s in first.link_candidates)
