"""Tests for S5 opt-in two-pass corpus ingestion and cross-document linking (#270)."""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from threading import Event, Thread

import pytest

from synirmos import (
    CorpusLinkingError,
    CorpusLinkSuggestion,
    CorpusManifest,
    IngestCancelledError,
    KnowledgeBase,
    Ontology,
    Pipeline,
    ProgressUpdate,
)
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.embeddings.hash import HashEmbeddings
from synirmos.sources.text_document import capture_bytes

pytest.importorskip("lancedb")

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
SOURCE_ID = "repo:github.com/example/s5-corpus"


def _doc(
    path: str,
    body: str,
    *,
    at: datetime = T0,
    source_instance: str = SOURCE_ID,
    native_revision: str = "a" * 40,
):
    return capture_bytes(
        body.encode("utf-8"),
        document=TextDocument(key=SourceKey(source_instance=source_instance, native_key=path)),
        media_type="text/markdown",
        native_revision=native_revision,
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )


def _corpus_ontology() -> Ontology:
    return Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": ["Person", "Project", "Service"],
                "relations": {
                    "LEADS": {"domain": "Person", "range": "Project"},
                    "WORKS_ON": {"domain": "Person", "range": "Project"},
                    "OWNS": {"domain": "Person", "range": "Service"},
                },
            }
        ),
    )


def _rule_extractor(passage, schema, context=None) -> dict:
    """Deterministic, thread-safe extractor covering aliases, homonyms, classes, and source_ids."""
    text = passage.text if hasattr(passage, "text") else str(passage)
    entities = []
    relations = []
    idx = 0

    def add_ent(label: str, name: str, *, source_id: str | None = None, aliases=()):
        nonlocal idx
        idx += 1
        key = f"e{idx}"
        entry: dict = {"key": key, "label": label, "name": name, "quote": name}
        if source_id is not None:
            entry["source_id"] = source_id
        if aliases:
            entry["attributes"] = {"aliases": list(aliases)}
        entities.append(entry)
        return key

    # People (check longer names first so substrings don't double-fire)
    person_key = None
    for full_name, sid in (
        ("Alex Kim", None),
        ("Alex Jordan", None),
        ("A. Kim", None),
        ("Priya Nair", "emp:priya-42"),
        ("Dana Unique", None),
        ("Alex", None),
    ):
        if full_name in text:
            person_key = add_ent("Person", full_name, source_id=sid)
            break

    # Projects vs Services (class incompatibility check)
    proj_key = None
    for proj in ("Apollo", "Hermes"):
        if f"Service {proj}" in text:
            svc_key = add_ent("Service", proj)
            if person_key:
                relations.append(
                    {"subject": person_key, "predicate": "OWNS", "object": svc_key, "quote": proj}
                )
        elif proj in text:
            proj_key = add_ent("Project", proj)
            if person_key:
                pred = "LEADS" if "leads" in text else "WORKS_ON"
                relations.append(
                    {"subject": person_key, "predicate": pred, "object": proj_key, "quote": proj}
                )
    return {"entities": entities, "relations": relations}


def _assert_write_lock_not_held(kb: KnowledgeBase) -> None:
    acquired = False

    def _probe() -> None:
        nonlocal acquired
        if kb._write_lock.acquire(blocking=False):
            acquired = True
            kb._write_lock.release()

    t = Thread(target=_probe)
    t.start()
    t.join(timeout=5.0)
    assert acquired, "Callback was invoked while KnowledgeBase._write_lock was held!"


