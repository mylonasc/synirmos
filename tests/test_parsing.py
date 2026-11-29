"""Shared Markdown/plain-text parsing with original-byte spans, no acquisition."""

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from synirmos.core.contracts import SourceKey
from synirmos.core.documents import DocumentLimitError, TextDocument
from synirmos.core.ports.documents import DocumentParser
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.parsing.text import ParsingSettings, TextParser
from synirmos.sources.text_document import capture_bytes

NOW = datetime(2026, 11, 28, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
MARKDOWN = (
    "# Title\n\nIntro [docs](https://example.test/docs) and ![logo](images/logo.png).\n\n"
    '## Usage\n\n```python\nprint("hi")\n```\n\n## Usage\n\nTail.\n'
)


def capture(body: bytes, key="one", media="text/markdown"):
    return capture_bytes(
        body,
        document=TextDocument(
            key=SourceKey(source_instance="text:test", native_key=key), title=key
        ),
        timing=TIMING,
        media_type=media,
    )


def test_markdown_structure_sections_links_code_and_byte_spans():
    captured = capture(MARKDOWN.encode())
    parser = TextParser()
    assert isinstance(parser, DocumentParser)
    parsed = parser.parse(captured.revision, captured.data)
    assert parsed.text == MARKDOWN
    assert parsed.text_span.extract(captured.data) == captured.data
    assert [s.heading for s in parsed.sections] == ["Title", "Usage", "Usage"]
    assert [s.slug for s in parsed.sections] == ["title", "usage", "usage-1"]
    assert [(s.ordinal, s.level) for s in parsed.sections] == [(0, 1), (1, 2), (2, 2)]
    for section in parsed.sections:
        assert section.span.extract(captured.data).decode() in MARKDOWN
        if section.heading_span is not None:
            heading = section.heading_span.extract(captured.data).decode()
            assert section.heading in heading
            assert section.span.start <= section.heading_span.start
    assert [(link.kind, link.label, link.target) for link in parsed.links] == [
        ("link", "docs", "https://example.test/docs"),
        ("image", "logo", "images/logo.png"),
    ]
    for link in parsed.links:
        assert link.location_precision == "enclosing-block"
        block = link.span.extract(captured.data).decode()
        assert link.label in block and link.target in block
    assert len(parsed.code_blocks) == 1
    block = parsed.code_blocks[0]
    assert block.language == "python" and block.text == 'print("hi")\n'
    assert block.span.extract(captured.data).decode() in MARKDOWN
    assert parsed.truncated is False
    assert (
        parsed.model_dump_json()
        and type(parsed).model_validate_json(parsed.model_dump_json()) == parsed
    )


def test_plain_text_empty_unicode_crlf_bom_and_repeated_text():
    for body in [
        "",
        "     ",
        "# Héading\r\n\r\nα 😀 β\r\n",
        "same " * 40,
        "\ufeff# T\r\n\r\nx\r\n",
    ]:
        captured = capture(body.encode(), media="text/plain")
        parsed = TextParser().parse(captured.revision, captured.data)
        assert parsed.text == body.encode().decode("utf-8-sig")
        # A leading BOM is skipped by the explicit byte map; the span cites content bytes.
        assert parsed.text_span.extract(captured.data).decode("utf-8") == parsed.text
        assert parsed.links == () and parsed.code_blocks == ()
        if body:
            assert (
                len(parsed.sections) == 1
                and parsed.sections[0].span.extract(captured.data).decode("utf-8") == parsed.text
            )
        else:
            assert parsed.sections == ()


def test_truncation_bounds_media_encoding_and_binding_fail_closed():
    captured = capture(b"# A\n\n# B\n", media="text/markdown")
    truncated = TextParser(ParsingSettings(max_sections=1)).parse(captured.revision, captured.data)
    assert truncated.truncated is True and len(truncated.sections) == 1
    with pytest.raises(DocumentLimitError):
        TextParser(ParsingSettings(max_elements=1)).parse(captured.revision, captured.data)
    with pytest.raises(DocumentLimitError):
        TextParser(ParsingSettings(max_input_bytes=2)).parse(captured.revision, captured.data)
    with pytest.raises(ValueError, match="media"):
        TextParser().parse(capture(b"x", media="application/json").revision, b"x")
    bad = capture(b"one")
    with pytest.raises(ValueError, match="match"):
        TextParser().parse(bad.revision, b"changed")
    with pytest.raises(ValueError, match="match"):
        TextParser().parse(bad.revision, b"two")
    latin = capture(b"x")
    with pytest.raises(ValueError, match="UTF-8"):
        TextParser().parse(latin.revision.model_copy(update={"encoding": "latin-1"}), latin.data)


def test_artifact_identity_changes_with_settings_not_content():
    captured = capture(b"# Same\n\ntext\n")
    base, changed = TextParser(), TextParser(ParsingSettings(max_sections=10))
    assert (
        base.parse(captured.revision, captured.data).parser
        != changed.parse(captured.revision, captured.data).parser
    )
    assert (
        base.parse(captured.revision, captured.data).parser
        == TextParser().parse(captured.revision, captured.data).parser
    )


def test_parsing_has_no_git_database_agent_or_model_imports():
    code = (
        "import sys\n"
        "from synirmos.parsing.text import TextParser\n"
        "for name in sys.modules:\n"
        "    assert not name.startswith(("
        "'synirmos.sources.git', 'synirmos.sources.github', 'synirmos.storage', "
        "'synirmos.processing', 'pygit2', 'gestaltdb', 'langchain_openai')), name\n"
    )
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=dict(os.environ, PYTHONPATH=str(root / "src")),
        check=True,
    )
