"""Parser contributions work on captured bytes and native evidence without persistence."""

from datetime import UTC, datetime

import pytest

from synirmos.core.contracts import SourceKey
from synirmos.core.documents import ContentMismatchError, SourceSpan, TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.enrichment import Enricher, EnrichmentLimit, NativePassage, parse_enriched
from synirmos.sources.text_document import capture_bytes, capture_text


def test_replay_and_structural_evidence():
    def run(source, revision):
        out = Enricher(source, revision)
        folder = out.entity("Folder", key="src", evidence="tree")
        file = out.entity("File", key="src/a", evidence="path")
        for ref in ("entry:1", "entry:2", "entry:1"):
            out.relate(folder, "CONTAINS", file, evidence=ref)
        return out.finish()

    result = run("alpha", "one")
    assert result == run("alpha", "one")
    assert len(result.relations) == 2
    assert result.entities == run("alpha", "two").entities
    assert result.relations != run("alpha", "two").relations
    assert result.entities != run("beta", "one").entities


def test_original_bytes_duplicate_occurrences_and_owners():
    at = datetime(2026, 1, 1, tzinfo=UTC)
    captured = capture_text(
        "\ufeffπ\r\nπ",
        document=TextDocument(key=SourceKey(source_instance="docs", native_key="guide")),
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )
    rev = captured.revision
    out = Enricher.for_document(rev, captured.data)
    a = out.entity("Section", key="guide:1", evidence="heading:1")
    b = out.entity("Section", key="guide:2", evidence="heading:2")

    def span(start, end, revision=rev.revision_id):
        return SourceSpan(revision_id=revision, content=rev.content, start=start, end=end)

    metadata = {"tags": ["Apollo"], "section": 2}
    first = out.passage(span(3, 5), owner=a, metadata=metadata)
    metadata["tags"].clear()
    second = out.passage(span(7, 9), owner=a)
    third = out.passage(span(7, 9), owner=b)
    batch = out.finish()
    assert batch.passages[0].metadata.to_dict()["tags"] == ["Apollo"]
    assert len({first, second, third}) == 3
    assert all(p.span.extract(captured.data).decode() == "π" for p in batch.passages)
    with pytest.raises(ContentMismatchError):
        Enricher.for_document(rev, b"changed")
    with pytest.raises(UnicodeDecodeError):
        out.passage(span(4, 5), owner=a)
    with pytest.raises(ValueError, match="another revision"):
        out.passage(span(3, 5, "other"), owner=a)
    with pytest.raises(ValueError, match="owner"):
        out.passage(span(3, 5), owner="absent")
    with pytest.raises(ValueError, match="Empty"):
        out.passage(span(3, 3), owner=b)
    assert out.finish() == batch


def test_conflicts_and_dangling_links_do_not_consume_capacity():
    out = Enricher("docs", "one", max_items=2)
    one = out.entity("File", key="one", evidence="one")
    with pytest.raises(ValueError, match="Conflicting"):
        out.entity("File", key="one", evidence="one", metadata={"name": "two"})
    with pytest.raises(ValueError, match="endpoints"):
        out.relate(one, "REFERS", "missing", evidence="one")
    two = out.entity("File", key="two", evidence="two")
    assert out.entity("File", key="two", evidence="two") == two
    with pytest.raises(EnrichmentLimit):
        out.relate(one, "REFERS", two, evidence="one")
    assert out.finish().diagnostics == ("item-limit",)
    assert not out.finish().relations


def test_byte_limit_preserves_only_the_admitted_prefix():
    out = Enricher("docs", "one", max_bytes=500)
    out.entity("File", key="one", evidence="path")
    with pytest.raises(EnrichmentLimit):
        out.entity("File", key="two", evidence="path", metadata={"text": "π" * 500})
    assert len(out.finish().entities) == 1
    assert out.finish().diagnostics == ("byte-limit",)