def test_s5a_preflight_rejects_incompatible_modes_before_consuming_inputs(tmp_path):
    pulled = 0

    def _one_shot():
        nonlocal pulled
        pulled += 1
        yield _doc("a.md", "# A\n\nAlex leads Apollo.\n")

    onto = _corpus_ontology()
    emb = HashEmbeddings(dimension=32)

    with KnowledgeBase.open(tmp_path / "kb", ontology=onto, embeddings=emb) as kb:
        # Invalid strategy name
        with pytest.raises(ValueError, match="strategy must be"):
            kb.ingest_many(_one_shot(), strategy="unknown")  # type: ignore[arg-type]
        assert pulled == 0

        # Incompatible graph/hybrid context rejected before consuming sources or writing
        for bad_ctx in ("graph", "hybrid"):
            with pytest.raises(ValueError, match="does not support pipeline context"):
                kb.ingest_many(
                    _one_shot(),
                    pipeline=Pipeline(extractor=_rule_extractor, context=bad_ctx),  # type: ignore[arg-type]
                    strategy="corpus",
                )
            assert pulled == 0

        assert kb.cypher("MATCH (n) RETURN count(n) AS n").records == [{"n": 0}]

    # Missing embeddings rejected before consuming sources
    with KnowledgeBase.open(tmp_path / "kb_no_emb", ontology=onto) as kb_no_emb:
        with pytest.raises(ValueError, match="embeddings"):
            kb_no_emb.ingest_many(
                _one_shot(),
                pipeline=Pipeline(extractor=_rule_extractor, context="structural"),
                strategy="corpus",
            )
        assert pulled == 0


def test_s5a_homonyms_survive_mapping_and_exact_identity_stays_idempotent(tmp_path):
    """Differently sourced homonyms stay distinct in corpus mode; exact replays & source_id stay idempotent."""
    doc_a = _doc("a.md", "# A\n\nAlex leads Apollo.\n", at=T0)
    doc_c = _doc("c.md", "# C\n\nAlex works on Hermes.\n", at=T0 + timedelta(minutes=5))
    doc_p1 = _doc("p1.md", "# P1\n\nPriya Nair leads Apollo.\n", at=T0 + timedelta(minutes=10))
    doc_p2 = _doc("p2.md", "# P2\n\nPriya Nair works on Hermes.\n", at=T0 + timedelta(minutes=15))

    pipeline = Pipeline(extractor=_rule_extractor, context="structural")
    with KnowledgeBase.open(
        tmp_path / "kb", ontology=_corpus_ontology(), embeddings=HashEmbeddings(dimension=32)
    ) as kb:
        rep = kb.ingest_many(
            [doc_a, doc_c, doc_p1, doc_p2],
            pipeline=pipeline,
            strategy="corpus",
        )
        assert rep.strategy == "corpus"
        assert rep.observations == 4
        assert rep.corpus_manifest is not None
        assert len(rep.corpus_manifest.observations) == 4
        # Manifest round-trips cleanly through JSON
        roundtripped = CorpusManifest.from_dict(
            json.loads(json.dumps(rep.corpus_manifest.to_dict()))
        )
        assert roundtripped == rep.corpus_manifest

        # Both "Alex" mentions survived as distinct Person nodes despite identical source_instance/label/name!
        alex_rows = kb.cypher("MATCH (p:Person {name: 'Alex'}) RETURN p.id AS id").records
        assert len(alex_rows) == 2
        assert alex_rows[0]["id"] != alex_rows[1]["id"]

        # Exact-identity source_id ("emp:priya-42") still merged deterministically via support unioning
        priya_rows = kb.cypher("MATCH (p:Person {name: 'Priya Nair'}) RETURN p.id AS id").records
        assert len(priya_rows) == 1

        # Replaying doc_a is idempotent (no third Alex node created!)
        replay = kb.ingest_many([doc_a], pipeline=pipeline, strategy="corpus")
        assert replay.supports.recorded > 0
        alex_after = kb.cypher("MATCH (p:Person {name: 'Alex'}) RETURN p.id AS id").records
        assert len(alex_after) == 2


