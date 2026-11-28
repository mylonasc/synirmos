"""Strict UTF-8 decoding with original-byte coordinates, without normalization."""

from dataclasses import dataclass

from ..core.documents import DocumentLimitError, DocumentRevision, SourceSpan


@dataclass(frozen=True, slots=True)
class DecodedText:
    text: str
    byte_offsets: tuple[int, ...]
    revision: DocumentRevision

    def span(self, start: int, end: int) -> SourceSpan:
        if not 0 <= start <= end <= len(self.text):
            raise ValueError("Character span is outside decoded text")
        return SourceSpan(
            revision_id=self.revision.revision_id,
            content=self.revision.content,
            start=self.byte_offsets[start],
            end=self.byte_offsets[end],
        )


def decode_utf8(revision: DocumentRevision, data: bytes, *, max_bytes: int) -> DecodedText:
    """Retain CRLF/whitespace; skip only the leading UTF-8 BOM with an explicit map."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be nonnegative")
    if len(data) > max_bytes:
        raise DocumentLimitError("Text input exceeds max_bytes")
    revision.content.verify(data)
    if revision.encoding.lower() not in {"utf-8", "utf-8-sig"}:
        raise ValueError("This parser supports UTF-8 captures only")
    text = data.decode("utf-8-sig", errors="strict")
    offsets = [3 if data.startswith(b"\xef\xbb\xbf") else 0]
    for character in text:
        offsets.append(offsets[-1] + len(character.encode("utf-8")))
    return DecodedText(text, tuple(offsets), revision)
