"""Language- and source-agnostic registry for deterministic document enrichers.

Sources capture immutable bytes (from local directories, Git repositories, or
remote APIs); ``ParserRegistry`` dispatches each ``CapturedDocument`` to the
matching ``LanguageEnricher`` without coupling storage, Git, or host code to
any specific programming language.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from ..sources.text_document import CapturedDocument
from .enrichment import Enricher, Enrichment, parse_enriched
from .ontology import StructuralPack
from .python import enrich_python
from .structural import enrich_markdown
from .typescript import enrich_typescript

_GENERIC_MEDIA_TYPES = frozenset({"text/plain", "application/octet-stream"})


@dataclass(frozen=True)
class LanguageEnricher:
    """One deterministic parser plugin registered against file extensions or media types."""

    name: str
    language: str
    parser: Callable[[CapturedDocument, Enricher], None]
    extensions: tuple[str, ...] = ()
    media_types: tuple[str, ...] = ()
    ontology_pack: StructuralPack | None = None

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.language.strip():
            raise ValueError("LanguageEnricher requires nonblank name and language")
        if not self.extensions and not self.media_types:
            raise ValueError("LanguageEnricher must declare at least one extension or media type")
        for ext in self.extensions:
            if not ext.startswith(".") or ext != ext.lower() or len(ext) < 2:
                raise ValueError(f"Extensions must be lowercase and start with '.': {ext!r}")
        for mt in self.media_types:
            if not mt.strip() or mt != mt.lower():
                raise ValueError(f"Media types must be lowercase nonblank strings: {mt!r}")


@dataclass(frozen=True)
class ParserRegistry:
    """Immutable, collision-checked dispatcher from captured documents to enrichers."""

    enrichers: tuple[LanguageEnricher, ...] = ()

    def __post_init__(self) -> None:
        names: set[str] = set()
        exts: dict[str, str] = {}
        types: dict[str, str] = {}
        for item in self.enrichers:
            if item.name in names:
                raise ValueError(f"Duplicate enricher name: {item.name!r}")
            names.add(item.name)
            for ext in item.extensions:
                if ext in exts:
                    raise ValueError(
                        f"Extension {ext!r} already registered by {exts[ext]!r}, "
                        f"cannot also register {item.name!r}"
                    )
                exts[ext] = item.name
            for mt in item.media_types:
                if mt in types:
                    raise ValueError(
                        f"Media type {mt!r} already registered by {types[mt]!r}, "
                        f"cannot also register {item.name!r}"
                    )
                types[mt] = item.name

    @classmethod
    def default(cls) -> ParserRegistry:
        """Built-in multi-language registry: Python, TypeScript, JavaScript, and Markdown."""
        return cls(
            (
                LanguageEnricher(
                    name="python",
                    language="python",
                    parser=enrich_python,
                    extensions=(".py", ".pyi"),
                    media_types=("text/x-python", "application/x-python-code"),
                    ontology_pack="code",
                ),
                LanguageEnricher(
                    name="typescript",
                    language="typescript",
                    parser=enrich_typescript,
                    extensions=(".ts", ".tsx", ".mts", ".cts"),
                    media_types=("text/typescript", "application/typescript"),
                    ontology_pack="code",
                ),
                LanguageEnricher(
                    name="javascript",
                    language="javascript",
                    parser=enrich_typescript,
                    extensions=(".js", ".jsx", ".mjs", ".cjs"),
                    media_types=("text/javascript", "application/javascript"),
                    ontology_pack="code",
                ),
                LanguageEnricher(
                    name="markdown",
                    language="markdown",
                    parser=enrich_markdown,
                    extensions=(".md", ".markdown"),
                    media_types=("text/markdown",),
                    ontology_pack="document",
                ),
            )
        )

    def register(self, enricher: LanguageEnricher) -> ParserRegistry:
        """Return a new registry adding ``enricher`` without mutating the original."""
        return ParserRegistry((*self.enrichers, enricher))

    def resolve(self, source: CapturedDocument) -> LanguageEnricher | None:
        """Match by specific media type first, then normalized file extension."""
        media_type = source.revision.media_type.lower()
        if media_type not in _GENERIC_MEDIA_TYPES:
            for item in self.enrichers:
                if media_type in item.media_types:
                    return item
        suffix = PurePosixPath(source.revision.document.key.native_key).suffix.lower()
        if suffix:
            for item in self.enrichers:
                if suffix in item.extensions:
                    return item
        for item in self.enrichers:
            if media_type in item.media_types:
                return item
        return None

    def parse(
        self,
        source: CapturedDocument,
        *,
        fallback: Callable[[CapturedDocument, Enricher], None] | None = None,
        **limits: int,
    ) -> Enrichment | None:
        """Parse one captured document using the matching enricher (or optional fallback)."""
        matched = self.resolve(source)
        parser = matched.parser if matched is not None else fallback
        if parser is None:
            return None
        return parse_enriched(source, parser, **limits)

    def parse_all(
        self,
        sources: Iterable[CapturedDocument],
        *,
        fallback: Callable[[CapturedDocument, Enricher], None] | None = None,
        **limits: int,
    ) -> Iterator[tuple[Enrichment, CapturedDocument]]:
        """Lazily parse each matched capture in a stream without buffering the whole corpus."""
        for source in sources:
            batch = self.parse(source, fallback=fallback, **limits)
            if batch is not None:
                yield batch, source
