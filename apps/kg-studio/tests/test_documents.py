"""Document capture, parsing, chunking and geometry."""

from __future__ import annotations

from kg_studio.documents import create_document


def test_chunks_stay_inside_the_source_and_cover_it() -> None:
    text = (
        "# Title\n\nFirst paragraph with Ame\u0301lie and \U0001f600 emoji.\n\nSecond paragraph.\n"
    )
    document = create_document(text, title="Unicode", media_type="text/markdown")

    assert document.text == text
    assert document.chunks
    assert document.chunks[0].char_start == 0
    for chunk in document.chunks:
        assert 0 <= chunk.char_start < chunk.char_end <= len(text)
        assert chunk.text == text[chunk.char_start : chunk.char_end]
    assert document.chunks[-1].char_end >= len(text) - 1


def test_byte_and_character_ranges_round_trip() -> None:
    text = "Zo\u00eb meets \u674e\u96f7 in Z\u00fcrich."
    document = create_document(text, title="Round trip", media_type="text/plain")

    for needle in ("Zo\u00eb", "\u674e\u96f7", "Z\u00fcrich"):
        char_start = text.index(needle)
        char_end = char_start + len(needle)
        byte_start, byte_end = document.byte_range(char_start, char_end)
        assert document.char_range(byte_start, byte_end) == (char_start, char_end)
        assert document.data[byte_start:byte_end].decode("utf-8") == needle


def test_blank_documents_are_rejected() -> None:
    try:
        create_document("   \n\n", title="Blank", media_type="text/plain")
    except ValueError as exc:
        assert "blank" in str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("blank text should not be accepted")
