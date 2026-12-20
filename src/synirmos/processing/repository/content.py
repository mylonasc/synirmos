"""Repository snapshot content coordination without executing captured content.

Parsing is keyed by blob object ID and detected media type so identical content
is read and parsed once, while every tree snapshot keeps its own provenance.
Markdown sections, headings, links, and fenced code blocks carry character
offsets into the original text. Python files are inspected with :mod:`ast`
only; no module is imported or executed.
"""

from __future__ import annotations

import ast
import hashlib
import re
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field

from ...core.budgets import BudgetLedger
from ...core.ids import IdFactory, stable_id
from ...core.models import (
    ContentSettings,
    CoverageGap,
    CoverageStatus,
    FrozenModel,
)
from ...parsing.markdown import MarkdownDocument, MarkdownParser
from ...sources.git import GitHistory, GitIndex, TreeEntryRecord

ParseStatus = Literal[
    "parsed",
    "empty",
    "unsupported",
    "oversized",
    "undecodable",
    "gitlink",
    "unavailable",
]
MediaType = Literal["markdown", "python", "code", "text", "binary", "unknown"]

PARSER_VERSION = "repository-content-v3"

EXTENSION_LANGUAGES: dict[str, str] = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".mdown": "markdown",
    ".rst": "rst",
    ".py": "python",
    ".pyi": "python",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".jsonl": "json",
    ".ipynb": "json",
    ".ini": "ini",
    ".cfg": "ini",
    ".txt": "text",
    ".csv": "csv",
    ".tsv": "csv",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    ".fish": "shell",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin",
    ".rb": "ruby",
    ".php": "php",
    ".sql": "sql",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".xml": "xml",
    ".svg": "xml",
    ".proto": "protobuf",
    ".tf": "hcl",
    ".hcl": "hcl",
    ".nix": "nix",
    ".lua": "lua",
    ".r": "r",
    ".jl": "julia",
}

FILENAME_LANGUAGES: dict[str, str] = {
    "Dockerfile": "dockerfile",
    "Makefile": "make",
    "Justfile": "just",
    "CMakeLists.txt": "cmake",
    "uv.lock": "toml",
    "Cargo.lock": "toml",
    "LICENSE": "text",
    "README": "text",
}

BINARY_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".webp",
    ".bmp",
    ".tiff",
    ".pdf",
    ".zip",
    ".gz",
    ".bz2",
    ".xz",
    ".tar",
    ".7z",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".eot",
    ".mp3",
    ".mp4",
    ".mov",
    ".avi",
    ".webm",
    ".so",
    ".dylib",
    ".dll",
    ".exe",
    ".bin",
    ".pyc",
    ".pyo",
    ".pkl",
    ".pickle",
    ".parquet",
    ".feather",
    ".arrow",
    ".npy",
    ".npz",
    ".pt",
    ".pth",
    ".onnx",
    ".h5",
    ".hdf5",
    ".sqlite",
    ".db",
    ".safetensors",
}

SHEBANG_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("python", "python"),
    ("bash", "shell"),
    ("zsh", "shell"),
    ("sh", "shell"),
    ("node", "javascript"),
    ("ruby", "ruby"),
    ("perl", "perl"),
)

_MAX_DOCSTRING_CHARS = 1_000
_MAX_SYMBOL_TEXT_CHARS = 200


class ImportRecord(FrozenModel):
    kind: Literal["import", "from"]
    module: str | None
    names: tuple[str, ...]
    level: int = 0
    line: int


class DocstringSpan(FrozenModel):
    """Half-open original blob bytes of the Python string expression."""

    start: int
    end: int


class CodeSymbol(FrozenModel):
    symbol_id: str
    kind: Literal["class", "function", "method", "async-function", "async-method"]
    name: str
    qualname: str
    line: int
    column: int
    end_line: int
    decorators: tuple[str, ...] = ()
    bases: tuple[str, ...] = ()
    docstring: str | None = None
    docstring_span: DocstringSpan | None = None


