"""Immutable canonical bundle persistence: artifact + activation, no members.

S3-01/S3-02/S3-05/S3-07: each release publishes its canonical pair
(Turtle document + policy manifest, chunked only when oversized) as one
immutable bundle record, then a final activation marker. Loading verifies
the hash chain and projects the release through the canonical import, so
metadata and logical semantics survive by construction. The v3 member-based
layout stays readable through the frozen legacy path (S3-08).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime

from ...core.contracts import contract_id
from ...core.graph import (
    ApprovalStatus,
    EntityValue,
    EntityWrite,
    GraphProfile,
    Properties,
    VersionIntent,
    Visibility,
    WriteContext,
)
from ...core.temporal import RevisionTiming, ValidInterval
from ...processing.ontology.artifacts import validate_release
from ...processing.ontology.document import OntologyDocument
from ...processing.ontology.models import OntologyRelease
from ...processing.ontology.native import NativeOntologyCompiler
from ...processing.ontology.rdf import manifest_fingerprint
from ...processing.ontology.registry import OntologyRegistry
from ..batches import MappingItem
from ..errors import ReadIntegrityError
from ..ontology import ontology_bundle_profile, record_fingerprint

FORMAT_V4 = "synirmos-ontology-release-v4"

#: Documents above this size split into content-addressed chunk records so
#: every single record stays far below the default 1 MiB publication budget.
DEFAULT_MAX_CHUNK_BYTES = 256 * 1024


@dataclass(frozen=True)
class OntologyBundleMapper:
    source_instance: str = "ontology:releases"
    approval: ApprovalStatus = ApprovalStatus.APPROVED
    profile: GraphProfile = field(default_factory=ontology_bundle_profile)
    max_chunk_bytes: int = DEFAULT_MAX_CHUNK_BYTES
    compiler: NativeOntologyCompiler = field(
        default_factory=NativeOntologyCompiler, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if self.max_chunk_bytes < 4:
            raise ValueError("max_chunk_bytes must be at least 4 to hold any UTF-8 codepoint")

    @property
    def collection_id(self) -> str:
        return contract_id("collection", self.source_instance, "ontology")

    def release_id(self, version: str) -> str:
        """Qualified immutable activation identity, also used by release pins."""

        return contract_id("ontology-release-v4", self.source_instance, version)

    def bundle_id(self, version: str) -> str:
        return contract_id("ontology-bundle-v4", self.source_instance, version)

    def chunk_id(self, version: str, index: int) -> str:
        return contract_id("ontology-bundle-chunk-v4", self.source_instance, version, str(index))

    def context(self, *, run_id: str, capture_id: str) -> WriteContext:
        return WriteContext(
            run_id=run_id,
            operation_id=contract_id(
                "operation", self.source_instance, self.profile.fingerprint, capture_id
            ),
            mapping=self.profile.mapping,
            profile_fingerprint=self.profile.fingerprint,
        )

    def project(
        self, release: OntologyRelease, *, document: OntologyDocument | None = None
    ) -> Iterator[MappingItem]:
        """Publish chunks (if any), then the bundle, then the activation last.

        With ``document`` the original canonical pair is persisted after
        verifying it projects to exactly ``release``. Without it the pair is
        reconstructed from the release — an explicit migration path — and the
        same exactness check runs before anything is yielded, so a release
        that cannot round-trip never publishes. Fixed per-record retry keys
        reject divergent reuse of a source/version. The bounded writer may
        use several native transactions: a prefix without the activation
        cannot become active.
        """

        validate_release(release)
        if document is None:
            document = OntologyDocument.from_registry(
                _registry_for(release), version=release.version, supersedes=release.supersedes
            )
        verify_exact_projection(release, document)
        manifest = document.manifest
        compilation = self.compiler.compile(release)
        timing = RevisionTiming(
            valid=ValidInterval(start=release.created_at),
            observed_at=release.created_at,
            info_horizon=release.created_at,
        )
        visibility = Visibility(
            source_instance=self.source_instance,
            collection_ids=(self.collection_id,),
            approval=self.approval,
            timing=timing,
        )
        raw = document.document
        if len(raw) <= self.max_chunk_bytes:
            chunks: list[dict] = []
            payload: dict = {"document": raw.decode("utf-8")}
        else:
            parts = _split_utf8_chunks(raw, self.max_chunk_bytes)
            chunks = [
                {
                    "index": index,
                    "chunk_id": self.chunk_id(release.version, index),
                    "sha256": hashlib.sha256(part).hexdigest(),
                }
                for index, part in enumerate(parts)
            ]
            payload = {"chunks": chunks}
            for index, part in enumerate(parts):
                yield self._write(
                    EntityValue(
                        entity_id=self.chunk_id(release.version, index),
                        labels=("OntologyBundleChunk",),
                        visibility=visibility,
                        properties=Properties(
                            {
                                "format": FORMAT_V4,
                                "version": release.version,
                                "index": index,
                                "sha256": chunks[index]["sha256"],
                                "text": part.decode("utf-8"),
                            }
                        ),
                    )
                )
        bundle = EntityValue(
            entity_id=self.bundle_id(release.version),
            labels=("OntologyBundle",),
            visibility=visibility,
            properties=Properties(
                {
                    "format": FORMAT_V4,
                    "version": release.version,
                    "created_at": release.created_at.isoformat(),
                    "created_by": release.created_by,
                    "supersedes": release.supersedes,
                    "base_iri": document.base_iri,
                    "manifest": manifest,
                    **payload,
                    "compiler_mapping": compilation.binding.mapping.model_dump(mode="json"),
                    "native_revision": compilation.binding.native_revision,
                    "native_profile": compilation.binding.native_profile,
                    "extraction_schema_fingerprint": compilation.binding.extraction_schema_fingerprint,
                    "extraction_only_constraints": list(
                        compilation.binding.extraction_only_constraints
                    ),
                    "release_fingerprint": release.fingerprint,
                    "compilation": compilation.binding.model_dump(mode="json"),
                }
            ),
        )
        yield self._write(bundle)
        yield self._write(
            EntityValue(
                entity_id=self.release_id(release.version),
                labels=("OntologyRelease",),
                visibility=visibility,
                properties=Properties(
                    {
                        "format": FORMAT_V4,
                        "version": release.version,
                        "created_at": release.created_at.isoformat(),
                        "bundle_id": bundle.entity_id,
                        "bundle_fingerprint": record_fingerprint(bundle),
                        "document_sha256": manifest["document_sha256"],
                        "manifest_fingerprint": manifest["manifest_fingerprint"],
                    }
                ),
            )
        )

    def _write(self, value: EntityValue) -> EntityWrite:
        intent = VersionIntent(
            version_key=contract_id("intent", FORMAT_V4, self.profile.fingerprint, value.entity_id)
        )
        return EntityWrite.model_validate(value.model_dump(mode="json") | {"intent": intent})


def _split_utf8_chunks(raw: bytes, max_chunk_bytes: int) -> list[bytes]:
    """Split UTF-8 bytes into chunks of at most ``max_chunk_bytes`` on codepoint boundaries."""
    if max_chunk_bytes < 4:
        raise ValueError("max_chunk_bytes must be at least 4 to hold any UTF-8 codepoint")
    parts: list[bytes] = []
    start = 0
    total = len(raw)
    while start < total:
        end = min(start + max_chunk_bytes, total)
        if end < total:
            while end > start and 0x80 <= raw[end] <= 0xBF:
                end -= 1
            if end == start:
                raise ValueError("invalid UTF-8 sequence in ontology document")
        parts.append(raw[start:end])
        start = end
    return parts


def _registry_for(release: OntologyRelease) -> OntologyRegistry:
    """Transient builder holding exactly the frozen release members."""

    return OntologyRegistry(
        version=0,
        classes=release.classes,
        properties=release.properties,
        updated_at=release.created_at,
    )


def load_bundle_release(marker, records: dict) -> OntologyRelease:
    """Verify the bundle hash chain and project the exact release.

    Anything missing, mutated, mislabeled or misbound raises
    `ReadIntegrityError`: a partial or tampered publication never loads.
    """

    try:
        props = marker.properties.to_dict()
        if props["format"] != FORMAT_V4:
            raise ValueError("unsupported ontology storage format")
        bundle = records[props["bundle_id"]]
        if (
            bundle.labels != ("OntologyBundle",)
            or record_fingerprint(bundle) != props["bundle_fingerprint"]
        ):
            raise ValueError("ontology activation/bundle mismatch")
        body = bundle.properties.to_dict()
        if body["format"] != FORMAT_V4:
            raise ValueError("unsupported ontology bundle format")
        manifest = body["manifest"]
        if manifest_fingerprint(manifest) != props["manifest_fingerprint"]:
            raise ValueError("ontology activation/manifest mismatch")
        if "document" in body:
            raw = body["document"].encode("utf-8")
        else:
            parts = []
            for ref in sorted(body["chunks"], key=lambda c: c["index"]):
                chunk = records[ref["chunk_id"]]
                if chunk.labels != ("OntologyBundleChunk",):
                    raise ValueError("ontology chunk mislabeled")
                text = chunk.properties.to_dict()["text"].encode("utf-8")
                if hashlib.sha256(text).hexdigest() != ref["sha256"]:
                    raise ValueError("ontology chunk content mismatch")
                parts.append(text)
            raw = b"".join(parts)
        if manifest["document_sha256"] != props["document_sha256"]:
            raise ValueError("ontology activation/document mismatch")
        document = OntologyDocument(
            version=body["version"],
            base_iri=body["base_iri"],
            document=raw,
            manifest=manifest,
            supersedes=body.get("supersedes"),
        )
        release = document.release(
            at=datetime.fromisoformat(body["created_at"]), created_by=body["created_by"]
        )
        if (
            release.version != props["version"]
            or release.created_at != datetime.fromisoformat(props["created_at"])
            or release.created_at != marker.visibility.timing.valid.start
            or bundle.visibility != marker.visibility
        ):
            raise ValueError("ontology release identity mismatch")
        if release.fingerprint != body["release_fingerprint"]:
            raise ValueError("ontology bundle/release mismatch")
        return release
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ReadIntegrityError(
            f"incomplete or inconsistent exact ontology bundle: {exc}"
        ) from exc


def verify_exact_projection(release: OntologyRelease, document: OntologyDocument) -> None:
    """Fail closed unless the pair projects to exactly ``release``.

    Publication runs this before yielding any record, so the writer can never
    emit a bundle whose canonical import disagrees with the advertised release.
    """

    projected = document.release(at=release.created_at, created_by=release.created_by)
    if projected != release:
        raise ValueError("canonical document does not project to the exact release")


def publish_bundle_release(
    store,
    release: OntologyRelease,
    *,
    mapper,
    policy,
    run_id: str,
    limits=None,
    document: OntologyDocument | None = None,
) -> OntologyRelease:
    """Publish a release through the bundle layout; returns the release.

    Pass the original canonical ``document`` for exact document publication;
    without it the pair is reconstructed from the release (migration path).
    Either way the exact projection is verified before any write.
    """

    from ..composition import publish_items

    publish_items(
        store,
        mapper.project(release, document=document),
        mapper=mapper,
        policy=policy,
        run_id=run_id,
        capture_id=release.version,
        limits=limits,
    )
    return release


def migrate_release_to_bundle(
    store, release: OntologyRelease, *, mapper=None, policy, run_id: str, limits=None
) -> OntologyRelease:
    """Republish an already-loaded (e.g. v3) release through the bundle layout."""

    return publish_bundle_release(
        store,
        release,
        mapper=mapper or OntologyBundleMapper(),
        policy=policy,
        run_id=run_id,
        limits=limits,
    )
