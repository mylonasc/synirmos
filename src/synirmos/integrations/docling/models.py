"""Typed configuration, document models, and errors for the Docling integration."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from ...core.contracts import SHA256, ArtifactSpec, NonBlank, json_fingerprint

DEFAULT_DOCLING_URL = "http://127.0.0.1:5001"
DOCLING_DOCKER_COMMAND = "docker run -p 5001:5001 ghcr.io/docling-project/docling-serve-cpu"
DOCLING_ARTIFACT_IMPLEMENTATION = "synirmos.integrations.docling"
DOCLING_ARTIFACT_VERSION = "docling-serve-v1"
# Bump whenever parse_docling_document or DoclingConversionResult normalization changes
# so content-addressed local caches invalidate cleanly.
DOCLING_WRAPPER_CACHE_VERSION = "1"

DoclingOutputFormat = Literal["md", "json", "html", "text", "doctags"]
DoclingTableMode = Literal["fast", "accurate"]
DoclingImageExportMode = Literal["placeholder", "embedded", "referenced"]
DoclingChunkStrategy = Literal["hybrid", "hierarchical"]

__all__ = [
    "DEFAULT_DOCLING_URL",
    "DOCLING_ARTIFACT_IMPLEMENTATION",
    "DOCLING_ARTIFACT_VERSION",
    "DOCLING_DOCKER_COMMAND",
    "DOCLING_WRAPPER_CACHE_VERSION",
    "DoclingBoundingBox",
    "DoclingChunk",
    "DoclingChunkOptions",
    "DoclingChunkStrategy",
    "DoclingConnectionError",
    "DoclingConversionError",
    "DoclingConversionResult",
    "DoclingConvertOptions",
    "DoclingError",
    "DoclingImageExportMode",
    "DoclingOutputFormat",
    "DoclingPage",
    "DoclingPicture",
    "DoclingSection",
    "DoclingServeConfig",
    "DoclingSizeLimitError",
    "DoclingTable",
    "DoclingTableMode",
]


class DoclingError(RuntimeError):
    """Base error for Docling client, conversion, and chunking failures."""


class DoclingConnectionError(DoclingError):
    """Raised when the configured ``docling-serve`` endpoint cannot be reached."""


class DoclingSizeLimitError(DoclingError, ValueError):
    """Raised when an input file or payload exceeds ``max_file_bytes``."""


class DoclingConversionError(DoclingError):
    """Raised when ``docling-serve`` rejects a request or fails conversion."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        errors: tuple[str, ...] = (),
    ) -> None:
        self.status_code = status_code
        self.errors = errors
        super().__init__(message)


