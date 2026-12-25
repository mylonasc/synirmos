"""Deterministic TypeScript/JavaScript structural enricher; never executes source.

Designed as a zero-dependency proof of the language-agnostic ``Enricher`` and
version-addressed ``FileVersion`` contract. Optional Tree-sitter adapters can
implement the exact same ``(CapturedDocument, Enricher) -> None`` signature.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from ..core.contracts import ArtifactSpec, canonical_json, json_fingerprint
from ..core.documents import DocumentLimitError, SourceSpan
from ..sources.text_document import CapturedDocument
from .enrichment import Enricher
from .ontology import emit_file_version, git_blob_oid

_MAX_INPUT_BYTES = 2 * 1024 * 1024
_TS_EXTENSIONS = frozenset({".ts", ".tsx", ".mts", ".cts"})
_JS_EXTENSIONS = frozenset({".js", ".jsx", ".mjs", ".cjs"})
_JS_MEDIA_TYPES = frozenset({"text/javascript", "application/javascript"})
_METHOD_SKIP = frozenset(
    {
        "if",
        "for",
        "while",
        "switch",
        "catch",
        "return",
        "new",
        "super",
        "function",
        "class",
        "typeof",
        "await",
        "throw",
        "else",
        "do",
        "try",
    }
)

_ARTIFACT = ArtifactSpec(
    implementation="synirmos.parsing.typescript.enrich_typescript",
    implementation_version="1",
    config_fingerprint=json_fingerprint(
        {
            "scanner": "ts-js-structural-byte-spans-v1",
            "version_addressed": True,
            "max_input_bytes": _MAX_INPUT_BYTES,
        }
    ),
)

# Byte-level regexes run on masked UTF-8 bytes so every match offset is an exact
# original-file byte span (preserving BOM and CRLF/LF offsets identically).
_IMPORT_RE = re.compile(
    rb"^[ \t]*import[ \t]+(?:type[ \t]+)?(?P<clause>[^;\r\n]+?)[ \t]+from[ \t]+"
    rb"['\"](?P<spec>[^'\"\r\n]+)['\"][ \t]*;?",
    re.MULTILINE,
)
_DECL_RE = re.compile(
    rb"^[ \t]*(?P<export>export[ \t]+(?:default[ \t]+)?)?"
    rb"(?:(?P<abstract>abstract[ \t]+)?(?P<kind>class|interface|type)[ \t]+(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)"
    rb"|(?P<async>async[ \t]+)?function[ \t]+(?P<fname>[A-Za-z_$][A-Za-z0-9_$]*))",
    re.MULTILINE,
)
_METHOD_RE = re.compile(
    rb"^[ \t]*(?:(?:public|private|protected|readonly|static|override|abstract)[ \t]+)*"
    rb"(?P<async>async[ \t]+)?(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)[ \t]*(?:<[^>\r\n]*>)?[ \t]*\(",
    re.MULTILINE,
)


def _detect_language(path: str, media_type: str) -> str:
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in _TS_EXTENSIONS or "typescript" in media_type.lower():
        return "typescript"
    if suffix in _JS_EXTENSIONS or media_type.lower() in _JS_MEDIA_TYPES:
        return "javascript"
    return "typescript"


def _blank_non_newlines(buf: bytearray, start: int, end: int) -> None:
    for idx in range(start, end):
        if buf[idx] not in (10, 13):
            buf[idx] = 32


def _advance_newline(data: bytes, idx: int, line_starts: list[int]) -> int:
    if data[idx] == 13 and idx + 1 < len(data) and data[idx + 1] == 10:
        idx += 2
    else:
        idx += 1
    line_starts.append(idx)
    return idx


def _scan_block_comment(
    data: bytes,
    out: bytearray,
    start: int,
    jsdocs: dict[int, tuple[int, int]],
    line_starts: list[int],
) -> tuple[int, bool]:
    n = len(data)
    is_jsdoc = (
        start + 2 < n and data[start + 2] == 42 and not (start + 3 < n and data[start + 3] == 47)
    )
    i = start + 2
    while i + 1 < n:
        if data[i] in (10, 13):
            i = _advance_newline(data, i, line_starts)
            continue
        if data[i] == 42 and data[i + 1] == 47:
            i += 2
            if is_jsdoc:
                jsdocs[i] = (start, i)
            _blank_non_newlines(out, start, i)
            return i, True
        i += 1
    _blank_non_newlines(out, start, n)
    return n, False


def _scan_string(
    data: bytes, out: bytearray, start: int, line_starts: list[int]
) -> tuple[int, bool]:
    n = len(data)
    quote = data[start]
    i = start + 1
    closed = False
    while i < n:
        c = data[i]
        if c == 92 and i + 1 < n:
            i += 2
            continue
        if c in (10, 13):
            i = _advance_newline(data, i, line_starts)
            continue
        if c == quote:
            i += 1
            closed = True
            break
        i += 1
    inner_end = max(start + 1, i - 1)
    if quote == 96:
        _blank_non_newlines(out, start + 1, inner_end)
    else:
        for idx in range(start + 1, inner_end):
            if out[idx] in (123, 125):
                out[idx] = 32
    return i, closed


def _scan_structure(data: bytes) -> tuple[bytes, dict[int, tuple[int, int]], list[int], bool]:
    """Mask comments and string literals with spaces while preserving byte offsets."""
    n = len(data)
    out = bytearray(data)
    jsdocs: dict[int, tuple[int, int]] = {}
    has_bom = data.startswith(b"\xef\xbb\xbf")
    i = 3 if has_bom else 0
    line_starts = [i]
    if has_bom:
        out[0:3] = b"   "
    brace_depth = 0
    balanced = True

    while i < n:
        ch = data[i]
        if ch in (10, 13):
            i = _advance_newline(data, i, line_starts)
        elif ch == 47 and i + 1 < n and data[i + 1] == 47:
            start = i
            i += 2
            while i < n and data[i] not in (10, 13):
                i += 1
            _blank_non_newlines(out, start, i)
        elif ch == 47 and i + 1 < n and data[i + 1] == 42:
            i, ok = _scan_block_comment(data, out, i, jsdocs, line_starts)
            balanced = balanced and ok
        elif ch in (34, 39, 96):
            i, ok = _scan_string(data, out, i, line_starts)
            balanced = balanced and ok
        elif ch == 123:
            brace_depth += 1
            i += 1
        elif ch == 125:
            brace_depth -= 1
            if brace_depth < 0:
                balanced = False
            i += 1
        else:
            i += 1
    return bytes(out), jsdocs, line_starts, balanced and brace_depth == 0


def _line_number(line_starts: list[int], offset: int) -> int:
    lo, hi = 0, len(line_starts) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if line_starts[mid] <= offset:
            lo = mid + 1
        else:
            hi = mid - 1
    return hi + 1


def _find_block_end(masked: bytes, open_brace: int) -> int | None:
    depth = 0
    for idx in range(open_brace, len(masked)):
        if masked[idx] == 123:
            depth += 1
        elif masked[idx] == 125:
            depth -= 1
            if depth == 0:
                return idx + 1
    return None


def _preceding_jsdoc(data: bytes, jsdocs: dict[int, tuple[int, int]], decl_start: int):
    """Return ``(start, end)`` of a JSDoc comment separated only by whitespace."""
    cursor = decl_start
    while cursor > 0 and data[cursor - 1] in (9, 10, 13, 32):
        cursor -= 1
    return jsdocs.get(cursor)


def _span(revision, start: int, end: int) -> SourceSpan:
    return SourceSpan(
        revision_id=revision.revision_id, content=revision.content, start=start, end=end
    )


def _parse_import_bindings(clause: str) -> list[tuple[str, str | None]]:
    """Return ``(imported_name, local_alias_or_none)`` pairs from an ES import clause."""
    bindings: list[tuple[str, str | None]] = []
    text = clause.strip()
    if text.startswith("* as "):
        alias = text[5:].strip()
        if alias:
            bindings.append(("*", alias))
        return bindings
    brace_start = text.find("{")
    if brace_start != -1:
        before = text[:brace_start].strip().rstrip(",").strip()
        if before:
            bindings.append(("default", before))
        brace_end = text.find("}", brace_start)
        inside = text[brace_start + 1 : brace_end if brace_end != -1 else len(text)]
        for part in inside.split(","):
            item = part.strip()
            if not item:
                continue
            if item.startswith("type "):
                item = item[5:].strip()
            if " as " in item:
                orig, alias = (piece.strip() for piece in item.split(" as ", 1))
                bindings.append((orig, alias))
            else:
                bindings.append((item, None))
        return bindings
    if text:
        bindings.append(("default", text))
    return bindings


def _emit_imports(masked: bytes, revision, owner: str, path: str, lang: str, out: Enricher) -> None:
    for match in _IMPORT_RE.finditer(masked):
        clause = match.group("clause").decode("utf-8")
        spec = match.group("spec").decode("utf-8")
        span = _span(revision, match.start(), match.end())
        for imported, alias in _parse_import_bindings(clause):
            scope_path = path if spec.startswith(".") else None
            key = canonical_json([lang, scope_path, spec, imported])
            locator = f"import:{key}"
            ref = out.entity(
                "ImportReference",
                key=key,
                evidence=locator,
                metadata={"language": lang, "specifier": spec, "name": imported},
            )
            out.relate(
                owner,
                "IMPORTS",
                ref,
                evidence=span,
                key=canonical_json(["alias", alias]),
                metadata={"alias": alias},
            )


def _top_level_depths(masked: bytes) -> list[int]:
    depths = [0] * len(masked)
    depth = 0
    for idx, ch in enumerate(masked):
        depths[idx] = depth
        if ch == 123:
            depth += 1
        elif ch == 125 and depth > 0:
            depth -= 1
    return depths


def enrich_typescript(source: CapturedDocument, out: Enricher) -> None:
    """Emit version-addressed TypeScript/JavaScript symbols, imports and JSDoc spans."""
    revision, data = source.revision, source.data
    out.describe_parser(_ARTIFACT)
    if len(data) > _MAX_INPUT_BYTES:
        raise DocumentLimitError("TypeScript parser accepts at most 2 MiB per capture")
    if revision.encoding.lower() not in {"utf-8", "utf-8-sig"}:
        raise ValueError("TypeScript enrichment expects UTF-8 source")
    path = revision.document.key.native_key
    lang = _detect_language(path, revision.media_type)
    blob_oid = git_blob_oid(data)
    _, version = emit_file_version(out, path, blob_oid)
    try:
        data.decode("utf-8-sig")
    except UnicodeDecodeError:
        out.note("typescript-encoding")
        return
    masked, jsdocs, line_starts, balanced = _scan_structure(data)
    if not balanced:
        out.note("typescript-syntax")
        return

    _emit_imports(masked, revision, version, path, lang, out)
    depths = _top_level_depths(masked)
    seen: dict[str, int] = {}

    for match in _DECL_RE.finditer(masked):
        if depths[match.start()] != 0:
            continue
        exported = match.group("export") is not None
        kind_raw = match.group("kind")
        if kind_raw is not None:
            kind = kind_raw.decode("ascii")
            name = match.group("name").decode("utf-8")
            is_async = False
            label = {"class": "Class", "interface": "Interface", "type": "TypeAlias"}[kind]
        else:
            name = match.group("fname").decode("utf-8")
            is_async = match.group("async") is not None
            label = "Function"

        decl_start = match.start()
        while decl_start < match.end() and data[decl_start] in (9, 32):
            decl_start += 1
        brace_idx = masked.find(b"{", match.end())
        semi_idx = masked.find(b";", match.end())
        block_end = None
        if label == "TypeAlias":
            if semi_idx != -1 and (brace_idx == -1 or semi_idx < brace_idx):
                decl_end = semi_idx + 1
            elif brace_idx != -1:
                block_end = _find_block_end(masked, brace_idx)
                decl_end = block_end if block_end is not None else match.end()
            else:
                newline = masked.find(b"\n", match.end())
                decl_end = newline if newline != -1 else len(data)
        elif brace_idx != -1:
            block_end = _find_block_end(masked, brace_idx)
            decl_end = block_end if block_end is not None else match.end()
        else:
            decl_end = semi_idx + 1 if semi_idx != -1 else match.end()

        count = seen.get(name, 0)
        seen[name] = count + 1
        scope = ((name, count),)
        span = _span(revision, decl_start, decl_end)
        symbol = out.entity(
            label,
            key=canonical_json([path, blob_oid, [list(segment) for segment in scope]]),
            evidence=span,
            metadata={
                "language": lang,
                "name": name,
                "qualname": name,
                "line": _line_number(line_starts, decl_start),
                "async": is_async,
                "exported": exported,
            },
        )
        out.relate(version, "DEFINES", symbol, evidence=span)
        doc = _preceding_jsdoc(data, jsdocs, decl_start)
        if doc is not None:
            out.passage(
                _span(revision, doc[0], doc[1]),
                owner=symbol,
                metadata={"kind": "docstring", "language": lang},
            )

        if label in {"Class", "Interface"} and brace_idx != -1 and block_end is not None:
            _emit_methods(
                masked,
                data,
                jsdocs,
                line_starts,
                revision,
                symbol,
                name,
                scope,
                path,
                blob_oid,
                lang,
                brace_idx + 1,
                block_end - 1,
                out,
            )


def _emit_methods(
    masked: bytes,
    data: bytes,
    jsdocs: dict[int, tuple[int, int]],
    line_starts: list[int],
    revision,
    owner: str,
    owner_name: str,
    owner_scope: tuple[tuple[str, int], ...],
    path: str,
    blob_oid: str,
    lang: str,
    body_start: int,
    body_end: int,
    out: Enricher,
) -> None:
    body = masked[body_start:body_end]
    rel_depths = _top_level_depths(body)
    seen: dict[str, int] = {}
    for match in _METHOD_RE.finditer(body):
        if rel_depths[match.start()] != 0:
            continue
        method_name = match.group("name").decode("utf-8")
        if method_name in _METHOD_SKIP:
            continue
        abs_start = body_start + match.start()
        while abs_start < body_start + match.end() and data[abs_start] in (9, 32):
            abs_start += 1
        abs_end_head = body_start + match.end()
        brace_idx = masked.find(b"{", abs_end_head, body_end)
        semi_idx = masked.find(b";", abs_end_head, body_end)
        if semi_idx != -1 and (brace_idx == -1 or semi_idx < brace_idx):
            abs_end = semi_idx + 1
        elif brace_idx != -1:
            end = _find_block_end(masked, brace_idx)
            abs_end = end if end is not None and end <= body_end + 1 else abs_end_head
        else:
            abs_end = abs_end_head
        count = seen.get(method_name, 0)
        seen[method_name] = count + 1
        scope = (*owner_scope, (method_name, count))
        span = _span(revision, abs_start, abs_end)
        method = out.entity(
            "Method",
            key=canonical_json([path, blob_oid, [list(segment) for segment in scope]]),
            evidence=span,
            metadata={
                "language": lang,
                "name": method_name,
                "qualname": f"{owner_name}.{method_name}",
                "line": _line_number(line_starts, abs_start),
                "async": match.group("async") is not None,
                "exported": False,
            },
        )
        out.relate(owner, "DEFINES", method, evidence=span)
        doc = _preceding_jsdoc(data, jsdocs, abs_start)
        if doc is not None:
            out.passage(
                _span(revision, doc[0], doc[1]),
                owner=method,
                metadata={"kind": "docstring", "language": lang},
            )
