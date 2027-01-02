from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from synirmos import KnowledgeBase
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.graph import WriteLimits
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.enrichment import parse_enriched
from synirmos.parsing.python import enrich_python
from synirmos.parsing.structural import enrich_paths
from synirmos.sources.text_document import capture_text
from synirmos.storage.backends.gestaltdb_writes import WriteConflictError
from synirmos.storage.local_supports import SupportStats

AT = datetime(2026, 1, 1, tzinfo=UTC)


def test_one_observation_with_small_commits_replays_with_different_grouping(tmp_path):
    paths = ["docs/guide.md", "docs/reference.md"]
    parsed = parse_enriched(paths, enrich_paths, source_instance="repo", revision_id="wide")
    with KnowledgeBase.open(tmp_path) as kb:
        report = kb.ingest(parsed, observed_at=AT, batch_limits=WriteLimits(max_records=1))
        commits = list(kb._graph._db.temporal.iter_temporal_commits())
        assert len(commits) > 1 and all(len(commit.versions) == 1 for commit in commits)
        assert kb.cypher("MATCH (n:EnrichmentObservation) RETURN count(n) AS n").records == [
            {"n": 1}
        ]
    with KnowledgeBase.open(tmp_path) as kb:
        replay = kb.ingest(parsed, observed_at=AT)
        assert replay.supports.recorded == report.supports.new
        assert len(list(kb._graph._db.temporal.iter_temporal_commits())) == len(commits)


def test_captured_python_persists_once_with_owned_quote_and_native_relationship(tmp_path):
    capture = capture_text(
        'class Gateway:\n    async def authenticate(self):\n        """Check tokens."""\n',
        document=TextDocument(key=SourceKey(source_instance="repo", native_key="src/auth.py")),
        timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
    )
    calls = []

    def parser(source, out):
        calls.append(source)
        enrich_python(source, out)

    parsed = parse_enriched(capture, parser)
    with KnowledgeBase.open(tmp_path) as kb:
        report = kb.ingest(parsed, capture=capture)
        assert (report.entities, report.relationships, report.passages) == (4, 3, 1)
        with pytest.raises(ValueError, match="Byte evidence requires"):
            kb.ingest(parsed, observed_at=AT)
        with pytest.raises(ValueError, match="Cypher writes"):
            kb.cypher("CREATE (n:Injected {name: 'x'}) RETURN n")
    with KnowledgeBase.open(tmp_path) as kb:
        replay = kb.ingest(parsed, capture=capture)
        assert replace(replay, supports=report.supports) == report
        assert replay.supports == SupportStats(new=0, supported=0, recorded=9)
        result = kb.cypher(
            "MATCH (v:FileVersion)-[:OF_FILE]->(f:File) "
            "MATCH (v)-[:DEFINES]->(c:Class)-[:DEFINES]->(m:Method) "
            "MATCH (p:Chunk)-[:PART_OF]->(m) WHERE f.path = $path "
            "RETURN c.name AS c, m.name AS m, p.text AS quote, c.language AS lang",
            params={"path": "src/auth.py"},
        )
        assert result.records == [
            {"c": "Gateway", "m": "authenticate", "quote": '"""Check tokens."""', "lang": "python"}
        ]
        assert kb.cypher("MATCH (n:EnrichmentObservation) RETURN count(n) AS n").records == [
            {"n": 1}
        ]
    assert calls == [capture]


def test_native_facts_and_conflicting_replay_are_atomic(tmp_path):
    parsed = parse_enriched(
        ["docs/guide.md"], enrich_paths, source_instance="repo", revision_id="r1"
    )
    with KnowledgeBase.open(tmp_path) as kb:
        with pytest.raises(ValueError, match="observed_at"):
            kb.ingest(parsed)
        assert (
            kb.ingest(
                ["docs/guide.md"],
                parser=enrich_paths,
                source_instance="repo",
                revision_id="r1",
                observed_at=AT,
            ).passages
            == 0
        )
        with pytest.raises(WriteConflictError):
            kb.ingest(parsed, observed_at=AT + timedelta(days=1))
        forged = replace(parsed, entities=parsed.entities[:1])
        with pytest.raises(ValueError, match="endpoint"):
            kb.ingest(forged, observed_at=AT)
        assert kb.cypher("MATCH (n:File) RETURN n.path AS path").records == [
            {"path": "docs/guide.md"}
        ]


def test_large_observation_is_refused_without_a_written_prefix(tmp_path):
    paths = [f"docs/{i}.md" for i in range(160)]
    with KnowledgeBase.open(tmp_path) as kb:
        with pytest.raises(ValueError, match="record limit"):
            kb.ingest(
                paths,
                parser=enrich_paths,
                source_instance="repo",
                revision_id="wide",
                observed_at=AT,
            )
        assert kb.cypher("MATCH (n:File) RETURN n.path").records == []


def test_native_rendering_is_not_a_source_byte_span(tmp_path):
    def parser(source, out):
        for key, text in source:
            owner = out.entity("Table", key=key, evidence=key)
            out.native_passage(text, owner=owner, locator=key, metadata={"page": 1})

    parsed = parse_enriched(
        [("table:1", "Quarter | 42")], parser, source_instance="pdf", revision_id="v1"
    )
    with KnowledgeBase.open(tmp_path) as kb:
        kb.ingest(parsed, observed_at=AT)
        assert kb.cypher("MATCH (p:Chunk) RETURN p.text AS text, p.page AS page").records == [
            {"text": "Quarter | 42", "page": 1},
        ]
        result = kb.cypher("MATCH (e:Evidence) RETURN e.source_span AS span")
        assert result.records and all(r["span"] is None for r in result.records)