class DoclingServeConfig(BaseModel):
    """Connection and safety settings for a ``docling-serve`` HTTP server.

    Constructing this model performs no network I/O. Credentials wrapped in
    :class:`pydantic.SecretStr` are never included in fingerprints or reprs.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str = DEFAULT_DOCLING_URL
    api_key: SecretStr | None = None
    timeout_seconds: float = Field(default=120.0, gt=0.0)
    max_file_bytes: int = Field(default=50 * 1024 * 1024, ge=1)
    allow_remote_urls: bool = False

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        return cleaned

    @classmethod
    def from_env(
        cls,
        *,
        env: Mapping[str, str] | None = None,
        **overrides: Any,
    ) -> Self:
        """Build a config from ``DOCLING_SERVE_URL`` and ``DOCLING_SERVE_API_KEY``."""
        source = os.environ if env is None else env
        data: dict[str, Any] = {}
        if url := source.get("DOCLING_SERVE_URL", "").strip():
            data["base_url"] = url
        if key := source.get("DOCLING_SERVE_API_KEY", "").strip():
            data["api_key"] = SecretStr(key)
        data.update(overrides)
        return cls.model_validate(data)

    def auth_headers(self) -> dict[str, str]:
        """Return HTTP authentication headers without exposing secrets elsewhere."""
        if self.api_key is None:
            return {}
        return {"X-Api-Key": self.api_key.get_secret_value()}


class DoclingConvertOptions(BaseModel):
    """Deterministic conversion options forwarded to ``docling-serve``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    to_formats: tuple[DoclingOutputFormat, ...] = ("md", "json")
    from_formats: tuple[str, ...] | None = None
    do_ocr: bool = True
    force_ocr: bool = False
    ocr_engine: str | None = None
    ocr_lang: tuple[str, ...] | None = None
    pdf_backend: str | None = None
    table_mode: DoclingTableMode = "fast"
    do_table_structure: bool = True
    image_export_mode: DoclingImageExportMode = "placeholder"
    abort_on_error: bool = False

    @field_validator("to_formats")
    @classmethod
    def _non_empty_formats(
        cls,
        value: tuple[DoclingOutputFormat, ...],
    ) -> tuple[DoclingOutputFormat, ...]:
        deduped = tuple(dict.fromkeys(value))
        if not deduped:
            raise ValueError("to_formats must include at least one output format")
        return deduped

    def to_form_data(self) -> dict[str, str | list[str]]:
        """Serialize options as ``httpx`` multipart form data."""
        fields: dict[str, str | list[str]] = {
            "to_formats": list(self.to_formats),
            "do_ocr": _bool_str(self.do_ocr),
            "force_ocr": _bool_str(self.force_ocr),
            "table_mode": self.table_mode,
            "do_table_structure": _bool_str(self.do_table_structure),
            "image_export_mode": self.image_export_mode,
            "abort_on_error": _bool_str(self.abort_on_error),
        }
        if self.from_formats is not None:
            fields["from_formats"] = list(self.from_formats)
        if self.ocr_engine is not None:
            fields["ocr_engine"] = self.ocr_engine
        if self.ocr_lang is not None:
            fields["ocr_lang"] = list(self.ocr_lang)
        if self.pdf_backend is not None:
            fields["pdf_backend"] = self.pdf_backend
        return fields

    def to_json_options(self) -> dict[str, Any]:
        """Serialize options as a JSON object for ``/v1/convert/source``."""
        payload: dict[str, Any] = {
            "to_formats": list(self.to_formats),
            "do_ocr": self.do_ocr,
            "force_ocr": self.force_ocr,
            "table_mode": self.table_mode,
            "do_table_structure": self.do_table_structure,
            "image_export_mode": self.image_export_mode,
            "abort_on_error": self.abort_on_error,
        }
        if self.from_formats is not None:
            payload["from_formats"] = list(self.from_formats)
        if self.ocr_engine is not None:
            payload["ocr_engine"] = self.ocr_engine
        if self.ocr_lang is not None:
            payload["ocr_lang"] = list(self.ocr_lang)
        if self.pdf_backend is not None:
            payload["pdf_backend"] = self.pdf_backend
        return payload

    def options_fingerprint(self) -> SHA256:
        """Compute a credential-free SHA-256 fingerprint of conversion options."""
        return json_fingerprint(self.to_json_options())

    def artifact_spec(self, *, version: str = DOCLING_ARTIFACT_VERSION) -> ArtifactSpec:
        """Describe this conversion configuration as a Synirmos :class:`ArtifactSpec`."""
        return ArtifactSpec(
            implementation=DOCLING_ARTIFACT_IMPLEMENTATION,
            implementation_version=version,
            config_fingerprint=self.options_fingerprint(),
        )


