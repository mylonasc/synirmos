"""Exact quote-to-byte-span location for agent-cited evidence.

A model quote is accepted only when it occurs exactly once in the subject
text. Zero matches mean the quote is not grounded; several matches mean the
span is ambiguous. Both cases fail closed so the agent retries with a better
quote instead of guessing offsets — substring search is never used to infer a
span silently.
"""

from __future__ import annotations

from ...core.documents import ContentMismatchError, SourceSpan
from ...core.extraction import ExtractionSubject


def locate_quote(text: str, quote: str) -> tuple[int, int]:
    """Return the unique character span of ``quote`` in ``text``.

    Raises :class:`LookupError` when the quote is absent or ambiguous.
    """
    if not quote:
        raise LookupError("evidence quote must not be empty")
    first = text.find(quote)
    if first < 0:
        raise LookupError("evidence quote does not occur in the subject text")
    if text.find(quote, first + 1) >= 0:
        raise LookupError("evidence quote is ambiguous in the subject text")
    return first, first + len(quote)


def locate_all_quotes(
    text: str, quote: str, *, max_occurrences: int = 8
) -> tuple[tuple[int, int], ...]:
    """Return all non-overlapping verbatim character spans of ``quote`` in ``text``.

    Raises :class:`LookupError` when ``quote`` is empty or absent. Caps the
    returned tuple at ``max_occurrences`` so repeated mentions stay bounded.
    """
    if not quote:
        raise LookupError("evidence quote must not be empty")
    if max_occurrences < 1:
        raise ValueError("max_occurrences must be positive")
    spans: list[tuple[int, int]] = []
    pos = 0
    step = len(quote)
    while len(spans) < max_occurrences:
        found = text.find(quote, pos)
        if found < 0:
            break
        spans.append((found, found + step))
        pos = found + step
    if not spans:
        raise LookupError("evidence quote does not occur in the subject text")
    return tuple(spans)


_SUPPORTED_ENCODINGS = frozenset({"utf-8", "utf-8-sig", "ascii", "latin-1"})


def _char_span_to_source_span(
    subject: ExtractionSubject,
    start_char: int,
    end_char: int,
) -> SourceSpan:
    encoding = subject.revision.encoding.lower()
    if encoding not in _SUPPORTED_ENCODINGS:
        raise ContentMismatchError(
            f"quote mapping requires a supported text encoding, not {subject.revision.encoding!r}"
        )
    byte_encoding = "utf-8" if encoding == "utf-8-sig" else encoding
    try:
        full_len = len(subject.text.encode(byte_encoding))
        prefix = len(subject.text[:start_char].encode(byte_encoding))
        length = len(subject.text[start_char:end_char].encode(byte_encoding))
    except UnicodeError as exc:
        raise ContentMismatchError(
            f"subject text cannot be encoded as {subject.revision.encoding!r}"
        ) from exc
    bom = (
        3
        if encoding == "utf-8-sig" and (subject.span.end - subject.span.start) == full_len + 3
        else 0
    )
    start = subject.span.start + bom + prefix
    end = start + length
    if not subject.span.start <= start < end <= subject.span.end:
        raise ContentMismatchError("located quote escapes the extraction subject")
    return SourceSpan(
        revision_id=subject.span.revision_id,
        content=subject.span.content,
        start=start,
        end=end,
    )


def evidence_span_for(subject: ExtractionSubject, quote: str) -> SourceSpan:
    """Map a verified unique model quote to original bytes inside the subject span."""
    start_char, end_char = locate_quote(subject.text, quote)
    return _char_span_to_source_span(subject, start_char, end_char)


def evidence_spans_for(
    subject: ExtractionSubject, quote: str, *, max_occurrences: int = 8
) -> tuple[SourceSpan, ...]:
    """Map one or more verbatim occurrences of ``quote`` to verified byte spans."""
    char_spans = locate_all_quotes(subject.text, quote, max_occurrences=max_occurrences)
    return tuple(_char_span_to_source_span(subject, lo, hi) for lo, hi in char_spans)
