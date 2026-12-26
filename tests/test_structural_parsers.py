from datetime import UTC, datetime

import pytest

from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.enrichment import parse_enriched
from synirmos.parsing import python as python_parser
from synirmos.parsing.structural import Record, enrich_markdown, enrich_paths, enrich_records
from synirmos.sources.text_document import capture_text


def capture(text, key, media_type="text/plain"):
    at = datetime(2026, 1, 1, tzinfo=UTC)
    return capture_text(
        text,
        document=TextDocument(key=SourceKey(source_instance="project", native_key=key)),
        media_type=media_type,
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )


PYTHON = (
    "\ufefffrom . import client as local\r\n"
    "class Gateway:\r\n    async def authenticate(self):\r\n"
    '        """Valide π."""\r\n        import os as x, os as y\r\n'
    "        def helper():\r\n            return local\r\n"
    'raise RuntimeError("must not execute")\r\n'
)


def test_python_ast_joint_run_reuses_exact_source_spans_and_scope(monkeypatch):
    source = capture(PYTHON, "src/gateway.py")
    parse = python_parser.parse_python_ast
    calls = []

    def counted(text, data):
        calls.append(text)
        return parse(text, data)

    monkeypatch.setattr(python_parser, "parse_python_ast", counted)
    batch = parse_enriched(source, python_parser.enrich_python)
    assert len(calls) == 1
    nodes = {n.id: n for n in batch.entities}
    definitions = [
        (nodes[e.source].label, nodes[e.target].label)
        for e in batch.relations
        if e.predicate == "DEFINES"
    ]
    assert definitions == [("FileVersion", "Class"), ("Class", "Method"), ("Method", "Function")]
    assert [
        (nodes[e.source].label, nodes[e.target].label)
        for e in batch.relations
        if e.predicate == "OF_FILE"
    ] == [("FileVersion", "File")]
    [passage] = batch.passages
    assert passage.span.extract(source.data) == '"""Valide π."""'.encode()
    assert nodes[passage.owner].metadata.to_dict()["async"] is True
    imports = [e for e in batch.relations if e.predicate == "IMPORTS"]
    assert len(imports) == 3
    assert imports[1].target == imports[2].target
    assert imports[1].id != imports[2].id
    assert nodes[imports[0].target].metadata.to_dict()["level"] == 1
    assert nodes[imports[0].target].label == "ImportReference"
    assert not batch.diagnostics
    assert batch == parse_enriched(source, python_parser.enrich_python)
    renamed = parse_enriched(capture(PYTHON, "src/renamed.py"), python_parser.enrich_python)
    assert renamed.passages[0].id != passage.id


def test_incomplete_python_is_not_successful_empty_coverage():
    bad = parse_enriched(capture("def (", "broken.py"), python_parser.enrich_python)
    assert bad.diagnostics == ("python-syntax",)
    assert [r.predicate for r in bad.relations] == ["OF_FILE"]
    partial = parse_enriched(
        capture(PYTHON, "src/gateway.py"), python_parser.enrich_python, max_items=2
    )
    assert partial.diagnostics == ("item-limit",)
    assert len(partial.entities) == 2


def test_paths_share_file_identity_with_python_and_do_not_crawl():
    paths = parse_enriched(
        iter(["src/a.py", "src/b.py"]),
        enrich_paths,
        source_instance="project",
        revision_id="snapshot",
    )
    assert [n.label for n in paths.entities] == ["Folder", "File", "File"]
    assert len(paths.relations) == 2
    syntax = parse_enriched(capture("pass", "src/a.py"), python_parser.enrich_python)
    assert paths.entities[1] == syntax.entities[0]
    with pytest.raises(ValueError, match="normalized relative"):
        parse_enriched(["src/../b.py"], enrich_paths, source_instance="project", revision_id="v")


def test_markdown_structural_passages_and_unresolved_links():
    source = capture("# Π\r\n\r\nSee [link](other.md).\r\n", "guide.md", "text/markdown")
    batch = parse_enriched(source, enrich_markdown)
    [passage] = batch.passages
    assert passage.span.extract(source.data) == source.data
    assert passage.metadata.to_dict()["heading"] == "Π"
    assert [edge.predicate for edge in batch.relations] == ["OF_FILE", "CONTAINS", "REFERENCES"]
    assert batch.entities[0].label == "File" and batch.entities[1].label == "FileVersion"
    assert batch.entities[-1].metadata.to_dict()["target"] == "other.md"


def test_structured_rows_resolve_forward_keys_without_fabricating_missing_targets():
    rows = [
        Record("Order", "1", {"amount": 5}, (("FOR", "Person", "A"), ("FOR", "Person", "B"))),
        Record("Person", "A", {"name": "Ada"}),
    ]
    batch = parse_enriched(iter(rows), enrich_records, source_instance="db", revision_id="txn")
    assert len(batch.entities) == 2 and len(batch.relations) == 1
    assert batch.relations[0].target == batch.entities[1].id
    assert batch.diagnostics == ("unresolved-foreign-key",)
    with pytest.raises(ValueError, match="Ambiguous record key"):
        parse_enriched([rows[0], rows[0]], enrich_records, source_instance="db", revision_id="txn")
