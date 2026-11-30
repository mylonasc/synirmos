"""Canonical ontology document: the versioned (Turtle + policy manifest) pair.

S2-01/S2-02: this pair is the canonical representation. `OntologyRegistry`
is the mutable authoring builder; `OntologyDocument` and `OntologyRelease`
are immutable. Conversions are explicit (`from_registry`, `author`,
`release`); nothing here edits storage (Stage 3 owns persistence).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ...core.contracts import json_fingerprint
from .models import OntologyRelease
from .rdf import (
    DEFAULT_BASE_IRI,
    document_canonical_hash,
    document_manifest_pair,
    import_ontology_document,
    manifest_fingerprint,
)
from .registry import OntologyRegistry

if TYPE_CHECKING:
    from .native import CompiledRelease

__all__ = ["OntologyDocument", "load_seed_document"]


@dataclass(frozen=True)
class OntologyDocument:
    """Immutable canonical pair: Turtle bytes plus verified policy manifest.

    The manifest is deep-copied and verified at construction, and the pair
    fingerprint is fixed then; mutating a caller-held dict cannot change it.
    """

    version: str
    base_iri: str
    document: bytes
    manifest: dict
    supersedes: str | None = None

    def __post_init__(self) -> None:
        manifest = json.loads(json.dumps(self.manifest, sort_keys=True))
        if manifest_fingerprint(manifest) != manifest.get("manifest_fingerprint"):
            raise ValueError("policy manifest fingerprint does not match content")
        try:
            digest = document_canonical_hash(self.document)
        except Exception as exc:
            raise ValueError(f"invalid canonical document: {exc}") from exc
        if digest != manifest.get("document_sha256"):
            raise ValueError("policy manifest does not match this document")
        object.__setattr__(self, "manifest", manifest)
        object.__setattr__(
            self,
            "_fingerprint",
            json_fingerprint(
                {
                    "document_sha256": manifest["document_sha256"],
                    "manifest_fingerprint": manifest_fingerprint(manifest),
                    "version": self.version,
                    "base_iri": self.base_iri,
                }
            ),
        )

    @property
    def fingerprint(self) -> str:
        """Pair identity covering both artifacts (INV-02 compatibility rule)."""

        return self._fingerprint

    @classmethod
    def from_registry(
        cls,
        registry: OntologyRegistry,
        *,
        version: str,
        base_iri: str = DEFAULT_BASE_IRI,
        supersedes: str | None = None,
    ) -> OntologyDocument:
        """Freeze a builder state into the canonical pair."""

        document, manifest = document_manifest_pair(
            registry, version=version, base_iri=base_iri, supersedes=supersedes
        )
        return cls(
            version=version,
            base_iri=base_iri,
            document=document,
            manifest=manifest,
            supersedes=supersedes,
        )

    def write(self, directory: Path | str, name: str) -> tuple[Path, Path]:
        """Write `<name>.ttl` + `<name>.policy.json` into a directory."""

        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        ttl_path = target / f"{name}.ttl"
        manifest_path = target / f"{name}.policy.json"
        ttl_path.write_bytes(self.document)
        manifest_path.write_text(
            json.dumps(self.manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return ttl_path, manifest_path

    @classmethod
    def read(
        cls, directory: Path | str, name: str, *, base_iri: str = DEFAULT_BASE_IRI
    ) -> OntologyDocument:
        """Read a verified pair back; tampering fails at construction."""

        target = Path(directory)
        manifest = json.loads((target / f"{name}.policy.json").read_text(encoding="utf-8"))
        return cls(
            version=manifest["release_version"],
            base_iri=manifest.get("base_iri", base_iri),
            document=(target / f"{name}.ttl").read_bytes(),
            manifest=manifest,
            supersedes=manifest.get("supersedes"),
        )

    def author(self) -> OntologyRegistry:
        """Open the pair as a mutable builder (same content and version)."""

        return import_ontology_document(self.document, manifest=self.manifest).registry

    def release(self, *, at: datetime, created_by: str) -> OntologyRelease:
        """Project the exact pair into an immutable, fingerprinted release."""

        registry = import_ontology_document(self.document, manifest=self.manifest).registry
        return registry.release(
            version=self.version,
            at=at,
            created_by=created_by,
            supersedes=self.supersedes,
        )

    def compile(self, *, at: datetime, created_by: str) -> CompiledRelease:
        """Run both projections from the exact pair (S2-06/S2-07 target flow)."""

        from .native import NativeOntologyCompiler

        return NativeOntologyCompiler().compile(self.release(at=at, created_by=created_by))


def load_seed_document() -> OntologyDocument:
    """Read the packaged seed pair; it carries no clock of its own."""

    from importlib.resources import files

    resources = files("synirmos.processing.ontology") / "resources"
    manifest_path = resources / "seed_ontology.policy.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    document = (resources / "seed_ontology.ttl").read_bytes()
    assert manifest["document_sha256"] == document_canonical_hash(document), (
        "packaged seed pair is internally inconsistent"
    )
    return OntologyDocument(
        version=manifest["release_version"],
        base_iri=manifest["base_iri"],
        document=document,
        manifest=manifest,
        supersedes=manifest.get("supersedes"),
    )
