"""Pure structural ontology fragments, version-addressed identities and native label maps.

All built-in structural parsers (Git, paths, Markdown, Python, TypeScript/JS,
and future language adapters) share these ontology classes, relationships,
typed metadata attributes (``DatatypeProperty``) and ``FileVersion`` identity
conventions. Importing this module never requires GestaltDB or a model.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Literal

from ..core.attributes import DatatypeProperty
from ..core.contracts import canonical_json
from ..processing.ontology.models import (
    ONTOLOGY_ID_PATTERN,
    OntologyClass,
    OntologyProperty,
    OntologyRelease,
    OntologyStatus,
)
from ..processing.ontology.registry import OntologyRegistry

StructuralPack = Literal["document", "code", "git"]
_DEFINITION_TIME = datetime(1970, 1, 1, tzinfo=UTC)
_NATIVE_LABEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


# ---------------------------------------------------------------------------
# Version-addressed file / blob identity helpers
# ---------------------------------------------------------------------------


def git_blob_oid(data: bytes) -> str:
    """Compute the standard 40-hex Git blob SHA-1 for immutable file bytes.

    Matches ``pygit2`` and GitHub/GitLab Git blob OIDs exactly while remaining
    100% deterministic for local non-Git files captured from disk.
    """
    if not isinstance(data, bytes):
        raise TypeError("Expected immutable bytes for blob identity")
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


def file_version_key(path: str, blob_oid: str) -> str:
    """Canonical key for one immutable ``(path, blob_oid)`` file version."""
    return canonical_json([path, blob_oid])


def emit_file(out, path: str, *, evidence: str | None = None) -> str:
    """Emit the canonical path-addressed ``File`` entity."""
    return out.entity(
        "File", key=path, evidence=evidence or f"path:{path}", metadata={"path": path}
    )


def emit_file_version(
    out,
    path: str,
    blob_oid: str,
    *,
    evidence: str | None = None,
) -> tuple[str, str]:
    """Emit ``FileVersion -[:OF_FILE]-> File`` with identical properties across all parsers.

    Keeping ``FileVersion``'s own properties strictly ``{path, blob_oid}`` lets
    Git comparisons and language parsers union supports on the exact same node
    without creating competing payload versions.
    """
    file_id = emit_file(out, path, evidence=f"path:{path}")
    key = file_version_key(path, blob_oid)
    locator = evidence or f"file-version:{key}"
    version_id = out.entity(
        "FileVersion",
        key=key,
        evidence=locator,
        metadata={"path": path, "blob_oid": blob_oid},
    )
    out.relate(version_id, "OF_FILE", file_id, evidence=locator)
    return file_id, version_id


# ---------------------------------------------------------------------------
# Collision-safe canonical onto: ID <-> native Cypher label/predicate mapping
# ---------------------------------------------------------------------------


def native_class_label(class_id: str) -> str:
    """Map ``onto:file_version`` -> ``FileVersion`` deterministically."""
    if not ONTOLOGY_ID_PATTERN.fullmatch(class_id):
        raise ValueError(f"Expected a canonical onto: class ID, got {class_id!r}")
    slug = class_id.removeprefix("onto:")
    label = "".join(part.capitalize() for part in slug.split("_") if part)
    if not _NATIVE_LABEL_RE.fullmatch(label):
        raise ValueError(f"Cannot project class ID to a safe native label: {class_id!r}")
    return label


def native_predicate_label(property_id: str) -> str:
    """Map ``onto:of_file`` -> ``OF_FILE`` deterministically."""
    if not ONTOLOGY_ID_PATTERN.fullmatch(property_id):
        raise ValueError(f"Expected a canonical onto: property ID, got {property_id!r}")
    label = property_id.removeprefix("onto:").upper()
    if not _NATIVE_LABEL_RE.fullmatch(label):
        raise ValueError(f"Cannot project property ID to a safe native predicate: {property_id!r}")
    return label


def class_id_for_native(label: str) -> str:
    """Resolve a native Cypher label (``FileVersion``) or ``onto:`` ID to ``onto:file_version``."""
    if label.startswith("onto:"):
        if not ONTOLOGY_ID_PATTERN.fullmatch(label):
            raise ValueError(f"Invalid ontology class ID: {label!r}")
        return label
    if not _NATIVE_LABEL_RE.fullmatch(label):
        raise ValueError(f"Expected a safe native class label, got {label!r}")
    snake = _CAMEL_BOUNDARY.sub("_", label).lower()
    snake = re.sub(r"_+", "_", snake).strip("_")
    identifier = f"onto:{snake}"
    if not ONTOLOGY_ID_PATTERN.fullmatch(identifier):
        raise ValueError(f"Cannot normalize native class label to onto: ID: {label!r}")
    return identifier


def predicate_id_for_native(predicate: str) -> str:
    """Resolve a native Cypher relationship type (``OF_FILE``) or ``onto:`` ID to ``onto:of_file``."""
    if predicate.startswith("onto:"):
        if not ONTOLOGY_ID_PATTERN.fullmatch(predicate):
            raise ValueError(f"Invalid ontology property ID: {predicate!r}")
        return predicate
    if not _NATIVE_LABEL_RE.fullmatch(predicate):
        raise ValueError(f"Expected a safe native predicate, got {predicate!r}")
    snake = _CAMEL_BOUNDARY.sub("_", predicate).lower()
    snake = re.sub(r"_+", "_", snake).strip("_")
    identifier = f"onto:{snake}"
    if not ONTOLOGY_ID_PATTERN.fullmatch(identifier):
        raise ValueError(f"Cannot normalize native predicate to onto: ID: {predicate!r}")
    return identifier


def native_label_map(release: OntologyRelease) -> dict[str, str]:
    """Build a collision-checked ``onto:class_id -> NativeLabel`` mapping for a release."""
    mapping: dict[str, str] = {}
    seen: dict[str, str] = {}
    for cls in release.classes:
        if cls.status is not OntologyStatus.ACTIVE:
            continue
        label = native_class_label(cls.class_id)
        if label in seen and seen[label] != cls.class_id:
            raise ValueError(
                f"Native label collision: {seen[label]!r} and {cls.class_id!r} both map to {label!r}"
            )
        seen[label] = cls.class_id
        mapping[cls.class_id] = label
    return mapping


def native_predicate_map(release: OntologyRelease) -> dict[str, str]:
    """Build a collision-checked ``onto:property_id -> NATIVE_PREDICATE`` map for object properties."""
    mapping: dict[str, str] = {}
    seen: dict[str, str] = {}
    for prop in release.properties:
        if prop.status is not OntologyStatus.ACTIVE or prop.datatype is not None:
            continue
        label = native_predicate_label(prop.property_id)
        if label in seen and seen[label] != prop.property_id:
            raise ValueError(
                f"Native predicate collision: {seen[label]!r} and {prop.property_id!r} "
                f"both map to {label!r}"
            )
        seen[label] = prop.property_id
        mapping[prop.property_id] = label
    return mapping


# ---------------------------------------------------------------------------
# Pure structural ontology packs (document, code, git)
# ---------------------------------------------------------------------------


def _release(
    classes: tuple[OntologyClass, ...], properties: tuple[OntologyProperty, ...]
) -> OntologyRelease:
    registry = OntologyRegistry(
        updated_at=_DEFINITION_TIME,
        classes=tuple(sorted(classes, key=lambda c: c.class_id)),
        properties=tuple(sorted(properties, key=lambda p: p.property_id)),
    )
    return registry.release("local-v1", at=_DEFINITION_TIME, created_by="synirmos:ontology")


_DOCUMENT_CLASSES: tuple[OntologyClass, ...] = (
    OntologyClass(
        class_id="onto:artifact",
        name="Artifact",
        definition="A structural repository or document artifact emitted by a deterministic parser.",
    ),
    OntologyClass(
        class_id="onto:folder",
        name="Folder",
        parent_ids=("onto:artifact",),
        definition="A logical directory path containing folders or files.",
    ),
    OntologyClass(
        class_id="onto:file",
        name="File",
        parent_ids=("onto:artifact",),
        definition="A path-addressed logical file across revisions.",
    ),
    OntologyClass(
        class_id="onto:file_version",
        name="FileVersion",
        parent_ids=("onto:artifact",),
        definition="An immutable content-addressed version of a file at a path.",
    ),
    OntologyClass(
        class_id="onto:section",
        name="Section",
        parent_ids=("onto:artifact",),
        definition="A structured heading section owned by a file version.",
    ),
    OntologyClass(
        class_id="onto:link_reference",
        name="LinkReference",
        definition="An unresolved syntactic link target emitted by a document parser.",
    ),
)

_DOCUMENT_PROPERTIES: tuple[OntologyProperty, ...] = (
    OntologyProperty(
        property_id="onto:contains",
        name="contains",
        domains=("onto:folder", "onto:file_version", "onto:section"),
        ranges=("onto:folder", "onto:file", "onto:section"),
        definition="Structural containment from folder to child or version to section.",
    ),
    OntologyProperty(
        property_id="onto:of_file",
        name="of file",
        domains=("onto:file_version",),
        ranges=("onto:file",),
        definition="Associates an immutable file version with its path-addressed file.",
    ),
    OntologyProperty(
        property_id="onto:references",
        name="references",
        domains=("onto:file_version", "onto:section"),
        ranges=("onto:link_reference",),
        definition="A syntactic document link reference.",
    ),
    OntologyProperty(
        property_id="onto:mentions",
        name="mentions",
        domains=("onto:artifact",),
        definition="Links a structural owner or passage context to an extracted entity candidate.",
    ),
    OntologyProperty(
        property_id="onto:path",
        name="path",
        domains=("onto:folder", "onto:file", "onto:file_version"),
        datatype=DatatypeProperty(kind="string"),
        definition="Normalized relative POSIX path within the source instance.",
    ),
    OntologyProperty(
        property_id="onto:blob_oid",
        name="blob oid",
        domains=("onto:file_version",),
        datatype=DatatypeProperty(kind="string"),
        definition="40-hex Git blob SHA-1 content digest of the file bytes.",
    ),
    OntologyProperty(
        property_id="onto:language",
        name="language",
        datatype=DatatypeProperty(kind="string"),
        definition="Normalized source language identifier (for example python, typescript, markdown).",
    ),
    OntologyProperty(
        property_id="onto:heading",
        name="heading",
        domains=("onto:section",),
        datatype=DatatypeProperty(kind="string"),
    ),
    OntologyProperty(
        property_id="onto:level",
        name="level",
        domains=("onto:section",),
        datatype=DatatypeProperty(kind="integer"),
    ),
    OntologyProperty(
        property_id="onto:slug",
        name="slug",
        domains=("onto:section",),
        datatype=DatatypeProperty(kind="string"),
    ),
    OntologyProperty(
        property_id="onto:target",
        name="target",
        domains=("onto:link_reference",),
        datatype=DatatypeProperty(kind="string"),
    ),
)

_CODE_CLASSES: tuple[OntologyClass, ...] = (
    OntologyClass(
        class_id="onto:code_symbol",
        name="CodeSymbol",
        definition="Language-neutral superclass of parsed code definitions.",
    ),
    OntologyClass(
        class_id="onto:class",
        name="Class",
        parent_ids=("onto:code_symbol",),
        definition="A class definition in any programming language.",
    ),
    OntologyClass(
        class_id="onto:interface",
        name="Interface",
        parent_ids=("onto:code_symbol",),
        definition="An interface or protocol contract definition.",
    ),
    OntologyClass(
        class_id="onto:type_alias",
        name="TypeAlias",
        parent_ids=("onto:code_symbol",),
        definition="A named type alias definition.",
    ),
    OntologyClass(
        class_id="onto:function",
        name="Function",
        parent_ids=("onto:code_symbol",),
        definition="A standalone or nested function definition.",
    ),
    OntologyClass(
        class_id="onto:method",
        name="Method",
        parent_ids=("onto:code_symbol",),
        definition="A method defined within a class or interface.",
    ),
    OntologyClass(
        class_id="onto:import_reference",
        name="ImportReference",
        definition="An unresolved syntactic module or symbol import reference.",
    ),
)

_CODE_PROPERTIES: tuple[OntologyProperty, ...] = (
    OntologyProperty(
        property_id="onto:defines",
        name="defines",
        domains=("onto:file_version", "onto:code_symbol"),
        ranges=("onto:code_symbol",),
        definition="Links a file version or enclosing symbol to a defined code symbol.",
    ),
    OntologyProperty(
        property_id="onto:imports",
        name="imports",
        domains=("onto:file_version", "onto:code_symbol"),
        ranges=("onto:import_reference",),
        definition="Links a file version or scope to an unresolved import reference.",
    ),
    OntologyProperty(
        property_id="onto:name",
        name="name",
        domains=("onto:code_symbol", "onto:import_reference"),
        datatype=DatatypeProperty(kind="string"),
    ),
    OntologyProperty(
        property_id="onto:qualname",
        name="qualname",
        domains=("onto:code_symbol",),
        datatype=DatatypeProperty(kind="string"),
    ),
    OntologyProperty(
        property_id="onto:line",
        name="line",
        domains=("onto:code_symbol",),
        datatype=DatatypeProperty(kind="integer"),
    ),
    OntologyProperty(
        property_id="onto:async",
        name="async",
        domains=("onto:code_symbol",),
        datatype=DatatypeProperty(kind="boolean"),
    ),
    OntologyProperty(
        property_id="onto:exported",
        name="exported",
        domains=("onto:code_symbol",),
        datatype=DatatypeProperty(kind="boolean"),
    ),
    OntologyProperty(
        property_id="onto:module",
        name="module",
        domains=("onto:import_reference",),
        datatype=DatatypeProperty(kind="string"),
    ),
    OntologyProperty(
        property_id="onto:specifier",
        name="specifier",
        domains=("onto:import_reference",),
        datatype=DatatypeProperty(kind="string"),
    ),
    OntologyProperty(
        property_id="onto:alias",
        name="alias",
        datatype=DatatypeProperty(kind="string", relation_predicates=("onto:imports",)),
    ),
)

_GIT_CLASSES: tuple[OntologyClass, ...] = (
    OntologyClass(
        class_id="onto:commit",
        name="Commit",
        definition="A Git commit identified by its SHA.",
    ),
    OntologyClass(
        class_id="onto:change",
        name="Change",
        definition="A parent-qualified file change emitted from a Git comparison.",
    ),
)

_GIT_PROPERTIES: tuple[OntologyProperty, ...] = (
    OntologyProperty(
        property_id="onto:has_change",
        name="has change",
        domains=("onto:commit",),
        ranges=("onto:change",),
    ),
    OntologyProperty(
        property_id="onto:compared_against",
        name="compared against",
        domains=("onto:change",),
        ranges=("onto:commit",),
    ),
    OntologyProperty(
        property_id="onto:old_version",
        name="old version",
        domains=("onto:change",),
        ranges=("onto:file_version",),
    ),
    OntologyProperty(
        property_id="onto:new_version",
        name="new version",
        domains=("onto:change",),
        ranges=("onto:file_version",),
    ),
    OntologyProperty(
        property_id="onto:modifies",
        name="modifies",
        domains=("onto:change",),
        ranges=("onto:file",),
    ),
    OntologyProperty(
        property_id="onto:deletes",
        name="deletes",
        domains=("onto:change",),
        ranges=("onto:file",),
    ),
    OntologyProperty(
        property_id="onto:sha",
        name="sha",
        domains=("onto:commit",),
        datatype=DatatypeProperty(kind="string"),
    ),
    OntologyProperty(
        property_id="onto:status",
        name="status",
        domains=("onto:change",),
        datatype=DatatypeProperty(kind="string"),
    ),
    OntologyProperty(
        property_id="onto:comparison",
        name="comparison",
        domains=("onto:change",),
        datatype=DatatypeProperty(kind="string"),
    ),
)


def structural_release(*packs: StructuralPack) -> OntologyRelease:
    """Build a pure ``OntologyRelease`` combining the requested structural packs.

    Defaults to ``("document", "code", "git")``. Every pack includes the base
    ``document`` pack (``Artifact``, ``Folder``, ``File``, ``FileVersion``,
    ``Section``, ``LinkReference``) so cross-parser joins share one vocabulary.
    """
    selected = packs if packs else ("document", "code", "git")
    valid = {"document", "code", "git"}
    unknown = [pack for pack in selected if pack not in valid]
    if unknown:
        raise ValueError(f"Unknown structural ontology pack(s): {unknown!r}")
    classes: dict[str, OntologyClass] = {c.class_id: c for c in _DOCUMENT_CLASSES}
    properties: dict[str, OntologyProperty] = {p.property_id: p for p in _DOCUMENT_PROPERTIES}
    if "code" in selected:
        for cls in _CODE_CLASSES:
            classes[cls.class_id] = cls
        for prop in _CODE_PROPERTIES:
            properties[prop.property_id] = prop
    if "git" in selected:
        for cls in _GIT_CLASSES:
            classes[cls.class_id] = cls
        for prop in _GIT_PROPERTIES:
            properties[prop.property_id] = prop
    return _release(tuple(classes.values()), tuple(properties.values()))


DOCUMENT_ONTOLOGY_RELEASE = structural_release("document")
CODE_ONTOLOGY_RELEASE = structural_release("code")
GIT_ONTOLOGY_RELEASE = structural_release("git")
STRUCTURAL_ONTOLOGY_RELEASE = structural_release("document", "code", "git")
