"""Read captured Python syntax, never import or execute the source."""

import ast
import re
import sys

from ..core.contracts import ArtifactSpec, canonical_json, json_fingerprint
from ..core.documents import DocumentLimitError, SourceSpan
from ..sources.text_document import CapturedDocument
from .enrichment import Enricher
from .ontology import emit_file_version, git_blob_oid

_DEFINITIONS = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
_MAX_INPUT_BYTES = 2 * 1024 * 1024
_ARTIFACT = ArtifactSpec(
    implementation="synirmos.parsing.python.enrich_python",
    implementation_version="2",
    config_fingerprint=json_fingerprint(
        {
            "ast_runtime": [sys.implementation.name, *sys.version_info[:3]],
            "encoding": "utf-8-bom-crlf-byte-spans-v2",
            "version_addressed": True,
            "max_input_bytes": _MAX_INPUT_BYTES,
        }
    ),
)


def parse_python_ast(text: str, data: bytes) -> tuple[ast.Module, list[int]]:
    """AST columns count UTF-8 bytes; preserve the original BOM and CR/LF map."""
    tree = ast.parse(text)
    starts = [3 if data.startswith(b"\xef\xbb\xbf") else 0]
    starts.extend(m.end() for m in re.finditer(rb"\r\n?|\n", data))
    return tree, starts


def docstring_expression(node: ast.AST) -> ast.Constant | None:
    return node.body[0].value if ast.get_docstring(node, clean=False) else None


def _span(revision, starts, node):
    return SourceSpan(
        revision_id=revision.revision_id,
        content=revision.content,
        start=starts[node.lineno - 1] + node.col_offset,
        end=starts[node.end_lineno - 1] + node.end_col_offset,
    )


def _docstring(node, owner, revision, starts, out):
    expression = docstring_expression(node)
    if expression is not None:
        out.passage(
            _span(revision, starts, expression),
            owner=owner,
            metadata={"kind": "docstring", "language": "python"},
        )


def _import(node, span, owner, path, out):
    for alias in node.names:
        # An import is a syntactic reference, not evidence that a module resolved.
        level = node.level if isinstance(node, ast.ImportFrom) else 0
        module = node.module if isinstance(node, ast.ImportFrom) else alias.name
        key = canonical_json(["python", path if level else None, level, module, alias.name])
        locator = f"import:{key}"
        reference = out.entity(
            "ImportReference",
            key=key,
            evidence=locator,
            metadata={
                "language": "python",
                "module": module,
                "level": level,
                "name": alias.name,
            },
        )
        # Explicit qualifier distinguishes repeated imports with different local aliases.
        out.relate(
            owner,
            "IMPORTS",
            reference,
            evidence=span(alias),
            key=canonical_json(["alias", alias.asname]),
            metadata={"alias": alias.asname},
        )


def _walk(node, owner, path, blob_oid, starts, revision, out):
    """Visit statement blocks without descending into irrelevant expressions."""
    stack = [(iter(node.body), owner, (), False, {})]
    while stack:
        children, enclosing, names, in_class, seen = stack[-1]
        member = next(children, None)
        if member is None:
            stack.pop()
            continue
        if isinstance(member, _DEFINITIONS):
            is_class = isinstance(member, ast.ClassDef)
            label = "Class" if is_class else "Method" if in_class else "Function"
            count = seen.get(member.name, 0)
            seen[member.name] = count + 1
            scope = (*names, (member.name, count))
            location = _span(revision, starts, member)
            symbol = out.entity(
                label,
                key=canonical_json([path, blob_oid, [list(segment) for segment in scope]]),
                evidence=location,
                metadata={
                    "language": "python",
                    "name": member.name,
                    "qualname": ".".join(name for name, _ in scope),
                    "line": member.lineno,
                    "async": isinstance(member, ast.AsyncFunctionDef),
                },
            )
            out.relate(enclosing, "DEFINES", symbol, evidence=location)
            _docstring(member, symbol, revision, starts, out)
            stack.append((iter(member.body), symbol, scope, is_class, {}))
        elif isinstance(member, (ast.Import, ast.ImportFrom)):
            _import(member, lambda alias: _span(revision, starts, alias), enclosing, path, out)
        elif isinstance(member, (ast.stmt, ast.ExceptHandler, ast.match_case)):
            stack.append((iter(ast.iter_child_nodes(member)), enclosing, names, in_class, seen))


def enrich_python(source: CapturedDocument, out: Enricher) -> None:
    """Emit version-addressed definitions, imports and docstring spans in one parse."""
    revision, data = source.revision, source.data
    out.describe_parser(_ARTIFACT)
    if len(data) > _MAX_INPUT_BYTES:
        raise DocumentLimitError("Python parser accepts at most 2 MiB per capture")
    if revision.encoding.lower() not in {"utf-8", "utf-8-sig"}:
        raise ValueError("Python enrichment expects UTF-8 source")
    path = revision.document.key.native_key
    blob_oid = git_blob_oid(data)
    _, version = emit_file_version(out, path, blob_oid)
    try:
        tree, starts = parse_python_ast(data.decode("utf-8-sig"), data)
    except UnicodeDecodeError:
        out.note("python-encoding")
        return
    except (SyntaxError, ValueError, RecursionError):
        out.note("python-syntax")
        return
    _docstring(tree, version, revision, starts, out)
    _walk(tree, version, path, blob_oid, starts, revision, out)