def test_s5b_alex_apollo_candidate_ambiguity_isolation_and_temporal_visibility(tmp_path):
    """Canonical A/B/C example: proposes B for A with evidence, preserves ambiguity, zero temporal/workspace leak."""
    onto = _corpus_ontology()
    emb = HashEmbeddings(dimension=32)
    pipeline = Pipeline(extractor=_rule_extractor, context="structural")

    doc_pre = _doc("pre.md", "# Pre\n\nAlex Kim works on Apollo.\n", at=T0 - timedelta(hours=1))
    doc_a = _doc("a.md", "# A\n\nAlex leads Apollo.\n", at=T0)
    doc_b = _doc("b.md", "# B\n\nAlex Kim works on Apollo.\n", at=T0 + timedelta(hours=1))
    doc_c = _doc("c.md", "# C\n\nAlex Jordan works on Hermes.\n", at=T0 + timedelta(hours=2))

    sink_items: list[CorpusLinkSuggestion] = []
    progress_events: list[ProgressUpdate] = []

    with KnowledgeBase.open(tmp_path / "kb", ontology=onto, embeddings=emb) as kb:
        # Pre-existing workspace document outside this corpus run
        kb.ingest_many([doc_pre], pipeline=pipeline, strategy="incremental")
        pre_alex_ids = {
            r["id"]
            for r in kb.cypher("MATCH (p:Person {name: 'Alex Kim'}) RETURN p.id AS id").records
        }
        assert len(pre_alex_ids) == 1

        report = kb.ingest_many(
            [doc_a, doc_b, doc_c],
            pipeline=pipeline,
            strategy="corpus",
            metadata={"project": "Apollo"},
            corpus_sink=sink_items.append,
            on_progress=lambda u: (_assert_write_lock_not_held(kb), progress_events.append(u)),
        )
        assert report.corpus_links is not None
        links = report.corpus_links
        assert links.failed == 0
        assert links.subjects_evaluated == links.subjects_total
        assert len(sink_items) == len(links.suggestions)
        assert isinstance(json.dumps(links.to_dict()), str)

        # Find suggestion for A's "Alex"
        sug_a = next(
            s
            for s in links.suggestions
            if s.subject_source_key == "a.md" and s.subject_name == "Alex"
        )
        assert sug_a.subject_evidence_ids
        assert sug_a.candidates, "Expected cross-document candidate for A's Alex"
        # Pre-existing workspace entity MUST NOT appear in corpus candidates
        assert not (pre_alex_ids & {c.entity_id for c in sug_a.candidates})
        # Top candidate is B's "Alex Kim" with Apollo co-occurrence feature and B's evidence
        top = sug_a.candidates[0]
        assert top.name == "Alex Kim"
        assert top.source_key == "b.md"
        assert top.evidence_ids
        assert any("co_occurs_with:Apollo" in f for f in top.features)

        # Suggestion-only: zero automatic merges (A, B, C, and Pre are all distinct Person nodes)
        all_people = kb.cypher("MATCH (p:Person) RETURN p.id AS id, p.name AS name").records
        assert len(all_people) == 4

        # Zero temporal leakage: at A's capture time, B's "Alex Kim" (t=T0+1h) is NOT visible!
        ctx_at_a = kb.retrieve("Alex Kim", mode="graph", as_of=T0)
        assert not any(e.name == "Alex Kim" and e.id == top.entity_id for e in ctx_at_a.entities)

        # Progress events included pass-two link_corpus phases
        link_phases = [e.phase for e in progress_events if e.operation == "link_corpus"]
        assert link_phases[0] == "started"
        assert "linking" in link_phases
        assert link_phases[-1] == "completed"

    # Ambiguity case: two indistinguishable "Alex" homonyms in separate docs without distinguishing project
    amb_a = _doc("amb_a.md", "# A\n\nAlex leads Apollo.\n", at=T0)
    amb_b = _doc("amb_b.md", "# B\n\nAlex works on Hermes.\n", at=T0 + timedelta(minutes=1))
    amb_c = _doc("amb_c.md", "# C\n\nAlex works on Hermes.\n", at=T0 + timedelta(minutes=2))
    with KnowledgeBase.open(tmp_path / "kb_amb", ontology=onto, embeddings=emb) as kb_amb:
        rep_amb = kb_amb.ingest_many([amb_a, amb_b, amb_c], pipeline=pipeline, strategy="corpus")
        assert rep_amb.corpus_links is not None
        sug_amb_a = next(
            s
            for s in rep_amb.corpus_links.suggestions
            if s.subject_source_key == "amb_a.md" and s.subject_name == "Alex"
        )
        assert sug_amb_a.status == "ambiguous"
        assert len(sug_amb_a.candidates) == 2


