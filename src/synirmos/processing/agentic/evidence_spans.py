"""Quote-to-byte-span location for agent-cited evidence.

Exact verbatim matching runs first. When exact matching finds no hit (for
example, hard-wrapped prose with ``\\n      `` indentation or typographic curly
quotes/apostrophes), deterministic whitespace-run and punctuation alignment
maps the quote back to its exact original character and UTF-8 byte range so
stored ``SourceSpan`` bytes and quotes always remain verbatim original bytes.
Zero matches and ambiguous relation quotes still fail closed with
:class:`LookupError`.
"""

from __future__ import annotations

from ...core.documents import ContentMismatchError, SourceSpan
from ...core.extraction import ExtractionSubject

_PUNCT_MAP = {
    "\u201c": '"',  # “
    "\u201d": '"',  # ”
    "\u2018": "'",  # ‘
    "\u2019": "'",  # ’
    "\u2014": "-",  # —
    "\u2013": "-",  # –
}


def _normalize_with_map(text: str) -> tuple[str, list[int], list[int]]:
    """Collapse whitespace runs and normalize typographic punctuation with an exact index map."""
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch.isspace():
            run_start = i
            while i < n and text[i].isspace():
                i += 1
            chars.append(" ")
            starts.append(run_start)
            ends.append(i)
        else:
            chars.append(_PUNCT_MAP.get(ch, ch))
            starts.append(i)
            ends.append(i + 1)
            i += 1
    return "".join(chars), starts, ends


def _normalize_quote(quote: str) -> str:
    norm, _, _ = _normalize_with_map(quote)
    return norm.strip()


def _locate_normalized(
    text: str, quote: str, *, max_occurrences: int
) -> tuple[tuple[int, int], ...]:
    norm_quote = _normalize_quote(quote)
    if not norm_quote:
        return ()
    norm_text, starts, ends = _normalize_with_map(text)
    spans: list[tuple[int, int]] = []
    pos = 0
    step = len(norm_quote)
    while len(spans) < max_occurrences:
        found = norm_text.find(norm_quote, pos)
        if found < 0:
            break
        orig_start = starts[found]
        orig_end = ends[found + step - 1]
        spans.append((orig_start, orig_end))
        pos = found + step
    return tuple(spans)


def locate_quote(text: str, quote: str) -> tuple[int, int]:
    """Return the unique character span of ``quote`` in ``text``.

    Tries exact substring matching first, then whitespace/typography-aligned
    matching back to exact original offsets. Raises :class:`LookupError` when
    the quote is absent or ambiguous.
    """
    if not quote:
        raise LookupError("evidence quote must not be empty")
    first = text.find(quote)
    if first >= 0:
        if text.find(quote, first + 1) >= 0:
            raise LookupError("evidence quote is ambiguous in the subject text")
        return first, first + len(quote)
    aligned = _locate_normalized(text, quote, max_occurrences=2)
    if not aligned:
        raise LookupError("evidence quote does not occur in the subject text")
    if len(aligned) > 1:
        raise LookupError("evidence quote is ambiguous in the subject text")
    return aligned[0]


def locate_all_quotes(
    text: str, quote: str, *, max_occurrences: int = 8
) -> tuple[tuple[int, int], ...]:
    """Return all non-overlapping verbatim character spans of ``quote`` in ``text``.

    Tries exact substring matching first, then whitespace/typography-aligned
    matching back to exact original offsets. Raises :class:`LookupError` when
    ``quote`` is empty or absent.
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
    if spans:
        return tuple(spans)
    aligned = _locate_normalized(text, quote, max_occurrences=max_occurrences)
    if not aligned:
        raise LookupError("evidence quote does not occur in the subject text")
    return aligned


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


def evidence_span_and_quote_for(subject: ExtractionSubject, quote: str) -> tuple[SourceSpan, str]:
    """Map a unique quote to its exact ``SourceSpan`` and verbatim original substring."""
    start_char, end_char = locate_quote(subject.text, quote)
    return _char_span_to_source_span(subject, start_char, end_char), subject.text[
        start_char:end_char
    ]


def evidence_spans_and_quotes_for(
    subject: ExtractionSubject, quote: str, *, max_occurrences: int = 8
) -> tuple[tuple[SourceSpan, str], ...]:
    """Map one or more occurrences of ``quote`` to exact ``(SourceSpan, verbatim_text)`` pairs."""
    char_spans = locate_all_quotes(subject.text, quote, max_occurrences=max_occurrences)
    return tuple(
        (_char_span_to_source_span(subject, lo, hi), subject.text[lo:hi]) for lo, hi in char_spans
    )


def evidence_span_for(subject: ExtractionSubject, quote: str) -> SourceSpan:
    """Map a verified unique model quote to original bytes inside the subject span."""
    span, _ = evidence_span_and_quote_for(subject, quote)
    return span


def evidence_spans_for(
    subject: ExtractionSubject, quote: str, *, max_occurrences: int = 8
) -> tuple[SourceSpan, ...]:
    """Map one or more verbatim occurrences of ``quote`` to verified byte spans."""
    return tuple(
        span
        for span, _ in evidence_spans_and_quotes_for(
            subject, quote, max_occurrences=max_occurrences
        )
    )