class CodeDocument(FrozenModel):
    language: str
    shebang: str | None = None
    docstring: str | None = None
    docstring_span: DocstringSpan | None = None
    imports: tuple[ImportRecord, ...] = ()
    symbols: tuple[CodeSymbol, ...] = ()
    symbols_truncated: bool = False
    imports_truncated: bool = False
    syntax_error: str | None = None


class ParsedContent(FrozenModel):
    content_id: str
    blob_id: str
    oid: str
    parser_version: str = PARSER_VERSION
    media_type: MediaType
    status: ParseStatus
    language: str | None = None
    byte_size: int = 0
    text_bytes: int = 0
    line_count: int = 0
    sha256: str | None = None
    markdown: MarkdownDocument | None = None
    code: CodeDocument | None = None
    error: str | None = None


class SnapshotContent(FrozenModel):
    snapshot_id: str
    commit_sha: str
    path: str
    oid: str | None
    content_id: str | None
    status: ParseStatus
    media_type: MediaType
    language: str | None
    module: str | None
    is_baseline: bool
    source_url: str


class SectionRecord(FrozenModel):
    section_id: str
    snapshot_id: str
    content_id: str
    commit_sha: str
    path: str
    ordinal: int
    level: int
    heading: str | None
    slug: str | None
    start_line: int
    end_line: int
    start_offset: int
    end_offset: int
    is_baseline: bool
    source_url: str

    @property
    def fragment(self) -> str:
        if self.start_line == self.end_line:
            return f"L{self.start_line}"
        return f"L{self.start_line}-L{self.end_line}"


class ContentIndex(FrozenModel):
    contents: tuple[ParsedContent, ...] = ()
    snapshots: tuple[SnapshotContent, ...] = ()
    sections: tuple[SectionRecord, ...] = ()
    gaps: tuple[CoverageGap, ...] = ()
    counters: dict[str, int] = Field(default_factory=dict)

    def content_for(self, snapshot_id: str) -> ParsedContent | None:
        snapshot = next(
            (item for item in self.snapshots if item.snapshot_id == snapshot_id),
            None,
        )
        if snapshot is None or snapshot.content_id is None:
            return None
        return next(
            (content for content in self.contents if content.content_id == snapshot.content_id),
            None,
        )


def detect_language(path: str, text: str | None = None) -> str | None:
    """Detect a language from the path, then from an optional shebang line."""

    pure = PurePosixPath(path)
    language = FILENAME_LANGUAGES.get(pure.name)
    if language is None:
        language = EXTENSION_LANGUAGES.get(pure.suffix.lower())
    if text is not None:
        shebang = _shebang(text)
        if shebang is not None and language in {None, "text"}:
            lowered = shebang.lower()
            for marker, detected in SHEBANG_LANGUAGES:
                if marker in lowered:
                    language = detected
                    break
    return language


def module_name(path: str) -> str | None:
    """Derive a dotted Python module name without importing anything."""

    pure = PurePosixPath(path)
    if pure.suffix.lower() not in {".py", ".pyi"}:
        return None
    parts = list(pure.with_suffix("").parts)
    if parts and parts[0] in {"src", "lib"}:
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return None
    return ".".join(parts)


def media_type_for(path: str, text: str | None = None) -> MediaType:
    pure = PurePosixPath(path)
    suffix = pure.suffix.lower()
    if suffix in BINARY_EXTENSIONS:
        return "binary"
    language = detect_language(path, text)
    if language == "markdown":
        return "markdown"
    if language == "python":
        return "python"
    if language == "text":
        return "text"
    if language is not None:
        return "code"
    if text is None:
        return "unknown"
    return "text"


