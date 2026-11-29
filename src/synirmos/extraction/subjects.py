"""Pure subject composition, independent of any proposer implementation."""

from ..core.documents import DocumentRevision, SourceSpan
from ..core.extraction import ExtractionSubject
from ..core.graph import Visibility


def subject_for_span(
    revision: DocumentRevision,
    span: SourceSpan,
    text: str,
    visibility: Visibility,
    *,
    chunk_occurrence_id: str | None = None,
) -> ExtractionSubject:
    """Compose one subject; caller retains original bytes for verification."""
    return ExtractionSubject(
        revision=revision,
        span=span,
        text=text,
        visibility=visibility,
        chunk_occurrence_id=chunk_occurrence_id,
    )