def test_s5b_self_hits_do_not_crowd_out_cross_document_matches(tmp_path):
    """Many same-document mentions must not crowd genuine cross-document matches out of top-k."""
    sections = "\n\n".join(f"# Sec {i}\n\nAlex leads Apollo in section {i}." for i in range(12))
    doc_heavy = _doc("heavy.md", sections, at=T0)
    doc_other = _doc(
        "other.md", "# Other\n\nAlex Kim works on Apollo.\n", at=T0 + timedelta(minutes=5)
    )

    with KnowledgeBase.open(
        tmp_path / "kb", ontology=_corpus_ontology(), embeddings=HashEmbeddings(dimension=32)
    ) as kb:
        rep = kb.ingest_many(
            [doc_heavy, doc_other],
            pipeline=Pipeline(extractor=_rule_extractor, context="structural"),
            strategy="corpus",
            corpus_top_k=2,
        )
        assert rep.corpus_links is not None
        heavy_alex = [
            s
            for s in rep.corpus_links.suggestions
            if s.subject_source_key == "heavy.md" and s.subject_name == "Alex"
        ]
        assert len(heavy_alex) == 12
        # Every heavy.md Alex mention finds other.md's Alex Kim despite 11 same-doc Alex siblings
        for sug in heavy_alex:
            assert any(c.source_key == "other.md" and c.name == "Alex Kim" for c in sug.candidates)
            assert all(c.source_key != "heavy.md" for c in sug.candidates)


def test_s5b_failure_recovery_retry_without_reextraction_and_drift_guard(tmp_path):
    """Pass-one failure skips pass-two; index failure returns manifest for zero-reextract retry; drift fails closed."""
    onto = _corpus_ontology()
    doc_a = _doc("a.md", "# A\n\nAlex leads Apollo.\n", at=T0)
    doc_b = _doc("b.md", "# B\n\nAlex Kim works on Apollo.\n", at=T0 + timedelta(minutes=5))

    # 1. Pass-one failure retains prefix and does NOT run index sync or corpus linking
    def _fail_on_b(passage, schema, context=None):
        text = passage.text if hasattr(passage, "text") else str(passage)
        if "Alex Kim" in text:
            raise RuntimeError("pass-one boom")
        return _rule_extractor(passage, schema, context)

    with KnowledgeBase.open(
        tmp_path / "kb_p1_fail", ontology=onto, embeddings=HashEmbeddings(dimension=32)
    ) as kb1:
        with pytest.raises(RuntimeError, match="pass-one boom"):
            kb1.ingest_many(
                [doc_a, doc_b],
                pipeline=Pipeline(extractor=_fail_on_b, context="structural"),
                strategy="corpus",
            )
        assert kb1.observation(SOURCE_ID, doc_a.revision.revision_id) is not None
        assert kb1.index_ready is False  # Index barrier never ran on partial pass-one!

    # 2. Index failure exposes manifest; retrying kb.link_corpus(manifest) performs ZERO re-extraction
    extract_calls = 0

    def _counting_extractor(passage, schema, context=None):
        nonlocal extract_calls
        extract_calls += 1
        return _rule_extractor(passage, schema, context)

    class _FlakyEmbedder:
        def __init__(self) -> None:
            self.fail = True
            self._inner = HashEmbeddings(dimension=32)

        def embed_documents(self, texts):
            if self.fail:
                raise RuntimeError("transient embedding outage")
            return self._inner.embed_documents(texts)

        def embed_query(self, text):
            return self._inner.embed_query(text)

    flaky = _FlakyEmbedder()
    with KnowledgeBase.open(tmp_path / "kb_retry", ontology=onto, embeddings=flaky) as kb2:
        with pytest.raises(CorpusLinkingError) as exc_info:
            kb2.ingest_many(
                [doc_a, doc_b],
                pipeline=Pipeline(extractor=_counting_extractor, context="structural"),
                strategy="corpus",
            )
        err = exc_info.value
        assert err.phase == "indexing"
        assert err.observations_committed is True
        assert err.resolution_complete is False
        calls_after_pass1 = extract_calls
        assert calls_after_pass1 == 2

        # Restore embedder and retry ONLY pass-two via kb.link_corpus(err.manifest)
        flaky.fail = False
        retried = kb2.link_corpus(err.manifest)
        assert extract_calls == calls_after_pass1  # ZERO re-extraction!
        assert retried.matched >= 1

        # Cancellation before pass-two raises IngestCancelledError cleanly
        cancel = Event()
        cancel.set()
        with pytest.raises(IngestCancelledError):
            kb2.link_corpus(err.manifest, cancel_event=cancel)

        # Concurrent drift: writing a new observation causes link_corpus to fail closed
        kb2.ingest_text("Concurrent edit.", key="drift")
        with pytest.raises(CorpusLinkingError, match="drifted"):
            kb2.link_corpus(err.manifest)


