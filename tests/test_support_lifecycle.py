"""Repeated observations union supports; withdrawal retires only unsupported facts."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest

from synirmos import KnowledgeBase
from synirmos.core.context import ContextRequest, KnowledgeQuery
from synirmos.core.graph import WriteLimits
from synirmos.core.limits import ReadLimits
from synirmos.enrichment import Enricher
from synirmos.storage import readers
from synirmos.storage.local_supports import SupportStats, WithdrawalStats
from synirmos.workspace import ingest

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


def _anchor():
    """Ingestion times sit in the past; support merges become known at write time."""
    return datetime.now(UTC) - timedelta(days=8)


def _facts(payload, out: Enricher) -> None:
    service = out.entity("Service", key="api", evidence=f"loc:service-{payload}")
    person = out.entity("Person", key="anna", evidence=f"loc:person-{payload}")
    out.relate(person, "WORKS_FOR", service, evidence=f"loc:works-{payload}")


def _ingest(kb, revision_id, *, at, payload=None):
    return kb.ingest(
        payload if payload is not None else revision_id,
        parser=_facts,
        source_instance="repo",
        revision_id=revision_id,
        observed_at=at,
    )


def test_pinned_support_reads_reuse_endpoints_and_keep_isolated_nodes(tmp_path, monkeypatch):
    def facts(payload, out):
        _facts(payload, out)
        out.entity("Service", key="isolated", evidence=f"loc:alone-{payload}")

    pages = []
    original = readers.GestaltScopedReader.read

    def trace(reader, request):
        if request.subject_id == "supports:maintenance":
            pages.append((set(request.query.entity_ids), set(request.query.relationship_ids)))
        return original(reader, request)

    monkeypatch.setattr(readers.GestaltScopedReader, "read", trace)
    at = _anchor()
    with KnowledgeBase.open(tmp_path) as kb:

        def observe(revision):
            return kb.ingest(
                revision, parser=facts, source_instance="repo", revision_id=revision, observed_at=at
            )

        observe("first")
        assert observe("second").supports.supported == 4
        assert len(pages) == 2
        (endpoints, edges), (isolated, empty) = pages
        assert len(edges) == 1 and len(endpoints) == 2
        assert not empty and len(isolated) == 1 and isolated.isdisjoint(endpoints)
        assert observe("second").supports.recorded == 4
        assert pages[:2] == pages[2:]


def _rows(kb, at, *, nodes=(), edges=()):
    with kb._read_at(at, limits=ReadLimits(max_results=512, max_output_bytes=8 << 20)) as reader:
        return reader.read(
            ContextRequest(
                scope=reader.scope,
                subject_id="test:supports",
                query=KnowledgeQuery(entity_ids=tuple(nodes), relationship_ids=tuple(edges)),
            )
        )


def _supports_at(kb, at, identifier):
    result = _rows(kb, at, nodes=(identifier,))
    return [set(record.evidence_ids) for record in result.entities]


def _locators(kb):
    """Map each stored support ID to its locator, which is test-visible evidence."""
    located = {}
    for row in kb.cypher(
        "MATCH (e:Evidence) RETURN e.id AS id, e.evidence_properties AS p"
    ).records:
        located[row["id"]] = row["p"]["locator"]
    return located


def _node_id(kb, label):
    (row,) = kb.cypher(f"MATCH (n:{label}) RETURN n.id AS id").records
    return row["id"]


def _edge_rows(kb):
    return kb.cypher(
        "MATCH (a)-[r:WORKS_FOR]->(b) RETURN r.id AS id, r.prov_evidence_ids AS e, "
        "startNode(r).id AS source_id, endNode(r).id AS target_id"
    ).records


def _located(kb, supports):
    located = _locators(kb)
    return {located[value] for value in supports}


def test_support_merge_uses_one_native_view_and_releases_it_on_failure(tmp_path, monkeypatch):
    opens, closes = [], []
    native_view = readers._native_view

    @contextmanager
    def track(*args, **kwargs):
        with native_view(*args, **kwargs) as (snapshot, view):
            opens.append(view.provenance.commit_horizon)
            try:
                yield snapshot, view
            finally:
                closes.append(view.provenance.commit_horizon)

    monkeypatch.setattr(readers, "_native_view", track)
    now = _anchor()
    with KnowledgeBase.open(tmp_path) as kb:
        _ingest(kb, "rev1", at=now)
        assert opens == closes == []
        sequence = kb.graph._db.temporal.sequence()[0]

        def fail(reader, *args, **kwargs):
            assert reader.scope.snapshot.commit_horizon == sequence
            assert opens == [sequence] and not closes
            raise RuntimeError("support read failed")

        with monkeypatch.context() as patch:
            patch.setattr(ingest, "merge_supports", fail)
            with pytest.raises(RuntimeError, match="support read failed"):
                _ingest(kb, "rev2", at=now + DAY)
        assert opens == closes == [sequence]
        assert kb.graph._db.temporal.sequence()[0] == sequence

        report = _ingest(kb, "rev2", at=now + DAY)
        assert opens == closes == [sequence, sequence]
        assert report.supports == SupportStats(new=0, supported=3, recorded=0)


def test_repeated_fact_keeps_one_row_with_distinct_supports(tmp_path):
    now = _anchor()
    with KnowledgeBase.open(tmp_path) as kb:
        first = _ingest(kb, "rev1", at=now)
        second = _ingest(kb, "rev2", at=now + DAY, payload="other")
        assert (first.entities, first.relationships, first.passages) == (2, 1, 0)
        assert first.supports == SupportStats(new=3, supported=0, recorded=0)
        assert second.supports == SupportStats(new=0, supported=3, recorded=0)
        assert len(kb.cypher("MATCH (n:Service) RETURN n.id").records) == 1
        (edge,) = _edge_rows(kb)
        assert len(edge["e"]) == 2
        service = _node_id(kb, "Service")
        (current,) = _supports_at(kb, datetime.now(UTC), service)
        assert _located(kb, current) == {"loc:service-rev1", "loc:service-other"}
        report = kb.withdraw_observation("repo", "rev1")
        assert report.supports == WithdrawalStats(supports=3, rows_retired=0, rows_reinforced=3)
        assert report.revision_id == "rev1"
        (remaining,) = _supports_at(kb, datetime.now(UTC), service)
        assert _located(kb, remaining) == {"loc:service-other"}


def test_as_of_reads_show_only_the_supports_known_then(tmp_path):
    now = _anchor()
    with KnowledgeBase.open(tmp_path) as kb:
        _ingest(kb, "rev1", at=now)
        _ingest(kb, "rev2", at=now + DAY, payload="other")
        service, person = _node_id(kb, "Service"), _node_id(kb, "Person")
        (early,) = _supports_at(kb, now + 2 * HOUR, service)
        (late,) = _supports_at(kb, datetime.now(UTC), service)
        assert len(early) == 1 and len(late) == 2
        edges = {row["id"]: row["e"] for row in _edge_rows(kb)}
        assert len(edges) == 1
        (edge,) = _rows(kb, now + 2 * HOUR, nodes=(service, person), edges=edges).relationships
        assert len(edge.evidence_ids) == 1


def test_supports_never_leak_into_an_earlier_as_of_view(tmp_path):
    now = _anchor()
    with KnowledgeBase.open(tmp_path) as kb:
        _ingest(kb, "rev1", at=now)
        _ingest(kb, "rev2", at=now, payload="other")
        service = _node_id(kb, "Service")
        assert _supports_at(kb, now - DAY, service) == []
        (before,) = _supports_at(kb, now + 2 * HOUR, service)
        assert len(before) == 1


def test_exact_replay_writes_no_new_version(tmp_path):
    now = _anchor()
    with KnowledgeBase.open(tmp_path) as kb:
        _ingest(kb, "rev1", at=now)
        second = _ingest(kb, "rev2", at=now + DAY, payload="other")
        before = kb.cypher("MATCH (n) RETURN count(n) AS n").records
        replay = _ingest(kb, "rev2", at=now + DAY, payload="other")
        assert replay.supports == SupportStats(new=0, supported=0, recorded=3)
        assert second.supports.supported == 3
        assert kb.cypher("MATCH (n) RETURN count(n) AS n").records == before
        rows = kb.cypher(
            "MATCH (n:Service) RETURN n.prov_version_id AS v, n.prov_evidence_ids AS e"
        ).records
        assert len(rows) == 1 and len(rows[0]["e"]) == 2


def test_payload_change_becomes_a_new_version_and_history_stays_readable(tmp_path):
    now = _anchor()

    def single(locator):
        def build(payload, out: Enricher) -> None:
            out.entity("Service", key="api", evidence=locator, metadata={"owner": locator})

        return build

    with KnowledgeBase.open(tmp_path) as kb:
        kb.ingest(
            "one",
            parser=single("loc:service-one"),
            source_instance="repo",
            revision_id="rev1",
            observed_at=now,
        )
        kb.ingest(
            "two",
            parser=single("loc:service-two"),
            source_instance="repo",
            revision_id="rev2",
            observed_at=now + DAY,
        )
        service = _node_id(kb, "Service")
        (current,) = _supports_at(kb, datetime.now(UTC), service)
        assert _located(kb, current) == {"loc:service-two"}
        (past,) = _supports_at(kb, now + 2 * HOUR, service)
        assert _located(kb, past) == {"loc:service-one"}
        report = kb.withdraw_observation("repo", "rev2")
        assert report.supports == WithdrawalStats(supports=1, rows_retired=1, rows_reinforced=0)
        (past,) = _supports_at(kb, now + 2 * HOUR, service)
        assert _located(kb, past) == {"loc:service-one"}


def test_withdrawal_reinforces_independent_supports_then_retracts(tmp_path):
    now = _anchor()
    with KnowledgeBase.open(tmp_path) as kb:
        _ingest(kb, "rev1", at=now)
        _ingest(kb, "rev2", at=now + DAY, payload="other")
        _ingest(kb, "rev3", at=now + 2 * DAY, payload="third")
        report = kb.withdraw_observation("repo", "rev2")
        assert report.supports == WithdrawalStats(supports=3, rows_retired=0, rows_reinforced=3)
        assert kb.observation("repo", "rev2") is None
        assert kb.withdraw_observation("repo", "rev2") is None
        assert len(_edge_rows(kb)) == 1
        kb.withdraw_observation("repo", "rev1")
        kb.withdraw_observation("repo", "rev3")
        assert _edge_rows(kb) == []
        assert kb.cypher("MATCH (n:Service) RETURN n.id").records == []
        assert kb.cypher("MATCH (e:Evidence) RETURN e.id").records == []
        assert kb.cypher("MATCH (n:EnrichmentObservation) RETURN n.id").records == []
        _ingest(kb, "rev4", at=datetime.now(UTC), payload="fourth")
        service = _node_id(kb, "Service")
        (current,) = _supports_at(kb, datetime.now(UTC), service)
        assert len(current) == 1


def test_over_limit_withdrawal_leaves_nothing_committed(tmp_path, monkeypatch):
    now = _anchor()
    with KnowledgeBase.open(tmp_path) as kb:
        _ingest(kb, "rev1", at=now)
        monkeypatch.setattr(
            "synirmos.workspace.ingest.WriteLimits", lambda: WriteLimits(max_records=5)
        )
        with pytest.raises(ValueError, match="more rows than the local limit"):
            kb.withdraw_observation("repo", "rev1")
        assert kb.observation("repo", "rev1") is not None
        assert len(_edge_rows(kb)) == 1


def test_future_withdrawal_is_refused(tmp_path):
    now = _anchor()
    with KnowledgeBase.open(tmp_path) as kb:
        _ingest(kb, "rev1", at=now)
        with pytest.raises(ValueError, match="from the future"):
            kb.withdraw_observation("repo", "rev1", at=datetime.now(UTC) + timedelta(days=1))


def test_backdated_withdrawal_before_newer_support_is_refused(tmp_path):
    now = _anchor()
    with KnowledgeBase.open(tmp_path) as kb:
        _ingest(kb, "rev1", at=now)
        _ingest(kb, "rev2", at=now + DAY, payload="other")
        with pytest.raises(ValueError, match="backdate a withdrawal"):
            kb.withdraw_observation("repo", "rev1", at=now + HOUR)
        assert len(_edge_rows(kb)) == 1
        assert len(_edge_rows(kb)[0]["e"]) == 2
        assert kb.observation("repo", "rev1") is not None
        assert kb.observation("repo", "rev2") is not None


def test_qualified_multi_edges_and_evidence_budget_check(tmp_path):
    from synirmos.core.contracts import SourceKey
    from synirmos.core.documents import TextDocument
    from synirmos.core.temporal import RevisionTiming, ValidInterval
    from synirmos.parsing.python import enrich_python
    from synirmos.sources.text_document import capture_text

    now = _anchor()
    source = capture_text(
        "def run():\n    import os as x, os as y\n",
        document=TextDocument(key=SourceKey(source_instance="repo", native_key="src/run.py")),
        timing=RevisionTiming(valid=ValidInterval(start=now), observed_at=now, info_horizon=now),
    )
    with KnowledgeBase.open(tmp_path) as kb:
        report = kb.ingest(source, parser=enrich_python)
        assert report.relationships == 4  # OF_FILE + DEFINES + 2 aliased IMPORTS
        aliases = sorted(
            row["alias"]
            for row in kb.cypher("MATCH ()-[r:IMPORTS]->() RETURN r.alias AS alias").records
        )
        assert aliases == ["x", "y"]

        def emit_many(n: int, out: Enricher) -> None:
            for i in range(n):
                out.entity("Item", key=f"k{i}", evidence=f"ev:{i}")

        with pytest.raises(ValueError, match="native write record limit"):
            kb.ingest(
                130, parser=emit_many, source_instance="bulk", revision_id="r", observed_at=now
            )
