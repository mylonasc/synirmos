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


def evidence_span_for(subject: ExtractionSubject, quote: str) -> SourceSpan:
    """Map a verified model quote to original bytes inside the subject span."""
    encoding = subject.revision.encoding.lower()
    if encoding not in ("utf-8", "utf-8-sig", "ascii"):
        raise ContentMismatchError(
            f"quote mapping requires a UTF-8 subject encoding, not {subject.revision.encoding!r}"
        )
    start_char, end_char = locate_quote(subject.text, quote)
    try:
        prefix = len(subject.text[:start_char].encode("utf-8"))
        length = len(subject.text[start_char:end_char].encode("utf-8"))
    except UnicodeError as exc:
        raise ContentMismatchError("subject text is not valid UTF-8") from exc
    start = subject.span.start + prefix
    end = start + length
    if not subject.span.start <= start < end <= subject.span.end:
        raise ContentMismatchError("located quote escapes the extraction subject")
    return SourceSpan(
        revision_id=subject.span.revision_id,
        content=subject.span.content,
        start=start,
        end=end,
    )
