"""One conversion, one layout traversal. Synthetic decoder, no PDF library required."""

from datetime import UTC, datetime

from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.enrichment import parse_enriched
from synirmos.sources.text_document import capture_bytes


def parse_layout(source, out):
    document = source.revision.document.document_id
    root = out.entity("Document", key=document, evidence="root")
    for ref, page, bbox, kind, text in layout_items(source.data):
        metadata = {"page": page, "bbox": bbox, "origin": "top-left", "kind": kind}
        item = out.entity(kind, key=f"{document}:{ref}", evidence=ref, metadata=metadata)
        out.relate(root, "CONTAINS", item, evidence=ref)
        out.native_passage(text, owner=item, locator=ref, metadata=metadata)


def layout_items(data):
    # A real adapter can call a configured converter here once and yield each
    # item's self_ref, page, bounds, label and rendered text as it visits it.
    assert data == b"%PDF-fixture\xff"
    yield "#/texts/0", 1, [10, 5, 90, 15], "Heading", "Revenue"
    yield "#/tables/0", 1, [10, 20, 90, 80], "Table", "Quarter | Revenue\nQ1 | 42"


if __name__ == "__main__":
    at = datetime(2026, 1, 1, tzinfo=UTC)
    captured = capture_bytes(
        b"%PDF-fixture\xff",
        document=TextDocument(key=SourceKey(source_instance="reports", native_key="q1.pdf")),
        media_type="application/pdf",
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )
    batch = parse_enriched(captured, parse_layout)
    for passage in batch.passages:
        print(passage.locator, passage.metadata.to_dict(), passage.text)