@pytest.fixture
def pdf():
    at = datetime(2026, 1, 1, tzinfo=UTC)
    return capture_bytes(
        b"%PDF-fixture\xff",
        document=TextDocument(key=SourceKey(source_instance="reports", native_key="q1.pdf")),
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
        media_type="application/pdf",
    )


def test_joint_parser_consumes_layout_once_and_retains_native_evidence(pdf):
    calls = []
    layout = iter([("#/tables/0", 1), ("#/tables/1", 2)])

    def parse(source, out):
        calls.append(source.data)
        root = out.entity("Document", key=source.revision.document.document_id, evidence="root")
        for ref, page in layout:
            location = {"page": page, "bbox": [10, 20, 30, 40], "kind": "table"}
            table = out.entity("Table", key=f"q1.pdf:{ref}", evidence=ref, metadata=location)
            out.relate(root, "CONTAINS", table, evidence=ref)
            out.native_passage("Q1 | 42", owner=table, locator=ref, metadata=location)

    with pytest.raises(ValueError, match="already supply"):
        parse_enriched(pdf, parse, revision_id="other")
    batch = parse_enriched(pdf, parse)
    assert calls == [pdf.data]
    assert batch.revision_id == pdf.revision.revision_id
    assert len(batch.entities) == 3 and len(batch.relations) == 2
    first, second = batch.passages
    assert isinstance(first, NativePassage) and first.text == second.text
    assert first.id != second.id
    assert second.locator == batch.relations[1].evidence == "#/tables/1"
    assert second.owner == batch.relations[1].target
    assert second.metadata.to_dict() == {"page": 2, "bbox": [10, 20, 30, 40], "kind": "table"}


def test_joint_parser_stops_at_output_limit_and_never_retries_errors(pdf):
    visited = []

    def parse(source, out):
        owner = out.entity("Page", key="q1:1", evidence="page:1")
        for i in range(10):
            visited.append(i)
            out.native_passage("cell", owner=owner, locator=f"cell:{i}")

    batch = parse_enriched(pdf, parse, max_items=2)
    assert visited == [0, 1]
    assert batch.diagnostics == ("item-limit",) and len(batch.passages) == 1

    def failed(source, out):
        visited.append("failed")
        raise RuntimeError("decoder failed")

    with pytest.raises(RuntimeError, match="decoder failed"):
        parse_enriched(pdf, failed)
    assert visited.count("failed") == 1


def test_single_use_native_rows_are_consumed_by_parser_only():
    def records():
        yield ("A", "alpha")
        yield ("B", "beta")
        pytest.fail("read beyond the output limit")

    rows = records()
    calls = []

    def parse(source, out):
        assert source is rows
        calls.append(source)
        for key, description in source:
            owner = out.entity("Product", key=key, evidence=key)
            out.native_passage(description, owner=owner, locator=f"{key}:description")

    with pytest.raises(ValueError, match="revision_id"):
        parse_enriched(rows, parse, source_instance="inventory")
    batch = parse_enriched(
        rows, parse, source_instance="inventory", revision_id="txn:42", max_items=3
    )
    assert calls == [rows]
    assert (batch.source_instance, batch.revision_id) == ("inventory", "txn:42")
    assert [e.key for e in batch.entities] == ["A", "B"]
    assert batch.passages[0].text == "alpha"
    assert batch.diagnostics == ("item-limit",)


def test_native_comparison_preserves_identity_and_support_across_replay():
    comparison = {"commit": "abc", "parent": "def", "change": "src/main.py"}

    def parse(source, out):
        commit = out.entity("Commit", key=source["commit"], evidence=source["commit"])
        change = out.entity("Change", key=f"abc:def:{source['change']}", evidence=source["change"])
        out.relate(commit, "HAS_CHANGE", change, evidence=source["change"])

    def run(repo):
        return parse_enriched(comparison, parse, source_instance=repo, revision_id="abc:def")

    batch = run("repo:apollo")
    assert batch == run("repo:apollo")
    assert batch.entities[0].id != run("repo:hermes").entities[0].id
    assert not batch.passages
    assert batch.relations[0].target == batch.entities[1].id
