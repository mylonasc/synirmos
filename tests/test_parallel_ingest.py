"""Bounded preparation, prefix semantics and prior-context ordering."""

from datetime import UTC, datetime
from threading import Barrier, Event, get_ident

import pytest

from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.core.contracts import SourceKey
from synirmos.core.documents import TextDocument
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.pipeline import IngestCancelledError
from synirmos.sources.text_document import capture_text


def doc(i, ext="txt"):
    at = datetime(2026, 1, 1, tzinfo=UTC)
    return capture_text(
        f"Note {i}",
        media_type="text/markdown" if ext == "md" else "text/plain",
        document=TextDocument(key=SourceKey(source_instance="notes", native_key=f"{i}.{ext}")),
        timing=RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at),
    )


def parse(source, out):
    text = source.data.decode()
    owner = out.entity("Note", key=text, evidence=text, metadata={"name": text})
    out.native_passage(text, owner=owner, locator=text)


def names(kb):
    return [row["name"] for row in kb.cypher("MATCH (n:Note) RETURN n.name AS name").records]


def test_slow_first_bounds_pulls_and_orders_commits(tmp_path):
    second = Event()
    pulled = []
    with KnowledgeBase.open(tmp_path) as kb:

        def inputs():
            for i in range(3):
                if i == 2:
                    assert names(kb) == ["Note 0"]
                pulled.append(i)
                yield doc(i)

        def delayed(source, out):
            if source.data == b"Note 0":
                assert second.wait(5)
                assert pulled == [0, 1]
            else:
                second.set()
            parse(source, out)

        report = kb.ingest_many(
            inputs(), workers=4, max_in_flight=2, fallback=delayed, parallel_callbacks=True
        )
        assert report.observations == 3
        assert sorted(names(kb)) == ["Note 0", "Note 1", "Note 2"]


@pytest.mark.parametrize("failure", ["parse", "iterator", "limit", "bytes"])
def test_failed_item_leaves_only_successful_prefix(tmp_path, failure):
    def sources():
        yield doc(0)
        if failure == "iterator":
            raise ValueError("iterator error")
        yield doc(1)
        yield doc(2)

    def failing(source, out):
        if source.data == b"Note 1":
            if failure == "parse":
                raise ValueError("parse error")
            if failure == "bytes":
                out.entity("Note", key="large", evidence="big", metadata={"name": "x" * 10000})
        parse(source, out)

    with KnowledgeBase.open(tmp_path) as kb:
        with pytest.raises(
            ValueError, match="parse error|iterator error|max_observations|Prepared document"
        ):
            kb.ingest_many(
                sources(),
                workers=3,
                max_in_flight_bytes=24000,
                parallel_callbacks=True,
                fallback=failing,
                max_observations=1 if failure == "limit" else 3,
            )
        assert names(kb) == ["Note 0"]


def test_cancel_safety_and_skip(tmp_path):
    cancel = Event()

    def cancel_parser(source, out):
        cancel.set()
        parse(source, out)

    with KnowledgeBase.open(tmp_path) as kb:
        with pytest.raises(ValueError, match="parallel_callbacks"):
            kb.ingest_many([doc(0)], workers=2, fallback=parse)
        with pytest.raises(ValueError, match="Capture exceeds"):
            kb.ingest_many([doc(0, "md")], workers=2, max_in_flight_bytes=1)
        with pytest.raises(IngestCancelledError):
            kb.ingest_many(
                [doc(0)],
                workers=2,
                fallback=cancel_parser,
                parallel_callbacks=True,
                cancel_event=cancel,
            )
        assert names(kb) == []
        report = kb.ingest_many([doc(0), doc(1, "md")], workers=2, max_observations=1)
        assert (report.skipped, report.observations) == (1, 1)


@pytest.mark.parametrize("context", ["structural", "graph"])
def test_only_independent_extraction_overlaps(tmp_path, context):
    caller = get_ident()
    barrier = Barrier(2, timeout=5)
    seen = []
    with KnowledgeBase.open(tmp_path, ontology=Ontology.structural()) as kb:

        def extract(passage, schema, context=None):
            if get_ident() != caller:
                barrier.wait()
                seen.append("worker")
            else:
                seen.append(names(kb))
            return {"entities": [], "relations": []}

        report = kb.ingest_many(
            [doc(0), doc(1)],
            workers=2,
            fallback=parse,
            parallel_callbacks=True,
            pipeline=Pipeline(extractor=extract, context=context),
        )
        assert report.observations == 2
        assert seen == (["worker", "worker"] if context == "structural" else [[], ["Note 0"]])
