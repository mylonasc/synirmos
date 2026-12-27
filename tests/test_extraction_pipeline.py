"""S3 extraction pipeline: simple extract(), strict/report validation, and one graph."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pygit2
import pytest

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import ContentMismatchError, TextDocument
from synirmos.core.extraction import ExtractionLimits
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.enrichment import Enricher, parse_enriched
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.simple import ExtractionValidationError, PassageInput, extract
from synirmos.parsing.git import enrich_git_changes
from synirmos.parsing.python import enrich_python
from synirmos.parsing.structural import enrich_markdown
from synirmos.sources.git import GitHistory
from synirmos.sources.text_document import capture_bytes, capture_text

AT = datetime(2026, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)


def _domain_ontology() -> Ontology:
    return Ontology.compose(
        Ontology.structural(),
        Ontology.from_dict(
            {
                "entities": {
                    "Person": {},
                    "Organization": {},
                    "Service": {},
                },
                "relations": {
                    "WORKS_FOR": {"domain": "Person", "range": "Organization"},
                    "DEPENDS_ON": {"domain": "Service", "range": "Service"},
                },
            }
        ),
    )


def _gateway_extractor(passage: PassageInput, schema, context=None):
    """Deterministic callable extractor for offline S3 tests."""
    entities = []
    relations = []
    if "Gateway" in passage.text:
        entities.append({"key": "gw", "name": "Gateway", "label": "Service", "quote": "Gateway"})
    if "Keycloak" in passage.text:
        entities.append({"key": "kc", "name": "Keycloak", "label": "Service", "quote": "Keycloak"})
    if "Gateway" in passage.text and "Keycloak" in passage.text:
        relations.append(
            {
                "subject": "gw",
                "predicate": "DEPENDS_ON",
                "object": "kc",
                "quote": "Gateway depends on Keycloak",
            }
        )
    return {"entities": entities, "relations": relations}


# ---------------------------------------------------------------------------
# 1. Standalone extract() adapter (existing Extractor port + plain callable)
# ---------------------------------------------------------------------------


def test_standalone_extract_runs_existing_port_without_db_or_host_ceremony():
    ontology = Ontology.from_dict(
        {
            "entities": ["Organization", "Person"],
            "relations": {"EMPLOYS": {"domain": "Organization", "range": "Person"}},
        }
    )
    fake = CapitalizedMentionFake(ontology.schema)
    result = extract("Acme employs Ada.", ontology.schema, fake)
    assert [e.name for e in result.entities] == ["Acme", "Ada"]
    assert [e.label for e in result.entities] == ["Organization", "Person"]
    assert len(result.relations) == 1
    assert result.relations[0].predicate == "EMPLOYS"
    assert not result.diagnostics and not result.rejected


def test_strict_vs_report_schema_policy_and_mandatory_byte_grounding(tmp_path):
    ontology = _domain_ontology()
    source = capture_text(
        'class Gateway:\n    """Gateway depends on Keycloak."""\n',
        document=TextDocument(key=SourceKey(source_instance="repo", native_key="src/gw.py")),
        timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
    )

    def mixed_valid_and_invalid(passage, schema, context=None):
        return {
            "entities": [
                {"key": "gw", "name": "Gateway", "label": "Service", "quote": "Gateway"},
                {"key": "kc", "name": "Keycloak", "label": "Service", "quote": "Keycloak"},
                {"key": "bad", "name": "Gateway", "label": "InventedType", "quote": "Gateway"},
            ],
            "relations": [
                {"subject": "gw", "predicate": "DEPENDS_ON", "object": "kc", "quote": "Gateway"},
                {"subject": "gw", "predicate": "WORKS_FOR", "object": "kc", "quote": "Gateway"},
                {"subject": "bad", "predicate": "DEPENDS_ON", "object": "kc", "quote": "Gateway"},
            ],
        }

    # Report policy: valid Service/DEPENDS_ON persist; rejected items stay diagnostics only.
    with KnowledgeBase.open(tmp_path / "report", ontology=ontology) as kb:
        report = kb.ingest(
            source,
            parser=enrich_python,
            pipeline=Pipeline(extractor=mixed_valid_and_invalid, on_schema_error="report"),
        )
        assert "extraction-schema-violation" in report.diagnostics
        assert len(report.rejected) == 3
        assert len(kb.cypher("MATCH (s:Service) RETURN s.name").records) == 2
        assert len(kb.cypher("MATCH ()-[r:DEPENDS_ON]->() RETURN r.id").records) == 1
        assert kb.cypher("MATCH (n:InventedType) RETURN n.id").records == []
        assert kb.cypher("MATCH ()-[r:WORKS_FOR]->() RETURN r.id").records == []

    # Strict policy: refuses the whole commit before writing anything.
    with KnowledgeBase.open(tmp_path / "strict", ontology=ontology) as kb:
        with pytest.raises(ExtractionValidationError) as caught:
            kb.ingest(
                source,
                parser=enrich_python,
                pipeline=Pipeline(extractor=mixed_valid_and_invalid, on_schema_error="strict"),
            )
        assert len(caught.value.rejected) == 3
        assert kb.cypher("MATCH (n) RETURN n.id").records == []

    # Mandatory byte grounding fails closed EVEN under report policy!
    def fabricated_quote(passage, schema, context=None):
        return {
            "entities": [
                {
                    "key": "fake",
                    "name": "Ghost",
                    "label": "Service",
                    "quote": "not present in bytes",
                }
            ],
            "relations": [],
        }

    with KnowledgeBase.open(tmp_path / "grounding", ontology=ontology) as kb:
        with pytest.raises(ContentMismatchError):
            kb.ingest(
                source,
                parser=enrich_python,
                pipeline=Pipeline(extractor=fabricated_quote, on_schema_error="report"),
            )
        assert kb.cypher("MATCH (n) RETURN n.id").records == []


# ---------------------------------------------------------------------------
# 2. Mixed structural + semantic graph, single parse, shared supports
# ---------------------------------------------------------------------------


def test_mixed_structural_and_semantic_graph_with_single_parse_and_shared_supports(tmp_path):
    ontology = _domain_ontology()
    source_id = "repo:apollo"

    repo = pygit2.init_repository(str(tmp_path / "repo"), bare=True)
    py_src = 'class Gateway:\n    """Gateway depends on Keycloak."""\n'
    md_src = "# Auth\n\nGateway depends on Keycloak for OIDC.\n"
    idx = pygit2.Index()
    idx.add(
        pygit2.IndexEntry(
            "src/gateway.py", repo.create_blob(py_src.encode()), pygit2.enums.FileMode.BLOB
        )
    )
    idx.add(
        pygit2.IndexEntry(
            "docs/guide.md", repo.create_blob(md_src.encode()), pygit2.enums.FileMode.BLOB
        )
    )
    sig = pygit2.Signature("Ada", "ada@example.test", int(AT.timestamp()), 0)
    commit_oid = repo.create_commit(None, sig, sig, "initial", idx.write_tree(repo), [])

    with GitHistory(repo, "https://github.com/example/apollo") as git:
        changes = list(git.changes(str(commit_oid)))

    py_cap = capture_bytes(
        py_src.encode(),
        document=TextDocument(
            key=SourceKey(source_instance=source_id, native_key="src/gateway.py")
        ),
        native_revision=str(commit_oid),
        timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
    )
    md_cap = capture_bytes(
        md_src.encode(),
        document=TextDocument(key=SourceKey(source_instance=source_id, native_key="docs/guide.md")),
        media_type="text/markdown",
        native_revision=str(commit_oid),
        timing=RevisionTiming(
            valid=ValidInterval(start=AT + DAY), observed_at=AT + DAY, info_horizon=AT + DAY
        ),
    )

    parse_calls = 0
    seen_contexts: list[dict] = []

    def counted_python(source, out):
        nonlocal parse_calls
        parse_calls += 1
        enrich_python(source, out)

    def context_recording_extractor(passage, schema, context=None):
        if context is not None:
            seen_contexts.append(context)
        return _gateway_extractor(passage, schema, context)

    pipeline = Pipeline(extractor=context_recording_extractor, context="structural")

    with KnowledgeBase.open(tmp_path / "kb", ontology=ontology) as kb:
        kb.ingest(
            changes,
            parser=enrich_git_changes,
            source_instance=source_id,
            revision_id=f"git:{commit_oid}",
            observed_at=AT,
        )
        py_report = kb.ingest(py_cap, parser=counted_python, pipeline=pipeline)
        md_report = kb.ingest(md_cap, parser=enrich_markdown, pipeline=pipeline)

        # Single parse invocation during structural + semantic ingestion!
        assert parse_calls == 1
        assert len(seen_contexts) == 2
        assert seen_contexts[0]["owner"]["label"] == "Class"
        assert seen_contexts[1]["owner"]["label"] == "Section"
        # Markdown independently reinforces the semantic Service/DEPENDS_ON facts!
        assert md_report.supports.supported >= 3

        # Mixed structural + semantic Cypher traversal (Commit -> Change -> FileVersion -> Class -> MENTIONS -> Service -> DEPENDS_ON -> Service)
        rows = kb.cypher(
            "MATCH (c:Commit)-[:HAS_CHANGE]->(d:Change)-[:NEW_VERSION]->(v:FileVersion) "
            "MATCH (v)-[:DEFINES]->(cls:Class)-[:MENTIONS]->(s:Service) "
            "MATCH (s)-[r:DEPENDS_ON]->(t:Service) "
            "WHERE c.sha = $sha "
            "RETURN cls.name AS cls, s.name AS src, t.name AS dst, "
            "size(r.prov_evidence_ids) AS supports, s.origin AS origin, "
            "s.prov_visibility AS vis",
            params={"sha": str(commit_oid)},
        ).records
        assert len(rows) == 1
        assert rows[0]["cls"] == "Gateway"
        assert (rows[0]["src"], rows[0]["dst"]) == ("Gateway", "Keycloak")
        assert rows[0]["supports"] == 2
        assert rows[0]["origin"] == "extracted"
        assert rows[0]["vis"]["approval"] == "proposed"

        # Withdrawing the Python observation keeps DEPENDS_ON alive via the Markdown support!
        kb.withdraw_observation(source_id, py_cap.revision.revision_id)
        remaining = kb.cypher(
            "MATCH (s:Service)-[r:DEPENDS_ON]->(t:Service) "
            "RETURN size(r.prov_evidence_ids) AS supports"
        ).records
        assert remaining == [{"supports": 1}]
        assert py_report.diagnostics == ()


# ---------------------------------------------------------------------------
# 3. Native-rendered passages, ingest_text with Pipeline, and S6 context guard
# ---------------------------------------------------------------------------


def test_native_passage_extraction_never_fabricates_byte_spans(tmp_path):
    ontology = _domain_ontology()

    def parse_pdf_table(rows, out: Enricher):
        for cell_id, text in rows:
            table = out.entity("Table", key="t1", evidence="layout:t1")
            out.native_passage(text, owner=table, locator=cell_id, metadata={"page": 1})

    with KnowledgeBase.open(tmp_path / "pdf", ontology=ontology) as kb:
        kb.ingest(
            [("p1:cell1", "Gateway depends on Keycloak.")],
            parser=parse_pdf_table,
            source_instance="pdf:spec",
            revision_id="v1",
            observed_at=AT,
            pipeline=Pipeline(extractor=_gateway_extractor),
        )
        edges = kb.cypher(
            "MATCH (s:Service)-[:DEPENDS_ON]->(t:Service) RETURN s.name AS s, t.name AS t"
        ).records
        assert edges == [{"s": "Gateway", "t": "Keycloak"}]
        # Every Evidence node from native extraction has source_span=None (no invented PDF offsets!)
        spans = kb.cypher("MATCH (e:Evidence) RETURN e.source_span AS span").records
        assert spans and all(row["span"] is None for row in spans)


def test_ingest_text_with_pipeline_and_replay(tmp_path):
    ontology = Ontology.from_dict(
        {
            "entities": ["Organization", "Person"],
            "relations": {
                "EMPLOYS": {"domain": "Organization", "range": "Person"},
                "WORKS_FOR": {"domain": "Person", "range": "Organization"},
            },
        }
    )
    port_pipeline = Pipeline(extractor=CapitalizedMentionFake(ontology.schema))

    def works_for_extractor(passage, schema, context=None):
        return {
            "entities": [
                {"key": "ada", "name": "Ada", "label": "Person", "quote": "Ada"},
                {"key": "acme", "name": "Acme", "label": "Organization", "quote": "Acme"},
            ],
            "relations": [
                {
                    "subject": "ada",
                    "predicate": "WORKS_FOR",
                    "object": "acme",
                    "quote": "Ada works for Acme",
                }
            ],
        }

    with KnowledgeBase.open(tmp_path / "notes", ontology=ontology) as kb:
        first = kb.ingest_text("Acme employs Ada.", key="bio-port", pipeline=port_pipeline)
        replay = kb.ingest_text("Acme employs Ada.", key="bio-port", pipeline=port_pipeline)
        assert first == replay
        kb.ingest_text(
            "Ada works for Acme.",
            key="bio-fn",
            pipeline=Pipeline(extractor=works_for_extractor),
        )
        assert kb.cypher(
            "MATCH (o:Organization)-[:EMPLOYS]->(p:Person) RETURN o.name AS o, p.name AS p"
        ).records == [{"o": "Acme", "p": "Ada"}]
        assert kb.cypher(
            "MATCH (p:Person)-[:WORKS_FOR]->(o:Organization) RETURN p.name AS p, o.name AS o"
        ).records == [{"p": "Ada", "o": "Acme"}]


def test_pipeline_validation_and_s6_context_guards(tmp_path):
    ontology = _domain_ontology()
    with pytest.raises(ValueError, match="context"):
        Pipeline(context="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="on_schema_error"):
        Pipeline(on_schema_error="ignore")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Ontology"):
        Pipeline(ontology={})  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="extractor"):
        Pipeline(extractor=123)  # type: ignore[arg-type]

    batch = parse_enriched(
        capture_text(
            'class Gateway:\n    """Gateway depends on Keycloak."""\n',
            document=TextDocument(key=SourceKey(source_instance="repo", native_key="gw.py")),
            timing=RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT),
        ),
        enrich_python,
    )
    with KnowledgeBase.open(tmp_path / "guards", ontology=ontology) as kb:
        # Empty first batch with context="hybrid" succeeds cleanly with effective_context="empty".
        first = kb.ingest(
            batch,
            capture=capture_text(
                'class Gateway:\n    """Gateway depends on Keycloak."""\n',
                document=TextDocument(key=SourceKey(source_instance="repo", native_key="gw.py")),
                timing=RevisionTiming(
                    valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT
                ),
            ),
            pipeline=Pipeline(extractor=_gateway_extractor, context="hybrid"),
        )
        assert first.effective_context == "empty"
        assert "prior-context-empty-store" in first.diagnostics
    with KnowledgeBase.open(tmp_path / "no-ont") as kb:
        with pytest.raises(ValueError, match="requires an Ontology"):
            kb.ingest_text(
                "Ada works for Acme.",
                key="bio",
                pipeline=Pipeline(
                    extractor=_gateway_extractor, limits=ExtractionLimits(max_entities=8)
                ),
            )
