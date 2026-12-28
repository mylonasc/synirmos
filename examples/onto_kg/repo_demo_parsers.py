"""Example-only parser composition for repository code bodies and Sphinx docs."""

import re
import sys
from collections.abc import Mapping

from synirmos.core.contracts import ArtifactSpec, canonical_json, json_fingerprint
from synirmos.enrichment import Enricher, LanguageEnricher, ParserRegistry
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.ontology import emit_file_version, git_blob_oid
from synirmos.parsing.python import enrich_python
from synirmos.parsing.text import decode_utf8
from synirmos.sources.text_document import CapturedDocument

MAX_FILE_BYTES = 512 * 1024
_CODE_CHUNKER = LangChainChunker(
    ChunkingSettings(max_input_bytes=MAX_FILE_BYTES, chunk_characters=1800, overlap_characters=120)
)
_PYTHON_ARTIFACT = ArtifactSpec(
    implementation="examples.onto_kg.repo_demo_parsers.python_with_body",
    implementation_version="1",
    config_fingerprint=json_fingerprint(
        [list(sys.version_info[:3]), _CODE_CHUNKER.artifact.fingerprint]
    ),
)
# This demo recognizes a small literal subset; it never invokes Sphinx or imports modules.
_TITLE_RULE = re.compile(r"([=~\-^\"`:+*#])\1{2,}")
_AUTOMODULE = re.compile(r"^\.\. automodule::[ \t]+([\w]+(?:\.[\w]+)*)[ \t]*\r?$", re.M)


def python_with_body(source: CapturedDocument, out: Enricher) -> None:
    """Keep AST definitions/imports/docstrings; add ordered, byte-grounded code passages."""
    out.describe_parser(_PYTHON_ARTIFACT)
    enrich_python(source, out)
    path = source.revision.document.key.native_key
    _, version = emit_file_version(out, path, git_blob_oid(source.data))
    for ordinal, chunk in enumerate(_CODE_CHUNKER.chunk(source.revision, source.data)):
        out.passage(chunk.span, owner=version, metadata={"kind": "code-body", "ordinal": ordinal})


def _rst_headings(text: str) -> list[tuple[int, str]]:
    headings: list[tuple[int, str]] = []
    previous, offset, previous_offset = "", 0, 0
    for line in text.splitlines(keepends=True):
        current = line.rstrip()
        if (
            previous
            and not previous[0].isspace()
            and not previous.startswith(".. ")
            and len(current) >= len(previous)
            and _TITLE_RULE.fullmatch(current)
        ):
            headings.append((previous_offset, previous))
        previous, previous_offset = current, offset
        offset += len(line)
    return headings


def registry(python_files: Mapping[str, str]) -> ParserRegistry:
    """Resolve explicit automodule references only to unambiguous Python files in this tree."""
    # Include the path/OID lookup in the parser's identity: it affects the emitted graph.
    artifact = ArtifactSpec(
        implementation="examples.onto_kg.repo_demo_parsers.rst",
        implementation_version="1",
        config_fingerprint=json_fingerprint(dict(python_files)),
    )

    def rst(source: CapturedDocument, out: Enricher) -> None:
        out.describe_parser(artifact)
        path = source.revision.document.key.native_key
        oid = git_blob_oid(source.data)
        _, version = emit_file_version(out, path, oid)
        decoded = decode_utf8(source.revision, source.data, max_bytes=MAX_FILE_BYTES)
        text = decoded.text
        headings = _rst_headings(text)
        if not headings or headings[0][0] != 0:
            headings.insert(0, (0, ""))
        for ordinal, (start, heading) in enumerate(headings):
            end = headings[ordinal + 1][0] if ordinal + 1 < len(headings) else len(text)
            if not text[start:end].strip():
                continue
            span = decoded.span(start, end)
            metadata = {"language": "rst", "heading": heading, "name": heading, "ordinal": ordinal}
            section = out.entity(
                "Section",
                key=canonical_json([path, oid, ordinal]),
                evidence=span,
                metadata=metadata,
            )
            out.relate(version, "CONTAINS", section, evidence=span)
            out.passage(span, owner=section, metadata=metadata)
            for match in _AUTOMODULE.finditer(text[start:end]):
                module = match[1]
                stem = module.replace(".", "/")
                candidates = [p for p in (f"{stem}.py", f"{stem}/__init__.py") if p in python_files]
                if len(candidates) != 1:
                    out.note("unresolved-autodoc-module")
                    continue
                target = candidates[0]
                _, target_version = emit_file_version(out, target, python_files[target])
                out.relate(
                    section,
                    "DOCUMENTS",
                    target_version,
                    evidence=decoded.span(start + match.start(), start + match.end()),
                    metadata={"module": module},
                )

    builtins = ParserRegistry.default()
    return ParserRegistry(
        (
            *(item for item in builtins.enrichers if item.name != "python"),
            LanguageEnricher(
                "python-with-body", "python", python_with_body, extensions=(".py", ".pyi")
            ),
            LanguageEnricher("rst", "rst", rst, extensions=(".rst",), media_types=("text/x-rst",)),
        )
    )