class DoclingChunkOptions(BaseModel):
    """Options for ``docling-serve`` hybrid or hierarchical document chunking."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy: DoclingChunkStrategy = "hybrid"
    max_tokens: int | None = Field(default=512, ge=1)
    merge_peers: bool = True
    include_raw_text: bool = False
    convert: DoclingConvertOptions | None = None

    def to_form_data(self) -> dict[str, str | list[str]]:
        """Serialize chunker options as ``httpx`` multipart form data."""
        fields: dict[str, str | list[str]] = {}
        if self.convert is not None:
            for key, value in self.convert.to_form_data().items():
                if key != "to_formats":
                    fields[key] = value
        if self.strategy == "hybrid":
            if self.max_tokens is not None:
                fields["chunking_max_tokens"] = str(self.max_tokens)
            fields["chunking_merge_peers"] = _bool_str(self.merge_peers)
        fields["chunking_include_raw_text"] = _bool_str(self.include_raw_text)
        return fields

    def options_fingerprint(self) -> SHA256:
        """Compute a credential-free SHA-256 fingerprint of chunking options."""
        payload: dict[str, Any] = {
            "strategy": self.strategy,
            "max_tokens": self.max_tokens,
            "merge_peers": self.merge_peers,
            "include_raw_text": self.include_raw_text,
        }
        if self.convert is not None:
            payload["convert"] = self.convert.to_json_options()
        return json_fingerprint(payload)

    def artifact_spec(self, *, version: str = DOCLING_ARTIFACT_VERSION) -> ArtifactSpec:
        """Describe this chunking configuration as a Synirmos :class:`ArtifactSpec`."""
        return ArtifactSpec(
            implementation=f"{DOCLING_ARTIFACT_IMPLEMENTATION}.chunker.{self.strategy}",
            implementation_version=version,
            config_fingerprint=self.options_fingerprint(),
        )


class DoclingBoundingBox(BaseModel):
    """Page-anchored bounding box reported in Docling ``prov`` records."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    page: int = Field(ge=1)
    left: float
    top: float
    right: float
    bottom: float
    coord_origin: str | None = None

    def locator(self, item_ref: str | None = None) -> str:
        """Return a stable human-readable native locator for this layout box."""
        box = (
            f"page:{self.page}:bbox:"
            f"{self.left:.1f},{self.top:.1f},{self.right:.1f},{self.bottom:.1f}"
        )
        return f"{item_ref}@{box}" if item_ref else box

    def to_metadata(self) -> dict[str, Any]:
        """Return a JSON-serializable metadata dict suitable for ``Properties``."""
        meta: dict[str, Any] = {
            "page": self.page,
            "bbox": [
                round(self.left, 2),
                round(self.top, 2),
                round(self.right, 2),
                round(self.bottom, 2),
            ],
        }
        if self.coord_origin is not None:
            meta["coord_origin"] = self.coord_origin
        return meta


class DoclingPage(BaseModel):
    """Page dimensions reported in ``DoclingDocument.pages``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    page_no: int = Field(ge=1)
    width: float | None = None
    height: float | None = None


class DoclingSection(BaseModel):
    """Logical section grouped from Docling headings and following body text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: NonBlank
    heading: NonBlank
    level: int = Field(default=1, ge=1)
    text: str = ""
    pages: tuple[int, ...] = ()
    bboxes: tuple[DoclingBoundingBox, ...] = ()


class DoclingTable(BaseModel):
    """Structured table extracted from ``DoclingDocument.tables``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: NonBlank
    headers: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    markdown: str = ""
    caption: str | None = None
    pages: tuple[int, ...] = ()
    bboxes: tuple[DoclingBoundingBox, ...] = ()


class DoclingPicture(BaseModel):
    """Figure or picture item extracted from ``DoclingDocument.pictures``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: NonBlank
    caption: str | None = None
    pages: tuple[int, ...] = ()
    bboxes: tuple[DoclingBoundingBox, ...] = ()


class DoclingChunk(BaseModel):
    """Structure-aware chunk returned by ``/v1/chunk/{hybrid,hierarchical}/file``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    index: int = Field(ge=0)
    text: NonBlank
    raw_text: str | None = None
    headings: tuple[str, ...] = ()
    pages: tuple[int, ...] = ()
    num_tokens: int | None = Field(default=None, ge=0)
    doc_items: tuple[str, ...] = ()
    filename: str | None = None

    @property
    def locator(self) -> str:
        """Return a deterministic native locator anchored to pages and chunk index."""
        if self.pages:
            page_part = ",".join(str(p) for p in self.pages)
            return f"chunk:{self.index}:pages:{page_part}"
        return f"chunk:{self.index}"


class DoclingConversionResult(BaseModel):
    """Structured result of converting a document via ``docling-serve``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    filename: NonBlank
    status: NonBlank
    markdown: str | None = None
    text: str | None = None
    html: str | None = None
    doctags: str | None = None
    raw_json: dict[str, Any] | None = None
    pages: tuple[DoclingPage, ...] = ()
    sections: tuple[DoclingSection, ...] = ()
    tables: tuple[DoclingTable, ...] = ()
    pictures: tuple[DoclingPicture, ...] = ()
    errors: tuple[str, ...] = ()
    processing_time: float | None = None
    content_digest: SHA256 | None = None
    artifact: ArtifactSpec


def _bool_str(value: bool) -> str:
    return "true" if value else "false"
