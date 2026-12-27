"""Opt-in local content-addressed cache for ``docling-serve`` conversion results.

Entries are indexed by the immutable input-byte SHA-256 digest, the normalized
:class:`DoclingConvertOptions` fingerprint, the Synirmos Docling wrapper/parser
version, and an optional ``docling-serve`` server version tag.  Run-specific
parameters (``run_id``, ontology, extractor, ``max_pages_per_batch``) are
intentionally excluded so re-extracting the same document with a new ontology
or extractor skips the HTTP conversion round-trip cleanly.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4

from ...core.contracts import SHA256, json_fingerprint
from ...core.logging import get_logger
from .models import (
    DOCLING_ARTIFACT_IMPLEMENTATION,
    DOCLING_ARTIFACT_VERSION,
    DOCLING_WRAPPER_CACHE_VERSION,
    DoclingConversionResult,
    DoclingConvertOptions,
)

_LOGGER = get_logger(__name__)

__all__ = [
    "DoclingConversionCache",
    "docling_conversion_cache_key",
]


def docling_conversion_cache_key(
    content_digest: str,
    options: DoclingConvertOptions,
    *,
    wrapper_version: str = DOCLING_WRAPPER_CACHE_VERSION,
    artifact_implementation: str = DOCLING_ARTIFACT_IMPLEMENTATION,
    artifact_version: str = DOCLING_ARTIFACT_VERSION,
    server_version: str | None = None,
) -> SHA256:
    """Compute a deterministic, credential-free cache key for one conversion."""
    payload: dict[str, Any] = {
        "content_digest": content_digest,
        "options_fingerprint": options.options_fingerprint(),
        "artifact_implementation": artifact_implementation,
        "artifact_version": artifact_version,
        "wrapper_version": wrapper_version,
    }
    if server_version is not None:
        cleaned = server_version.strip()
        if cleaned:
            payload["server_version"] = cleaned
    return json_fingerprint(payload)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class DoclingConversionCache:
    """Thread-safe, atomic, content-addressed local cache for Docling conversions.

    By default, only clean conversions (``status == "success"`` with no errors)
    are persisted so partial/GPU-OOM conversions never poison future runs.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        wrapper_version: str = DOCLING_WRAPPER_CACHE_VERSION,
        server_version: str | None = None,
        cache_partial: bool = False,
    ) -> None:
        self._root = Path(root)
        self._wrapper_version = wrapper_version.strip() or DOCLING_WRAPPER_CACHE_VERSION
        self._server_version = (
            server_version.strip()
            if isinstance(server_version, str) and server_version.strip()
            else None
        )
        self._cache_partial = bool(cache_partial)
        self._lock = Lock()
        self._hits = 0
        self._misses = 0
        self._stores = 0
        self._skipped = 0

    @property
    def root(self) -> Path:
        return self._root

    @property
    def wrapper_version(self) -> str:
        return self._wrapper_version

    @property
    def server_version(self) -> str | None:
        return self._server_version

    def key_for(self, content_digest: str, options: DoclingConvertOptions) -> SHA256:
        """Return the content-addressed cache key for ``(content_digest, options)``."""
        return docling_conversion_cache_key(
            content_digest,
            options,
            wrapper_version=self._wrapper_version,
            server_version=self._server_version,
        )

    def _entry_path(self, key: str) -> Path:
        return self._root / f"{key}.json"

    def get(
        self,
        content_digest: str,
        options: DoclingConvertOptions,
        *,
        filename: str | None = None,
    ) -> DoclingConversionResult | None:
        """Look up a cached conversion result, returning ``None`` on miss or mismatch."""
        key = self.key_for(content_digest, options)
        path = self._entry_path(key)
        if not path.is_file():
            with self._lock:
                self._misses += 1
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if (
                not isinstance(raw, dict)
                or raw.get("cache_key") != key
                or raw.get("wrapper_version") != self._wrapper_version
                or raw.get("content_digest") != content_digest
            ):
                with self._lock:
                    self._misses += 1
                return None
            result = DoclingConversionResult.model_validate(raw["result"])
            if result.content_digest != content_digest:
                with self._lock:
                    self._misses += 1
                return None
        except (OSError, ValueError, TypeError, KeyError) as exc:
            _LOGGER.debug("Ignoring unreadable Docling cache entry %s: %s", path.name, exc)
            with self._lock:
                self._misses += 1
            return None

        if filename and filename.strip() and result.filename != filename.strip():
            result = result.model_copy(update={"filename": filename.strip()})
        with self._lock:
            self._hits += 1
        return result

    def put(
        self,
        content_digest: str,
        options: DoclingConvertOptions,
        result: DoclingConversionResult,
    ) -> bool:
        """Persist a conversion result if healthy; return ``True`` when stored."""
        status = result.status.strip().lower()
        is_clean_success = status == "success" and not result.errors
        is_allowed_partial = self._cache_partial and status == "partial_success"
        if not (is_clean_success or is_allowed_partial):
            with self._lock:
                self._skipped += 1
            _LOGGER.debug(
                "Skipping Docling cache write for %r (status=%s, errors=%d)",
                result.filename,
                result.status,
                len(result.errors),
            )
            return False

        if result.content_digest != content_digest:
            result = result.model_copy(update={"content_digest": content_digest})

        key = self.key_for(content_digest, options)
        envelope: dict[str, Any] = {
            "cache_key": key,
            "content_digest": content_digest,
            "options_fingerprint": options.options_fingerprint(),
            "artifact_implementation": DOCLING_ARTIFACT_IMPLEMENTATION,
            "artifact_version": DOCLING_ARTIFACT_VERSION,
            "wrapper_version": self._wrapper_version,
            "server_version": self._server_version,
            "cached_at": datetime.now(UTC).isoformat(),
            "result": result.model_dump(mode="json"),
        }
        with self._lock:
            _write_json_atomic(self._entry_path(key), envelope)
            self._stores += 1
        return True

    def invalidate(self, content_digest: str, options: DoclingConvertOptions) -> bool:
        """Remove one cached conversion entry if present."""
        path = self._entry_path(self.key_for(content_digest, options))
        with self._lock:
            if path.is_file():
                path.unlink()
                return True
            return False

    def clear(self) -> int:
        """Delete all cached JSON conversion entries in this cache directory."""
        removed = 0
        with self._lock:
            if not self._root.is_dir():
                return 0
            for item in self._root.glob("*.json"):
                try:
                    item.unlink()
                    removed += 1
                except OSError:
                    continue
        return removed

    def stats(self) -> dict[str, int]:
        """Return cache counters and current on-disk entry count."""
        with self._lock:
            entries = len(list(self._root.glob("*.json"))) if self._root.is_dir() else 0
            return {
                "entries": entries,
                "hits": self._hits,
                "misses": self._misses,
                "stores": self._stores,
                "skipped": self._skipped,
            }