def test_s5c_order_invariance_and_worker_scaling_across_labeled_corpus(tmp_path):
    """Original, reversed, and shuffled orders with workers=1 and workers=2 yield identical normalized link decisions."""
    corpus = [
        _doc("a.md", "# A\n\nAlex leads Apollo.\n", at=T0),
        _doc("b.md", "# B\n\nAlex Kim works on Apollo.\n", at=T0 + timedelta(minutes=1)),
        _doc("c.md", "# C\n\nA. Kim works on Apollo.\n", at=T0 + timedelta(minutes=2)),
        _doc("d.md", "# D\n\nAlex Jordan works on Hermes.\n", at=T0 + timedelta(minutes=3)),
        # Class incompatibility: Service Apollo vs Project Apollo
        _doc("e.md", "# E\n\nDana Unique owns Service Apollo.\n", at=T0 + timedelta(minutes=4)),
        # Backdated record (earlier timestamp, later in stream)
        _doc("f.md", "# F\n\nPriya Nair leads Apollo.\n", at=T0 - timedelta(days=1)),
    ]

    shuffled = list(corpus)
    random.Random(42).shuffle(shuffled)
    arms = [
        ("orig_w1", corpus, 1),
        ("rev_w1", list(reversed(corpus)), 1),
        ("shuf_w2", shuffled, 2),
    ]

    normalized_by_arm = {}
    for label, docs, workers in arms:
        with KnowledgeBase.open(
            tmp_path / label,
            ontology=_corpus_ontology(),
            embeddings=HashEmbeddings(dimension=32),
        ) as kb:
            rep = kb.ingest_many(
                docs,
                pipeline=Pipeline(extractor=_rule_extractor, context="structural"),
                strategy="corpus",
                workers=workers,
                parallel_callbacks=workers > 1,
            )
            assert rep.corpus_links is not None
            normalized = sorted(
                (
                    s.subject_source_key,
                    s.subject_name,
                    s.subject_class,
                    s.status,
                    tuple((c.source_key, c.name, c.score) for c in s.candidates),
                )
                for s in rep.corpus_links.suggestions
            )
            normalized_by_arm[label] = normalized

    assert normalized_by_arm["orig_w1"] == normalized_by_arm["rev_w1"]
    assert normalized_by_arm["orig_w1"] == normalized_by_arm["shuf_w2"]
    # Incompatible class check: Service Apollo never links to Project Apollo
    svc_apollo = [
        row for row in normalized_by_arm["orig_w1"] if row[0] == "e.md" and row[1] == "Apollo"
    ]
    assert svc_apollo and svc_apollo[0][3] == "new" and svc_apollo[0][4] == ()
    # No-match check: Dana Unique stays unresolved ("new")
    dana = [row for row in normalized_by_arm["orig_w1"] if row[1] == "Dana Unique"]
    assert dana and dana[0][3] == "new"
