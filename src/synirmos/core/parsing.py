"""Framework-neutral parse results bound to immutable original-source bytes."""

from typing import Literal, Self

from pydantic import Field, StrictInt, model_validator

from .contracts import ArtifactSpec, ContractModel, NonBlank
from .documents import ContentReference, SourceSpan


class TextSection(ContractModel):
    ordinal: StrictInt = Field(ge=0)
    span: SourceSpan
    heading: str | None = None
    heading_span: SourceSpan | None = None
    level: StrictInt = Field(default=0, ge=0, le=6)
    slug: str | None = None


class TextLink(ContractModel):
    kind: Literal["link", "image"]
    label: str
    target: str
    title: str | None = None
    span: SourceSpan
    location_precision: Literal["enclosing-block"] = "enclosing-block"


class TextCodeBlock(ContractModel):
    text: str
    language: str | None = None
    span: SourceSpan


class ParsedDocument(ContractModel):
    """Structure describes source, not ontology facts, access or publication approval.

    Code text may be CommonMark-normalized; its span encloses the original block.
    The original captured bytes remain authoritative for all citations.
    """

    revision_id: NonBlank
    content: ContentReference
    parser: ArtifactSpec
    text: str
    text_span: SourceSpan
    sections: tuple[TextSection, ...] = ()
    links: tuple[TextLink, ...] = ()
    code_blocks: tuple[TextCodeBlock, ...] = ()
    truncated: bool = False

    @model_validator(mode="after")
    def source_bindings(self) -> Self:
        spans = [
            self.text_span,
            *(item.span for item in self.sections),
            *(item.span for item in self.links),
            *(item.span for item in self.code_blocks),
        ]
        spans.extend(item.heading_span for item in self.sections if item.heading_span is not None)
        if any(
            span.revision_id != self.revision_id or span.content != self.content for span in spans
        ):
            raise ValueError("Parse spans must bind this exact revision and captured content")
        for section in self.sections:
            if section.heading_span is not None and not (
                section.span.start
                <= section.heading_span.start
                <= section.heading_span.end
                <= section.span.end
            ):
                raise ValueError("Heading span must be enclosed by its section")
        return self
