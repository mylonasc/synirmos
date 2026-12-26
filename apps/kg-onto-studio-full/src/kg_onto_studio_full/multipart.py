"""Dependency-free bounded streaming ``multipart/form-data`` parser for FastAPI."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import unquote

if TYPE_CHECKING:
    from fastapi import Request

_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^;\s]+))', re.IGNORECASE)
_PARAM_RE = re.compile(r';\s*([a-zA-Z0-9_*.-]+)=(?:"([^"]*)"|([^;\s]*))')


class PayloadTooLargeError(ValueError):
    """Raised when a streamed upload exceeds the configured byte budget."""


@dataclass(frozen=True)
class MultipartFile:
    filename: str
    content_type: str
    data: bytes


@dataclass(frozen=True)
class MultipartForm:
    fields: dict[str, str]
    files: dict[str, MultipartFile]


def _extract_boundary(content_type: str) -> bytes:
    if not content_type.lower().startswith("multipart/form-data"):
        raise ValueError("Expected Content-Type: multipart/form-data")
    match = _BOUNDARY_RE.search(content_type)
    if not match:
        raise ValueError("Missing multipart boundary parameter")
    boundary = (match.group(1) or match.group(2) or "").strip()
    if not boundary:
        raise ValueError("Empty multipart boundary parameter")
    return boundary.encode("latin-1")


def _parse_headers(raw_headers: bytes) -> dict[str, str]:
    headers: dict[str, str] = {}
    for line in raw_headers.decode("latin-1").split("\r\n"):
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        headers[key.strip().lower()] = value.strip()
    return headers


def _parse_disposition(header_value: str) -> tuple[str | None, str | None]:
    name: str | None = None
    filename: str | None = None
    filename_star: str | None = None
    for match in _PARAM_RE.finditer(header_value):
        key = match.group(1).lower()
        val = match.group(2) if match.group(2) is not None else match.group(3)
        if key == "name":
            name = val
        elif key == "filename":
            filename = val
        elif key == "filename*":
            parts = val.split("''", 1)
            filename_star = unquote(parts[1] if len(parts) == 2 else val)
    return name, filename_star or filename


async def parse_multipart_chunks(
    chunks: AsyncIterator[bytes],
    *,
    content_type: str,
    max_file_bytes: int,
    max_field_bytes: int = 64 * 1024,
    max_parts: int = 32,
) -> MultipartForm:
    """Parse a ``multipart/form-data`` stream with strict mid-stream size bounds."""
    boundary = _extract_boundary(content_type)
    opening = b"--" + boundary
    delimiter = b"\r\n--" + boundary
    max_total_bytes = max_file_bytes + max_parts * max_field_bytes + 65_536

    buf = bytearray()
    total_read = 0
    fields: dict[str, str] = {}
    files: dict[str, MultipartFile] = {}
    parts_seen = 0

    state = "preamble"
    current_name: str | None = None
    current_filename: str | None = None
    current_ctype: str = "application/octet-stream"
    current_body = bytearray()
    finished = False

    def _finish_part() -> None:
        nonlocal parts_seen
        if current_name is None:
            return
        parts_seen += 1
        if parts_seen > max_parts:
            raise ValueError(f"Multipart upload exceeds {max_parts} parts")
        if current_filename is not None:
            files[current_name] = MultipartFile(
                filename=current_filename,
                content_type=current_ctype,
                data=bytes(current_body),
            )
        else:
            fields[current_name] = bytes(current_body).decode("utf-8")

    def _append_body(data: bytes | bytearray) -> None:
        if not data:
            return
        limit = max_file_bytes if current_filename is not None else max_field_bytes
        if len(current_body) + len(data) > limit:
            if current_filename is not None:
                raise PayloadTooLargeError(f"Uploaded file exceeds {max_file_bytes} bytes")
            raise ValueError(f"Form field {current_name!r} exceeds {max_field_bytes} bytes")
        current_body.extend(data)

    async for chunk in chunks:
        if not chunk:
            continue
        total_read += len(chunk)
        if total_read > max_total_bytes:
            raise PayloadTooLargeError(f"Uploaded payload exceeds {max_file_bytes} bytes")
        buf.extend(chunk)

        while not finished:
            if state == "preamble":
                idx = buf.find(opening)
                if idx < 0:
                    keep = len(opening) + 4
                    if len(buf) > keep:
                        del buf[:-keep]
                    break
                after = idx + len(opening)
                if len(buf) < after + 2:
                    break
                tail = bytes(buf[after : after + 2])
                if tail == b"--":
                    finished = True
                    del buf[: after + 2]
                    break
                if tail == b"\r\n":
                    del buf[: after + 2]
                    state = "headers"
                    continue
                # False match inside preamble; advance past opening.
                del buf[:after]
                continue

            if state == "headers":
                sep = buf.find(b"\r\n\r\n")
                if sep < 0:
                    if len(buf) > 16 * 1024:
                        raise ValueError("Multipart part headers exceed 16 KiB")
                    break
                raw_hdr = bytes(buf[:sep])
                del buf[: sep + 4]
                headers = _parse_headers(raw_hdr)
                disp = headers.get("content-disposition", "")
                current_name, current_filename = _parse_disposition(disp)
                current_ctype = headers.get("content-type", "application/octet-stream")
                current_body = bytearray()
                state = "body"
                continue

            if state == "body":
                idx = buf.find(delimiter)
                if idx >= 0:
                    after = idx + len(delimiter)
                    if len(buf) < after + 2:
                        # Flush safe bytes before the candidate delimiter and wait for 2 more bytes.
                        if idx > 0:
                            _append_body(buf[:idx])
                            del buf[:idx]
                        break
                    tail = bytes(buf[after : after + 2])
                    if tail == b"\r\n":
                        _append_body(buf[:idx])
                        _finish_part()
                        del buf[: after + 2]
                        state = "headers"
                        continue
                    if tail == b"--":
                        _append_body(buf[:idx])
                        _finish_part()
                        del buf[: after + 2]
                        finished = True
                        break
                    # Boundary prefix appeared inside body without CRLF/-- terminator.
                    _append_body(buf[:after])
                    del buf[:after]
                    continue

                # Keep enough tail bytes to catch a delimiter split across chunks.
                safe = len(buf) - (len(delimiter) + 2)
                if safe > 0:
                    _append_body(buf[:safe])
                    del buf[:safe]
                break

    if not finished:
        raise ValueError("Incomplete multipart/form-data payload")
    return MultipartForm(fields=fields, files=files)


async def parse_multipart_stream(
    request: Request,
    *,
    max_file_bytes: int,
    max_field_bytes: int = 64 * 1024,
    max_parts: int = 32,
) -> MultipartForm:
    """Stream and validate a FastAPI ``multipart/form-data`` request."""
    content_type = request.headers.get("content-type", "")
    return await parse_multipart_chunks(
        request.stream(),
        content_type=content_type,
        max_file_bytes=max_file_bytes,
        max_field_bytes=max_field_bytes,
        max_parts=max_parts,
    )
