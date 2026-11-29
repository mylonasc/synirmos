"""Strict UTF-8 decoding with original-byte coordinates, without normalization."""

from dataclasses import dataclass
from importlib.metadata import version

from pydantic import Field, StrictInt

from ..core.contracts import ArtifactSpec, ContractModel, json_fingerprint
from ..core.documents import DocumentLimitError, DocumentRevision, SourceSpan
from ..core.parsing import ParsedDocument, TextCodeBlock, TextLink, TextSection
from .markdown import MarkdownParser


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


class ParsingSettings(ContractModel):
    max_input_bytes: StrictInt = Field(default=2 * 1024 * 1024, ge=1)
    max_sections: StrictInt = Field(default=500, ge=1, le=10_000)
    max_elements: StrictInt = Field(default=10_000, ge=1)


class TextParser:
    """One UTF-8 Markdown/plain-text parser, callable without a source or runtime."""

    def __init__(self, settings: ParsingSettings | None = None) -> None:
        self.settings = settings or ParsingSettings()
        self._markdown = MarkdownParser(max_sections=self.settings.max_sections)

    def parse(self, revision: DocumentRevision, data: bytes) -> ParsedDocument:
        if revision.media_type not in {"text/plain", "text/markdown"}:
            raise ValueError(
                "TextParser supports explicit text/plain and text/markdown media types"
            )
        decoded = decode_utf8(revision, data, max_bytes=self.settings.max_input_bytes)
        artifact = ArtifactSpec(
            implementation="synirmos.parsing.text:TextParser",
            implementation_version="1",
            config_fingerprint=json_fingerprint(
                {
                    "settings": self.settings.model_dump(mode="json"),
                    "library": "markdown-it-py",
                    "library_version": version("markdown-it-py"),
                    "grammar": "commonmark",
                    "media_type": revision.media_type,
                    "encoding": revision.encoding,
                    "source_map": "utf8-original-bytes-v1",
                    "link_locations": "enclosing-block",
                    "code_text": "commonmark-normalized",
                }
            ),
        )
        whole = decoded.span(0, len(decoded.text))
        if revision.media_type == "text/plain":
            return ParsedDocument(
                revision_id=revision.revision_id,
                content=revision.content,
                parser=artifact,
                text=decoded.text,
                text_span=whole,
                sections=(TextSection(ordinal=0, span=whole),) if decoded.text else (),
            )
        structure = self._markdown.parse(decoded.text)
        if (
            sum(
                map(
                    len,
                    (
                        structure.sections,
                        structure.headings,
                        structure.links,
                        structure.code_blocks,
                    ),
                )
            )
            > self.settings.max_elements
        ):
            raise DocumentLimitError("Parse structure exceeds max_elements")
        headings = {heading.offset: heading for heading in structure.headings}
        sections = []
        for section in structure.sections:
            heading = headings.get(section.start_offset)
            sections.append(
                TextSection(
                    ordinal=section.ordinal,
                    level=section.level,
                    heading=section.heading,
                    slug=section.slug,
                    span=decoded.span(section.start_offset, section.end_offset),
                    heading_span=decoded.span(heading.offset, heading.end_offset)
                    if heading
                    else None,
                )
            )
        return ParsedDocument(
            revision_id=revision.revision_id,
            content=revision.content,
            parser=artifact,
            text=decoded.text,
            text_span=whole,
            sections=tuple(sections),
            links=tuple(
                TextLink(
                    kind=link.kind,
                    label=link.text,
                    target=link.target,
                    title=link.title,
                    span=decoded.span(link.offset, link.end_offset),
                )
                for link in structure.links
            ),
            code_blocks=tuple(
                TextCodeBlock(
                    text=block.content,
                    language=block.language,
                    span=decoded.span(block.offset, block.end_offset),
                )
                for block in structure.code_blocks
            ),
            truncated=structure.sections_truncated,
        )
