"""D5: exact source-mapped document views over captured Python, without execution."""

from datetime import timedelta

import pytest

from synirmos.core.documents import ContentMismatchError, DocumentLimitError, DocumentLimits
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.processing.repository.content import ContentExtractor
from synirmos.runtime.documents import DocumentRunConfig, run_standalone
from synirmos.sources.projections import docstrings_from_content
from synirmos.sources.text_document import TextDocumentSource
from tests.repository_fixtures import NOW, commit, git_index, ids, selection

TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)


def project(data, *, sha="a" * 40, **kwargs):
    index = git_index(selection((commit(sha),)))
    parsed = ContentExtractor(lambda _: data, ids()).extract(index)
    return docstrings_from_content(
        parsed.snapshots[0],
        parsed.contents[0],
        data=data,
        source_instance="repo:test",
        timing=TIMING,
        **kwargs,
    )


def test_original_blob_coordinates_survive_chunking_and_repeated_non_ascii_literals():
    long = "ñ" * 1100
    blob = (
        f'\ufeff"""{long}\r\n    résumé"""\r\n'
        'class Café:\r\n    r"α\\n"\r\n    async def π(self): "α\\n"\r\n'
        'raise RuntimeError("must not execute")\r\n'
    ).encode()
    docs = project(blob)
    assert [doc.data.decode() for doc in docs] == [long + "\r\n    résumé", "α\\n", "α\\n"]
    keys = tuple(d.revision.document.key.native_key for d in docs)
    assert keys == ("docstring:x.py:<module>:1", "docstring:x.py:Café:3", "docstring:x.py:Café.π:5")
    source = TextDocumentSource("repo:test", docs)
    config = DocumentRunConfig(source_instance="repo:test", native_keys=keys)
    run = run_standalone(source, config)
    assert run == run_standalone(source, config)
    assert not run.gaps and len(run.revisions) == 3
    previous = 0
    for doc, chunks in zip(docs, run.chunks, strict=True):
        origin = doc.revision.document.origin
        assert origin.source_version == "a" * 40 and doc.revision.timing == TIMING
        start, end = map(int, origin.field.split(":")[-2:])
        assert previous < start < end and blob[start:end] == doc.data
        previous = end
        assert chunks
        for chunk in chunks:
            span = chunk.span
            assert span.extract(doc.data) == blob[start + span.start : start + span.end]
    newer = project(blob, sha="b" * 40)
    for old, new in zip(docs, newer, strict=True):
        assert old.revision.document.document_id == new.revision.document.document_id
        assert old.revision.revision_id != new.revision.revision_id


def test_absence_limits_and_unsupported_inputs_are_distinct():
    assert not project(b'def no(): pass\ndef empty(): ""')
    blob = '"é"\ndef f(): "é"'.encode()
    assert len(project(blob, limits=DocumentLimits(max_content_bytes=4))) == 2
    for limits in (DocumentLimits(max_content_bytes=3), DocumentLimits(max_revisions=1)):
        with pytest.raises(DocumentLimitError):
            project(blob, limits=limits)
    with pytest.raises(ValueError, match="contiguous"):
        project(b'"one" "two"')
    with pytest.raises(ValueError, match="complete"):
        project(b"def f(:")


def test_wrong_blob_snapshot_parser_or_horizon_is_refused():
    blob = b'"doc"'
    parsed = ContentExtractor(lambda _: blob, ids()).extract(
        git_index(selection((commit("a" * 40),)))
    )
    snapshot, content = parsed.snapshots[0], parsed.contents[0]
    args = dict(data=blob, source_instance="repo:test", timing=TIMING)
    with pytest.raises(ContentMismatchError):
        docstrings_from_content(snapshot, content, **(args | {"data": b'"bad"'}))
    with pytest.raises(ContentMismatchError):
        docstrings_from_content(snapshot.model_copy(update={"oid": "wrong"}), content, **args)
    with pytest.raises(ValueError, match="source-mapped"):
        docstrings_from_content(
            snapshot, content.model_copy(update={"parser_version": "repository-content-v2"}), **args
        )
    later = TIMING.model_copy(update={"observed_at": NOW + timedelta(days=1)})
    with pytest.raises(ValueError, match="historical"):
        docstrings_from_content(snapshot, content, **(args | {"timing": later}))