class ContentExtractor:
    """Read blobs once, then parse Markdown, Python ASTs, and code metadata."""

    def __init__(
        self,
        read_blob: Callable[[str], bytes | None],
        ids: IdFactory,
        *,
        settings: ContentSettings | None = None,
    ) -> None:
        self._read_blob = read_blob
        self.ids = ids
        self.settings = settings or ContentSettings()
        self._markdown = MarkdownParser(max_sections=self.settings.max_sections)
        self._raw: dict[str, bytes | None] = {}
        self._parsed: dict[tuple[str, str], ParsedContent] = {}

    @classmethod
    def from_history(
        cls,
        history: GitHistory,
        *,
        settings: ContentSettings | None = None,
    ) -> ContentExtractor:
        return cls(history.read_blob, history.ids, settings=settings)

    # ------------------------------------------------------------------ public
    def parse(self, oid: str, *, path: str = "") -> ParsedContent:
        """Parse one blob; the result is cached by object ID and media type."""

        data = self._blob(oid)
        if data is None:
            return self._unavailable(oid, path)
        text = _decode(data)
        media_type = media_type_for(path, text if text is not None else None)
        return self._parse_bytes(oid, data, text, media_type, path)

    def extract(
        self,
        index: GitIndex,
        *,
        ledger: BudgetLedger | None = None,
    ) -> ContentIndex:
        entries = sorted(index.snapshots, key=lambda item: (item.commit_sha, item.path))
        contents: dict[str, ParsedContent] = {}
        snapshots: list[SnapshotContent] = []
        sections: list[SectionRecord] = []
        gap_keys: set[tuple[str, str]] = set()
        gaps: list[CoverageGap] = []

        def add_gap(
            code: str,
            status: CoverageStatus,
            message: str,
            content_id: str,
            source_ids: tuple[str, ...],
            retryable: bool = False,
        ) -> None:
            key = (code, content_id)
            if key in gap_keys:
                return
            gap_keys.add(key)
            gaps.append(
                CoverageGap(
                    code=code,
                    status=status,
                    message=message,
                    source="content",
                    source_ids=source_ids,
                    retryable=retryable,
                )
            )

        for entry in entries:
            media_type = media_type_for(entry.path)
            module = module_name(entry.path)
            content_id: str | None = None
            status: ParseStatus

            if entry.kind == "gitlink" or entry.content_status == "gitlink":
                status = "gitlink"
            elif entry.kind == "unknown" or entry.content_status == "unavailable":
                status = "unavailable"
                parsed = self._unavailable(entry.object_id, entry.path)
                content_id = parsed.content_id
                contents.setdefault(content_id, parsed)
            elif entry.content_status == "oversized" or (
                entry.size is not None and entry.size > self.settings.max_file_bytes
            ):
                status = "oversized"
                content_id = self._content_id(entry.object_id, media_type)
                contents.setdefault(
                    content_id,
                    ParsedContent(
                        content_id=content_id,
                        blob_id=self.ids.blob(entry.object_id),
                        oid=entry.object_id,
                        media_type=media_type,
                        status="oversized",
                        language=detect_language(entry.path),
                        byte_size=entry.size or 0,
                        error=(
                            f"blob exceeds the {self.settings.max_file_bytes}-byte content limit"
                        ),
                    ),
                )
            elif entry.is_binary is True:
                status = "unsupported"
                content_id = self._content_id(entry.object_id, "binary")
                contents.setdefault(
                    content_id,
                    ParsedContent(
                        content_id=content_id,
                        blob_id=self.ids.blob(entry.object_id),
                        oid=entry.object_id,
                        media_type="binary",
                        status="unsupported",
                        language=None,
                        byte_size=entry.size or 0,
                        error="binary content is not parsed",
                    ),
                )
            elif entry.is_lfs_pointer is True:
                status = "unsupported"
                content_id = self._content_id(entry.object_id, "lfs")
                contents.setdefault(
                    content_id,
                    ParsedContent(
                        content_id=content_id,
                        blob_id=self.ids.blob(entry.object_id),
                        oid=entry.object_id,
                        media_type="binary",
                        status="unsupported",
                        language=None,
                        byte_size=entry.size or 0,
                        error=("Git LFS pointer content is not available in this repository"),
                    ),
                )
            else:
                already_loaded = entry.object_id in self._raw
                data = self._blob(entry.object_id)
                if data is None:
                    status = "unavailable"
                    parsed = self._unavailable(entry.object_id, entry.path)
                    content_id = parsed.content_id
                    contents.setdefault(content_id, parsed)
                else:
                    if ledger is not None and not already_loaded:
                        ledger.reserve_text(len(data))
                    text = _decode(data)
                    media_type = media_type_for(entry.path, text)
                    parsed = self._parse_bytes(entry.object_id, data, text, media_type, entry.path)
                    content_id = parsed.content_id
                    status = parsed.status
                    contents.setdefault(content_id, parsed)

            content = contents.get(content_id) if content_id is not None else None
            snapshot = SnapshotContent(
                snapshot_id=entry.snapshot_id,
                commit_sha=entry.commit_sha,
                path=entry.path,
                oid=None if status == "gitlink" else entry.object_id,
                content_id=content_id,
                status=status,
                media_type=content.media_type if content is not None else media_type,
                language=detect_language(entry.path),
                module=module,
                is_baseline=entry.is_baseline,
                source_url=entry.source_url,
            )
            snapshots.append(snapshot)

            if content is not None and content.markdown is not None:
                for section in content.markdown.sections:
                    section_url = entry.source_url
                    if section.start_line == section.end_line:
                        section_url = f"{section_url}#L{section.start_line}"
                    else:
                        section_url = f"{section_url}#L{section.start_line}-L{section.end_line}"
                    sections.append(
                        SectionRecord(
                            section_id=self.ids.section(
                                entry.commit_sha, entry.path, section.ordinal
                            ),
                            snapshot_id=entry.snapshot_id,
                            content_id=content.content_id,
                            commit_sha=entry.commit_sha,
                            path=entry.path,
                            ordinal=section.ordinal,
                            level=section.level,
                            heading=section.heading,
                            slug=section.slug,
                            start_line=section.start_line,
                            end_line=section.end_line,
                            start_offset=section.start_offset,
                            end_offset=section.end_offset,
                            is_baseline=entry.is_baseline,
                            source_url=section_url,
                        )
                    )

            if content is not None:
                self._content_gaps(content, add_gap)

        ordered_contents = tuple(sorted(contents.values(), key=lambda item: item.content_id))
        ordered_snapshots = tuple(sorted(snapshots, key=lambda item: (item.commit_sha, item.path)))
        ordered_sections = tuple(
            sorted(sections, key=lambda item: (item.commit_sha, item.path, item.ordinal))
        )
        counters = self._counters(entries, ordered_contents, ordered_snapshots, ordered_sections)
        return ContentIndex(
            contents=ordered_contents,
            snapshots=ordered_snapshots,
            sections=ordered_sections,
            gaps=tuple(sorted(gaps, key=lambda gap: (gap.code, gap.source_ids))),
            counters=counters,
        )

    # ------------------------------------------------------------------ content
    def _blob(self, oid: str) -> bytes | None:
        if oid not in self._raw:
            self._raw[oid] = self._read_blob(oid)
        return self._raw[oid]

    def _content_id(self, oid: str, kind: str) -> str:
        return self.ids.content(oid, kind)

    def _unavailable(self, oid: str, path: str) -> ParsedContent:
        content_id = self._content_id(oid, "unavailable")
        cached = self._parsed.get((oid, "unavailable"))
        if cached is not None:
            return cached
        parsed = ParsedContent(
            content_id=content_id,
            blob_id=self.ids.blob(oid),
            oid=oid,
            media_type=media_type_for(path),
            status="unavailable",
            language=detect_language(path),
            error="blob object is not available in the local object database",
        )
        self._parsed[(oid, "unavailable")] = parsed
        return parsed

    def _parse_bytes(
        self,
        oid: str,
        data: bytes,
        text: str | None,
        media_type: MediaType,
        path: str,
    ) -> ParsedContent:
        key = (oid, media_type)
        cached = self._parsed.get(key)
        if cached is not None:
            return cached

        language = detect_language(path, text)
        base = ParsedContent(
            content_id=self._content_id(oid, media_type),
            blob_id=self.ids.blob(oid),
            oid=oid,
            media_type=media_type,
            status="parsed",
            language=language,
            byte_size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )

        if len(data) > self.settings.max_file_bytes:
            parsed = base.model_copy(
                update={
                    "status": "oversized",
                    "error": (
                        f"blob exceeds the {self.settings.max_file_bytes}-byte content limit"
                    ),
                }
            )
        elif media_type == "binary":
            parsed = base.model_copy(
                update={
                    "status": "unsupported",
                    "language": None,
                    "error": "binary content is not parsed",
                }
            )
        elif text is None:
            parsed = base.model_copy(
                update={
                    "status": "undecodable",
                    "error": "content is not valid UTF-8 text",
                }
            )
        elif text == "":
            parsed = base.model_copy(update={"status": "empty"})
        elif media_type == "markdown":
            parsed = base.model_copy(
                update={
                    "text_bytes": len(data),
                    "line_count": _line_count(text),
                    "markdown": self._markdown.parse(text),
                }
            )
        elif media_type in {"python", "code"}:
            code = self._parse_code(oid, text, language or "text", data)
            parsed = base.model_copy(
                update={
                    "text_bytes": len(data),
                    "line_count": _line_count(text),
                    "code": code,
                }
            )
        else:
            parsed = base.model_copy(
                update={
                    "text_bytes": len(data),
                    "line_count": _line_count(text),
                }
            )

        self._parsed[key] = parsed
        return parsed

    # ------------------------------------------------------------------ code
    def _parse_code(self, oid: str, text: str, language: str, data: bytes) -> CodeDocument:
        shebang = _shebang(text)
        if language != "python":
            return CodeDocument(language=language, shebang=shebang)

        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError) as error:
            return CodeDocument(
                language=language,
                shebang=shebang,
                syntax_error=_syntax_error(error),
            )

        # AST columns are UTF-8 bytes. _decode removes a leading BOM, and
        # Python treats CRLF, bare CR and LF as one physical newline each.
        starts = [3 if data.startswith(b"\xef\xbb\xbf") else 0]
        starts.extend(m.end() for m in re.finditer(rb"\r\n?|\n", data))
        symbols: list[CodeSymbol] = []
        truncated = _collect_symbols(
            tree.body,
            prefix="",
            in_class=False,
            symbols=symbols,
            starts=starts,
            limit=self.settings.max_symbols,
            content_id=self.ids.content(oid, "python"),
        )
        imports = _collect_imports(tree, self.settings.max_imports)
        return CodeDocument(
            language=language,
            shebang=shebang,
            docstring=_truncate(ast.get_docstring(tree, clean=True), _MAX_DOCSTRING_CHARS),
            docstring_span=_docstring_span(tree, starts),
            imports=imports[0],
            symbols=tuple(symbols),
            symbols_truncated=truncated,
            imports_truncated=imports[1],
        )

    # ------------------------------------------------------------------ reporting
    def _content_gaps(self, content: ParsedContent, add_gap) -> None:
        if content.status == "oversized":
            add_gap(
                "content-oversized",
                CoverageStatus.PARTIAL,
                content.error or "content exceeds the configured size limit",
                content.content_id,
                (content.oid,),
            )
        elif content.status == "undecodable":
            add_gap(
                "content-undecodable",
                CoverageStatus.UNAVAILABLE,
                content.error or "content is not valid UTF-8",
                content.content_id,
                (content.oid,),
            )
        elif content.status == "unsupported":
            add_gap(
                "content-unsupported",
                CoverageStatus.UNSUPPORTED,
                content.error or "content type is not parsed",
                content.content_id,
                (content.oid,),
            )
        elif content.status == "unavailable":
            add_gap(
                "content-unavailable",
                CoverageStatus.UNAVAILABLE,
                content.error or "content is unavailable",
                content.content_id,
                (content.oid,),
                retryable=True,
            )

        if content.markdown is not None and content.markdown.sections_truncated:
            add_gap(
                "content-sections-truncated",
                CoverageStatus.PARTIAL,
                (f"markdown sections were capped at {self.settings.max_sections}"),
                content.content_id,
                (content.oid,),
            )
        if content.code is not None:
            if content.code.symbols_truncated:
                add_gap(
                    "content-symbols-truncated",
                    CoverageStatus.PARTIAL,
                    f"symbols were capped at {self.settings.max_symbols}",
                    content.content_id,
                    (content.oid,),
                )
            if content.code.imports_truncated:
                add_gap(
                    "content-imports-truncated",
                    CoverageStatus.PARTIAL,
                    f"imports were capped at {self.settings.max_imports}",
                    content.content_id,
                    (content.oid,),
                )
            if content.code.syntax_error:
                add_gap(
                    "content-parse-error",
                    CoverageStatus.PARTIAL,
                    content.code.syntax_error,
                    content.content_id,
                    (content.oid,),
                )

    @staticmethod
    def _counters(
        entries: list[TreeEntryRecord],
        contents: tuple[ParsedContent, ...],
        snapshots: tuple[SnapshotContent, ...],
        sections: tuple[SectionRecord, ...],
    ) -> dict[str, int]:
        statuses = [content.status for content in contents]
        return {
            "snapshot_entries": len(entries),
            "baseline_entries": sum(1 for entry in entries if entry.is_baseline),
            "unique_contents": len(contents),
            "parsed_contents": statuses.count("parsed"),
            "empty_contents": statuses.count("empty"),
            "markdown_documents": sum(1 for content in contents if content.markdown is not None),
            "code_documents": sum(1 for content in contents if content.code is not None),
            "python_documents": sum(
                1
                for content in contents
                if content.code is not None and content.code.language == "python"
            ),
            "headings": sum(
                len(content.markdown.headings)
                for content in contents
                if content.markdown is not None
            ),
            "links": sum(
                len(content.markdown.links) for content in contents if content.markdown is not None
            ),
            "code_blocks": sum(
                len(content.markdown.code_blocks)
                for content in contents
                if content.markdown is not None
            ),
            "sections": len(sections),
            "symbols": sum(
                len(content.code.symbols) for content in contents if content.code is not None
            ),
            "imports": sum(
                len(content.code.imports) for content in contents if content.code is not None
            ),
            "oversized": statuses.count("oversized"),
            "undecodable": statuses.count("undecodable"),
            "unsupported": statuses.count("unsupported"),
            "unavailable": statuses.count("unavailable"),
            "gitlinks": sum(1 for snapshot in snapshots if snapshot.status == "gitlink"),
            "text_bytes": sum(
                content.text_bytes for content in contents if content.status in {"parsed", "empty"}
            ),
        }


