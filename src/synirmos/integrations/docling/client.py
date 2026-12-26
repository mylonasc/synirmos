"""HTTP client wrapper for a local or remote ``docling-serve`` instance."""

from __future__ import annotations

import mimetypes
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Self

import httpx

from ...core.contracts import content_digest
from ...core.logging import get_logger, log_stage
from .cache import DoclingConversionCache
from .document import parse_docling_document
from .models import (
    DOCLING_DOCKER_COMMAND,
    DoclingChunk,
    DoclingChunkOptions,
    DoclingConnectionError,
    DoclingConversionError,
    DoclingConversionResult,
    DoclingConvertOptions,
    DoclingError,
    DoclingServeConfig,
    DoclingSizeLimitError,
)

_LOGGER = get_logger(__name__)

_MEDIA_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".html": "text/html",
    ".htm": "text/html",
    ".md": "text/markdown",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".webp": "image/webp",
}

__all__ = ["DoclingServeClient"]


class DoclingServeClient:
    """Explicit, bounded HTTP client for ``docling-serve`` (CPU or GPU).

    Instantiating :class:`DoclingServeClient` performs **no network I/O**.
    For local CPU inference, run::

        docker run -p 5001:5001 ghcr.io/docling-project/docling-serve-cpu
    """

    def __init__(
        self,
        config: DoclingServeConfig | None = None,
        *,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        cache: DoclingConversionCache | Path | str | None = None,
    ) -> None:
        if client is not None and transport is not None:
            raise ValueError("Pass either client or transport, not both")
        self._config = DoclingServeConfig() if config is None else config
        self._owns_client = client is None
        self._cache: DoclingConversionCache | None = (
            cache
            if isinstance(cache, DoclingConversionCache) or cache is None
            else DoclingConversionCache(cache)
        )
        self._last_conversion_cached = False
        self._client = (
            client
            if client is not None
            else httpx.Client(
                base_url=self._config.base_url,
                timeout=self._config.timeout_seconds,
                headers=self._config.auth_headers(),
                transport=transport,
            )
        )

    @property
    def config(self) -> DoclingServeConfig:
        """Return the immutable server configuration."""
        return self._config

    @property
    def cache(self) -> DoclingConversionCache | None:
        """Return the opt-in local conversion cache, if configured."""
        return self._cache

    @property
    def last_conversion_cached(self) -> bool:
        """Return ``True`` if the most recent conversion call was served from cache."""
        return self._last_conversion_cached

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying ``httpx.Client`` when owned by this wrapper."""
        if self._owns_client:
            self._client.close()

    def health(self) -> dict[str, Any]:
        """Query ``GET /health`` on the configured ``docling-serve`` instance."""
        with log_stage("integrations.docling", operation="health"):
            response = self._send("GET", "/health")
            payload = _parse_json_object(response, operation="health")
            return payload

    def is_available(self) -> bool:
        """Return ``True`` if ``docling-serve`` responds cleanly on ``/health``."""
        try:
            payload = self.health()
        except DoclingError:
            return False
        status = str(payload.get("status", "ok")).lower()
        return status in {"ok", "healthy", "ready"}

    def convert_bytes(
        self,
        data: bytes,
        *,
        filename: str = "document.pdf",
        media_type: str | None = None,
        options: DoclingConvertOptions | None = None,
        use_cache: bool = True,
    ) -> DoclingConversionResult:
        """Convert in-memory document bytes via ``POST /v1/convert/file``."""
        if not isinstance(data, bytes):
            raise TypeError("data must be bytes")
        if not data:
            raise ValueError("data must not be empty")
        if len(data) > self._config.max_file_bytes:
            raise DoclingSizeLimitError(
                f"Input payload ({len(data)} bytes) exceeds max_file_bytes "
                f"({self._config.max_file_bytes})"
            )
        clean_name = _clean_filename(filename)
        resolved_options = DoclingConvertOptions() if options is None else options
        resolved_media = media_type or _guess_media_type(clean_name)
        digest = content_digest(data)

        if self._cache is not None and use_cache:
            cached = self._cache.get(digest, resolved_options, filename=clean_name)
            if cached is not None:
                self._last_conversion_cached = True
                _LOGGER.info(
                    "Docling conversion cache hit for %r (%d page(s), digest=%s)",
                    clean_name,
                    len(cached.pages),
                    digest[:16],
                )
                return cached

        self._last_conversion_cached = False
        with log_stage("integrations.docling", operation="convert_bytes", filename=clean_name):
            response = self._send(
                "POST",
                "/v1/convert/file",
                data=resolved_options.to_form_data(),
                files={"files": (clean_name, data, resolved_media)},
            )
            payload = _parse_json_object(response, operation="convert_bytes")
            result = _build_conversion_result(
                payload,
                fallback_filename=clean_name,
                digest=digest,
                options=resolved_options,
            )
            if self._cache is not None:
                self._cache.put(digest, resolved_options, result)
            return result

    def convert_file(
        self,
        path: str | Path,
        *,
        media_type: str | None = None,
        options: DoclingConvertOptions | None = None,
        use_cache: bool = True,
    ) -> DoclingConversionResult:
        """Read one explicit local file and convert it via ``POST /v1/convert/file``."""
        file_path, data = self._read_local_file(path)
        return self.convert_bytes(
            data,
            filename=file_path.name,
            media_type=media_type or _guess_media_type(file_path.name),
            options=options,
            use_cache=use_cache,
        )

    def pdf_to_markdown(
        self,
        source: str | Path | bytes,
        *,
        filename: str = "document.pdf",
        options: DoclingConvertOptions | None = None,
    ) -> str:
        """Convert a PDF (file path or raw bytes) directly to Markdown text."""
        effective = options or DoclingConvertOptions(to_formats=("md",))
        if "md" not in effective.to_formats:
            effective = effective.model_copy(update={"to_formats": ("md", *effective.to_formats)})
        if isinstance(source, bytes):
            result = self.convert_bytes(
                source,
                filename=filename,
                media_type="application/pdf",
                options=effective,
            )
        else:
            result = self.convert_file(source, media_type="application/pdf", options=effective)
        if result.markdown is None:
            raise DoclingConversionError(
                f"docling-serve did not return md_content for {result.filename!r}",
                errors=result.errors,
            )
        return result.markdown

    def convert_url(
        self,
        url: str,
        *,
        options: DoclingConvertOptions | None = None,
    ) -> DoclingConversionResult:
        """Convert a remote HTTP(S) document via ``POST /v1/convert/source``.

        Requires ``DoclingServeConfig(allow_remote_urls=True)`` so remote
        fetching stays strictly opt-in.
        """
        if not self._config.allow_remote_urls:
            raise DoclingError(
                "Remote URL conversion is disabled by default; set "
                "DoclingServeConfig(allow_remote_urls=True) to opt in explicitly"
            )
        cleaned_url = url.strip()
        if not cleaned_url.startswith(("http://", "https://")):
            raise ValueError("url must be an absolute HTTP(S) URL")
        resolved_options = DoclingConvertOptions() if options is None else options
        body = {
            "options": resolved_options.to_json_options(),
            "sources": [{"kind": "http", "url": cleaned_url}],
        }
        with log_stage("integrations.docling", operation="convert_url"):
            response = self._send("POST", "/v1/convert/source", json=body)
            payload = _parse_json_object(response, operation="convert_url")
            fallback = cleaned_url.rsplit("/", 1)[-1] or "remote-document"
            return _build_conversion_result(
                payload,
                fallback_filename=fallback,
                digest=None,
                options=resolved_options,
            )

    def chunk_bytes(
        self,
        data: bytes,
        *,
        filename: str = "document.pdf",
        media_type: str | None = None,
        options: DoclingChunkOptions | None = None,
    ) -> tuple[DoclingChunk, ...]:
        """Chunk in-memory document bytes via ``POST /v1/chunk/{strategy}/file``."""
        if not isinstance(data, bytes):
            raise TypeError("data must be bytes")
        if not data:
            raise ValueError("data must not be empty")
        if len(data) > self._config.max_file_bytes:
            raise DoclingSizeLimitError(
                f"Input payload ({len(data)} bytes) exceeds max_file_bytes "
                f"({self._config.max_file_bytes})"
            )
        clean_name = _clean_filename(filename)
        resolved_options = DoclingChunkOptions() if options is None else options
        resolved_media = media_type or _guess_media_type(clean_name)
        endpoint = f"/v1/chunk/{resolved_options.strategy}/file"

        with log_stage(
            "integrations.docling",
            operation="chunk_bytes",
            strategy=resolved_options.strategy,
            filename=clean_name,
        ):
            response = self._send(
                "POST",
                endpoint,
                data=resolved_options.to_form_data(),
                files={"files": (clean_name, data, resolved_media)},
            )
            payload = _parse_json_object(response, operation="chunk_bytes")
            return _parse_chunks(payload, fallback_filename=clean_name)

    def chunk_file(
        self,
        path: str | Path,
        *,
        media_type: str | None = None,
        options: DoclingChunkOptions | None = None,
    ) -> tuple[DoclingChunk, ...]:
        """Read one explicit local file and chunk it via ``/v1/chunk/{strategy}/file``."""
        file_path, data = self._read_local_file(path)
        return self.chunk_bytes(
            data,
            filename=file_path.name,
            media_type=media_type or _guess_media_type(file_path.name),
            options=options,
        )

    def _read_local_file(self, path: str | Path) -> tuple[Path, bytes]:
        file_path = Path(path)
        if file_path.is_symlink():
            raise ValueError(f"Expected a regular file, not a symlink: {file_path}")
        if not file_path.is_file():
            raise FileNotFoundError(f"Document file not found: {file_path}")
        size = file_path.stat().st_size
        if size > self._config.max_file_bytes:
            raise DoclingSizeLimitError(
                f"File {file_path.name!r} ({size} bytes) exceeds max_file_bytes "
                f"({self._config.max_file_bytes})"
            )
        data = file_path.read_bytes()
        if not data:
            raise ValueError(f"Document file is empty: {file_path}")
        return file_path, data

    def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = kwargs.pop("headers", None)
        merged_headers = self._config.auth_headers()
        if headers:
            merged_headers.update(headers)
        try:
            response = self._client.request(
                method,
                path,
                headers=merged_headers or None,
                **kwargs,
            )
        except httpx.TimeoutException as exc:
            _LOGGER.warning(
                "docling-serve timed out after %.1fs for %s %s: %s",
                self._config.timeout_seconds,
                method,
                path,
                exc,
            )
            raise DoclingConnectionError(
                f"docling-serve at {self._config.base_url} timed out after "
                f"{self._config.timeout_seconds:.0f}s on {path}. Large multi-page PDFs on CPU "
                f"may require a higher timeout_seconds or verifying that docling-serve is not overloaded."
            ) from exc
        except httpx.HTTPError as exc:
            _LOGGER.warning("docling-serve request failed for %s %s: %s", method, path, exc)
            raise DoclingConnectionError(
                f"Unable to reach docling-serve at {self._config.base_url} ({exc}). "
                f"Start local CPU inference with: {DOCLING_DOCKER_COMMAND}"
            ) from exc
        if response.status_code >= 400:
            detail = _extract_http_error_detail(response)
            hint = _http_error_guidance(response.status_code, path, detail)
            raise DoclingConversionError(
                f"docling-serve returned HTTP {response.status_code} for {path}: {detail}{hint}",
                status_code=response.status_code,
            )
        return response


def _parse_json_object(response: httpx.Response, *, operation: str) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise DoclingConversionError(
            f"docling-serve returned non-JSON response for {operation}",
            status_code=response.status_code,
        ) from exc
    if not isinstance(payload, dict):
        raise DoclingConversionError(
            f"docling-serve returned unexpected JSON payload type for {operation}",
            status_code=response.status_code,
        )
    return payload


def _build_conversion_result(
    payload: Mapping[str, Any],
    *,
    fallback_filename: str,
    digest: str | None,
    options: DoclingConvertOptions,
) -> DoclingConversionResult:
    status = str(payload.get("status") or "success")
    errors = _parse_errors(payload.get("errors"))
    if status.lower() == "failure":
        unique_errors = list(dict.fromkeys(errors))
        detail = "; ".join(unique_errors[:3]) if unique_errors else "conversion failed"
        if len(errors) > len(unique_errors[:3]):
            detail += f" (+{len(errors) - len(unique_errors[:3])} more error(s))"
        raise DoclingConversionError(
            f"docling-serve conversion failed for {fallback_filename!r}: {detail}",
            errors=errors,
        )
    document = payload.get("document")
    if not isinstance(document, Mapping):
        raise DoclingConversionError(
            f"docling-serve response missing 'document' object for {fallback_filename!r}",
            errors=errors,
        )
    filename = _non_blank(document.get("filename")) or fallback_filename
    raw_json = document.get("json_content")
    json_dict = dict(raw_json) if isinstance(raw_json, Mapping) else None
    pages, sections, tables, pictures = parse_docling_document(json_dict)
    processing_time = payload.get("processing_time")
    return DoclingConversionResult(
        filename=filename,
        status=status,
        markdown=_optional_str(document.get("md_content")),
        text=_optional_str(document.get("text_content")),
        html=_optional_str(document.get("html_content")),
        doctags=_optional_str(document.get("doctags_content")),
        raw_json=json_dict,
        pages=pages,
        sections=sections,
        tables=tables,
        pictures=pictures,
        errors=errors,
        processing_time=(
            float(processing_time)
            if isinstance(processing_time, (int, float)) and not isinstance(processing_time, bool)
            else None
        ),
        content_digest=digest,
        artifact=options.artifact_spec(),
    )


def _parse_chunks(
    payload: Mapping[str, Any],
    *,
    fallback_filename: str,
) -> tuple[DoclingChunk, ...]:
    raw_chunks = payload.get("chunks")
    if not isinstance(raw_chunks, Sequence) or isinstance(raw_chunks, (str, bytes)):
        raise DoclingConversionError("docling-serve chunk response missing 'chunks' list")
    chunks: list[DoclingChunk] = []
    for idx, item in enumerate(raw_chunks):
        if not isinstance(item, Mapping):
            continue
        text = _non_blank(item.get("text"))
        if text is None:
            continue
        chunk_index = item.get("chunk_index")
        resolved_index = (
            chunk_index
            if isinstance(chunk_index, int) and not isinstance(chunk_index, bool)
            else idx
        )
        headings = _string_tuple(item.get("headings"))
        pages = _int_tuple(item.get("page_numbers"))
        metadata = item.get("metadata") if isinstance(item.get("metadata"), Mapping) else {}
        doc_items = _string_tuple(item.get("doc_items") or metadata.get("doc_items"))
        num_tokens = item.get("num_tokens")
        chunks.append(
            DoclingChunk(
                index=max(resolved_index, 0),
                text=text,
                raw_text=_optional_str(item.get("raw_text")),
                headings=headings,
                pages=pages,
                num_tokens=(
                    num_tokens
                    if isinstance(num_tokens, int)
                    and not isinstance(num_tokens, bool)
                    and num_tokens >= 0
                    else None
                ),
                doc_items=doc_items,
                filename=_non_blank(item.get("filename")) or fallback_filename,
            )
        )
    return tuple(chunks)


def _parse_errors(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    messages: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            messages.append(item.strip())
        elif isinstance(item, Mapping):
            msg = item.get("error_message") or item.get("message") or str(item)
            if str(msg).strip():
                messages.append(str(msg).strip())
    return tuple(messages)


def _http_error_guidance(status_code: int, path: str, detail: str) -> str:
    lower = detail.lower()
    if status_code == 404 and "task result not found" in lower:
        return (
            " (Hint: docling-serve aborted or evicted the conversion task before producing a "
            "result—commonly caused by GPU out-of-memory on CUDA images or sync-wait timeout on "
            f"large PDFs. Check docling-serve logs or run CPU inference: {DOCLING_DOCKER_COMMAND})"
        )
    if status_code == 413:
        return " (Hint: uploaded document exceeds docling-serve's server-side payload size limit.)"
    if status_code >= 500:
        return (
            f" (Hint: docling-serve encountered an internal worker error on {path}; "
            "inspect the docling-serve container logs for details.)"
        )
    return ""


def _extract_http_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, Mapping) and "detail" in payload:
            return str(payload["detail"])
    except ValueError:
        pass
    text = response.text.strip()
    return text[:300] if text else response.reason_phrase


def _clean_filename(filename: str) -> str:
    cleaned = Path(filename).name.strip()
    if not cleaned:
        raise ValueError("filename must not be blank")
    return cleaned


def _guess_media_type(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix in _MEDIA_TYPES:
        return _MEDIA_TYPES[suffix]
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _optional_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _non_blank(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _string_tuple(value: Any) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ()
    return tuple(item.strip() for item in value if isinstance(item, str) and item.strip())


def _int_tuple(value: Any) -> tuple[int, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ()
    result: list[int] = []
    for item in value:
        if (
            isinstance(item, int)
            and not isinstance(item, bool)
            and item >= 1
            and item not in result
        ):
            result.append(item)
    return tuple(sorted(result))
