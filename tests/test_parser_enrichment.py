"""Parser contributions work on captured bytes and native evidence without persistence."""

from datetime import UTC, datetime

import pytest

from synirmos.core.contracts import SourceKey
from synirmos.core.documents import ContentMismatchError, SourceSpan, TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.enrichment import Enricher, EnrichmentLimit
from synirmos.sources.text_document import capture_text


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