def summarize_content(index: ContentIndex) -> dict[str, object]:
    """Small deterministic summary suitable for manifests and reports."""

    return {
        "counters": index.counters,
        "gaps": sorted({gap.code for gap in index.gaps}),
        "contents": len(index.contents),
        "snapshots": len(index.snapshots),
        "sections": len(index.sections),
    }


# ---------------------------------------------------------------------- helpers
def _line_count(text: str) -> int:
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def _decode(data: bytes) -> str | None:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _shebang(text: str) -> str | None:
    if not text.startswith("#!"):
        return None
    first_line = text.split("\n", 1)[0].strip()
    return _truncate(first_line, _MAX_SYMBOL_TEXT_CHARS)


def _truncate(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    if len(value) <= limit:
        return value
    return value[:limit]


def _unparse(node: ast.AST) -> str:
    try:
        return _truncate(ast.unparse(node), _MAX_SYMBOL_TEXT_CHARS) or ""
    except (AttributeError, ValueError):
        return type(node).__name__


def _docstring_span(node, starts: list[int]) -> DocstringSpan | None:
    if not ast.get_docstring(node, clean=False):
        return None
    value = node.body[0].value
    return DocstringSpan(
        start=starts[value.lineno - 1] + value.col_offset,
        end=starts[value.end_lineno - 1] + value.end_col_offset,
    )


def _collect_symbols(
    body: list[ast.stmt],
    *,
    prefix: str,
    in_class: bool,
    symbols: list[CodeSymbol],
    starts: list[int],
    limit: int,
    content_id: str,
) -> bool:
    for node in body:
        if len(symbols) >= limit:
            return True
        if isinstance(node, ast.ClassDef):
            qualname = f"{prefix}.{node.name}" if prefix else node.name
            symbols.append(
                CodeSymbol(
                    symbol_id=stable_id("symbol", content_id, qualname, str(node.lineno)),
                    kind="class",
                    name=node.name,
                    qualname=qualname,
                    line=node.lineno,
                    column=node.col_offset,
                    end_line=node.end_lineno or node.lineno,
                    decorators=tuple(_unparse(item) for item in node.decorator_list),
                    bases=tuple(_unparse(item) for item in node.bases),
                    docstring=_truncate(ast.get_docstring(node, clean=True), _MAX_DOCSTRING_CHARS),
                    docstring_span=_docstring_span(node, starts),
                )
            )
            if _collect_symbols(
                node.body,
                prefix=qualname,
                in_class=True,
                symbols=symbols,
                starts=starts,
                limit=limit,
                content_id=content_id,
            ):
                return True
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qualname = f"{prefix}.{node.name}" if prefix else node.name
            is_async = isinstance(node, ast.AsyncFunctionDef)
            if in_class:
                kind = "async-method" if is_async else "method"
            else:
                kind = "async-function" if is_async else "function"
            symbols.append(
                CodeSymbol(
                    symbol_id=stable_id("symbol", content_id, qualname, str(node.lineno)),
                    kind=kind,
                    name=node.name,
                    qualname=qualname,
                    line=node.lineno,
                    column=node.col_offset,
                    end_line=node.end_lineno or node.lineno,
                    decorators=tuple(_unparse(item) for item in node.decorator_list),
                    docstring=_truncate(ast.get_docstring(node, clean=True), _MAX_DOCSTRING_CHARS),
                    docstring_span=_docstring_span(node, starts),
                )
            )
            if _collect_symbols(
                node.body,
                prefix=qualname,
                in_class=False,
                symbols=symbols,
                starts=starts,
                limit=limit,
                content_id=content_id,
            ):
                return True
    return False


def _collect_imports(tree: ast.Module, limit: int) -> tuple[tuple[ImportRecord, ...], bool]:
    nodes = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    nodes.sort(key=lambda node: (node.lineno, node.col_offset))
    truncated = len(nodes) > limit
    records: list[ImportRecord] = []
    for node in nodes[:limit]:
        if isinstance(node, ast.Import):
            records.append(
                ImportRecord(
                    kind="import",
                    module=None,
                    names=tuple(
                        alias.name if alias.asname is None else f"{alias.name} as {alias.asname}"
                        for alias in node.names
                    ),
                    line=node.lineno,
                )
            )
        else:
            records.append(
                ImportRecord(
                    kind="from",
                    module=node.module,
                    names=tuple(
                        alias.name if alias.asname is None else f"{alias.name} as {alias.asname}"
                        for alias in node.names
                    ),
                    level=node.level,
                    line=node.lineno,
                )
            )
    return tuple(records), truncated


def _syntax_error(error: BaseException) -> str:
    if isinstance(error, SyntaxError):
        location = f"line {error.lineno}" if error.lineno else "unknown line"
        return _truncate(f"{error.msg} ({location})", _MAX_SYMBOL_TEXT_CHARS) or "syntax error"
    return _truncate(str(error), _MAX_SYMBOL_TEXT_CHARS) or type(error).__name__
