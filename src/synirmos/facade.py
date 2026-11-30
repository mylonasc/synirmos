"""Simplified public API over the merged ontology internals (Stage 6).

`Synirmos.open` is the one obvious entry point. The facade composes stores,
documents, bundles, scoped sessions and retrieval; it never invents
principals, policies, or approvals — the host supplies every trust input.
All lower-level mappers, readers, pins and policies remain importable for
advanced use.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from .core.context import EvidenceRecord
from .core.contracts import SourceKey, json_fingerprint
from .core.documents import TextDocument
from .core.graph import (
    ApprovalStatus,
    GraphWriteBatch,
    Properties,
    ScopeGrant,
    ScopeRequest,
    Visibility,
    WriteContext,
)
from .core.models import ensure_utc
from .core.temporal import ReadPoint, RevisionTiming, ValidInterval
from .parsing.chunking import ChunkingSettings, LangChainChunker
from .parsing.text import TextParser
from .processing.ontology.document import OntologyDocument
from .processing.ontology.models import OntologyClass, OntologyRelease
from .processing.ontology.registry import OntologyRegistry
from .retrieval.retriever import retrieve
from .sources.text_document import capture_text
from .storage.composition import open_graph_store, publish_items, scoped_session
from .storage.mappings.document import DocumentMapper
from .storage.mappings.evidence import EvidenceMapper
from .storage.write_policy import WritePolicy

__all__ = [
    "KnowledgeStore",
    "OntologyGateway",
    "PublishedRelease",
    "Session",
    "Synirmos",
    "TrustedAccess",
]


@dataclass(frozen=True)
class TrustedAccess:
    """Host-issued read authority; constructing it grants nothing by itself."""

    principal_id: str
    authorization_fingerprint: str
    source_instances: tuple[str, ...]
    collection_ids: tuple[str, ...]
    approvals: tuple[ApprovalStatus, ...] = (ApprovalStatus.APPROVED,)


@dataclass(frozen=True)
class PublishedRelease:
    """A release plus the activation ID that selects it exactly."""

    release: OntologyRelease
    activation_id: str


class OntologyGateway:
    """Straightforward ontology import, authoring, publication and export."""

    def __init__(self, store, *, run_id: str) -> None:
        self._store = store
        self._run_id = run_id

    def blank(self, *, at: datetime) -> OntologyRegistry:
        """Start authoring from an empty working set."""

        return OntologyRegistry(updated_at=ensure_utc(at))

    def load(self, directory: str | Path, name: str) -> OntologyDocument:
        """Read a verified canonical pair from `<name>.ttl` + `<name>.policy.json`."""

        return OntologyDocument.read(directory, name)

    def import_document(self, document: bytes, *, manifest: dict) -> OntologyRegistry:
        """Validate an interchange pair and open it as a mutable builder."""

        from .processing.ontology.rdf import import_ontology_document

        return import_ontology_document(document, manifest=manifest).registry

    def publish(
        self, document: OntologyDocument, *, policy: WritePolicy, run_id: str | None = None
    ) -> PublishedRelease:
        """Publish the original pair through the bundle layout (S3/S4 path)."""

        from .storage.mappings.ontology_bundle import OntologyBundleMapper

        mapper = OntologyBundleMapper()
        release = document.release(at=document_release_at(document), created_by=policy.principal_id)
        publish_items(
            self._store,
            mapper.project(release, document=document),
            mapper=mapper,
            policy=policy,
            run_id=run_id or self._run_id,
            capture_id=release.version,
        )
        return PublishedRelease(release=release, activation_id=mapper.release_id(release.version))

    def export(self, document: OntologyDocument, directory: str | Path, name: str):
        """Write a canonical pair for interchange or review."""

        return document.write(directory, name)


def document_release_at(document: OntologyDocument) -> datetime:
    """Release timestamp carried by the pair's manifest export time."""

    return datetime.fromisoformat(document.manifest["exported_at"])


class Session:
    """An open scoped session with same-pin ontology policy and retrieval."""

    def __init__(self, session, *, activation_id: str) -> None:
        self._session = session
        self._activation_id = activation_id

    @property
    def scope(self):
        return self._session.scope

    @property
    def reader(self):
        """Borrowed reader for advanced same-pin reads; prefer retrieve()."""

        return self._session.reader

    def retrieve(self, text: str, **bounds) -> dict:
        """Cited retrieval under the session's exact scope and ontology pin."""

        from .storage.mappings.ontology import GraphOntologyContextProvider

        return retrieve(
            text,
            self._session.scope,
            reader=self._session.reader,
            ontology=GraphOntologyContextProvider(),
            expected_release_id=self._activation_id,
            **bounds,
        )


class KnowledgeStore:
    """An open knowledge store; owns the native lifetime, nothing else."""

    def __init__(self, store, *, run_id: str) -> None:
        self._store = store
        self._run_id = run_id
        self.ontologies = OntologyGateway(store, run_id=run_id)

    def close(self) -> None:
        self._store.close()

    def __enter__(self) -> KnowledgeStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def ingest_text(
        self,
        key: str,
        title: str,
        body: str,
        *,
        source_instance: str,
        policy: WritePolicy,
        run_id: str | None = None,
        at: ReadPoint,
        approval: ApprovalStatus = ApprovalStatus.PROPOSED,
        media_type: str = "text/markdown",
    ) -> str:
        """Capture, parse, chunk and publish one text document with evidence.

        Ingested content defaults to PROPOSED: the host opts into APPROVED
        explicitly. Returns the revision document ID.
        """

        timing = RevisionTiming(
            valid=ValidInterval(start=at.valid_time),
            observed_at=at.valid_time,
            info_horizon=at.info_horizon,
        )
        captured = capture_text(
            body,
            document=TextDocument(
                key=SourceKey(source_instance=source_instance, native_key=key),
                title=title,
            ),
            timing=timing,
            media_type=media_type,
        )
        parsed = TextParser().parse(captured.revision, captured.data)
        chunks = list(LangChainChunker(ChunkingSettings()).chunk(captured.revision, captured.data))
        visibility = Visibility(
            source_instance=source_instance,
            collection_ids=tuple(policy.collection_ids),
            approval=approval,
            timing=timing,
        )
        evidence_mapper = EvidenceMapper()
        evidence_writer = self._store.writer(profile=evidence_mapper.profile, policy=policy)
        evidence_ids: dict[str, tuple[str, ...]] = {}
        for index, chunk in enumerate(chunks):
            record = EvidenceRecord(
                evidence_id=f"ev:{key}:{index:04d}",
                version_id="v1",
                visibility=visibility,
                span=chunk.span,
                properties=Properties({"quote": chunk.span.extract(captured.data).decode()}),
            )
            evidence_writer.write(
                GraphWriteBatch(
                    context=WriteContext(
                        run_id=run_id or self._run_id,
                        operation_id=f"ingest:{key}:{index}",
                        mapping=evidence_mapper.profile.mapping,
                        profile_fingerprint=evidence_mapper.profile.fingerprint,
                    ),
                    entities=(evidence_mapper.project(record),),
                )
            )
            evidence_ids[chunk.occurrence_id] = (record.evidence_id,)
        mapper = DocumentMapper(source_instance, approval=approval)
        publish_items(
            self._store,
            mapper.project(
                captured.revision,
                parsed,
                chunks,
                captured.data,
                chunk_evidence_ids=evidence_ids,
            ),
            mapper=mapper,
            policy=policy,
            run_id=run_id or self._run_id,
            capture_id=key,
        )
        return captured.revision.document.document_id

    @contextmanager
    def session(
        self,
        *,
        ontology: PublishedRelease,
        access: TrustedAccess,
        known_at: ReadPoint,
        ontology_profile=None,
    ) -> Iterator[Session]:
        """Open a scoped session pinned to the exact ontology activation."""

        from .storage.mappings.ontology_bundle import OntologyBundleMapper
        from .storage.readers import GestaltReadSessionFactory

        profile = ontology_profile or OntologyBundleMapper().profile
        factory = GestaltReadSessionFactory(self._store)
        pin = factory.pin(
            point=known_at,
            graph_profile_fingerprint=profile.fingerprint,
            ontology_release=ontology.activation_id,
        )
        grant = ScopeGrant(
            principal_id=access.principal_id,
            authorization_fingerprint=access.authorization_fingerprint,
            snapshot=pin,
            collection_ids=tuple(access.collection_ids),
            source_instances=tuple(access.source_instances),
            approvals=tuple(access.approvals),
        )
        with scoped_session(
            self._store,
            grant=grant,
            request=ScopeRequest(
                point=known_at, limits=grant.limits, approvals=tuple(access.approvals)
            ),
        ) as inner:
            yield Session(inner, activation_id=ontology.activation_id)


class Synirmos:
    """One obvious entry point for opening a Synirmos knowledge store."""

    @classmethod
    @contextmanager
    def open(cls, path: str | Path, *, run_id: str = "synirmos") -> Iterator[KnowledgeStore]:
        """Open (creating if needed) a knowledge store with profile indexes."""

        from .storage.ontology import ontology_bundle_profile

        with open_graph_store(path, profile=ontology_bundle_profile(), run_id=run_id) as store:
            yield KnowledgeStore(store, run_id=run_id)


def demo() -> dict:
    """Offline canonical flow: author, publish, ingest, retrieve with citations."""

    from datetime import UTC

    moment = datetime(2026, 11, 30, tzinfo=UTC)
    at = ReadPoint(valid_time=moment, info_horizon=moment)
    with TemporaryDirectory(prefix="synirmos-facade-demo-") as directory:
        with Synirmos.open(directory, run_id="demo") as kg:
            from .storage.mappings.document import DocumentMapper
            from .storage.mappings.ontology_bundle import OntologyBundleMapper

            onto_collection = OntologyBundleMapper().collection_id
            doc_collection = DocumentMapper("documents:demo").collection_id
            registry = kg.ontologies.blank(at=moment)
            registry, _ = registry.register_class(
                OntologyClass(class_id="onto:artifact", name="Artifact"), at=moment
            )
            document = OntologyDocument.from_registry(registry, version="v1")
            policy = WritePolicy(
                principal_id="demo",
                authorization_fingerprint=json_fingerprint("demo"),
                source_instances=("ontology:releases", "documents:demo"),
                collection_ids=(onto_collection, doc_collection),
                approvals=(ApprovalStatus.APPROVED,),
            )
            published = kg.ontologies.publish(document, policy=policy, run_id="demo")
            kg.ingest_text(
                "guide",
                "Guide",
                "Ada holds the artifact.",
                source_instance="documents:demo",
                policy=policy,
                run_id="demo",
                at=at,
                approval=ApprovalStatus.APPROVED,
            )
            access = TrustedAccess(
                principal_id="demo",
                authorization_fingerprint=json_fingerprint("demo"),
                source_instances=("ontology:releases", "documents:demo"),
                collection_ids=(onto_collection, doc_collection),
            )
            with kg.session(ontology=published, access=access, known_at=at) as session:
                result = session.retrieve("Ada holds")
    assert result["status"] == "complete" and not result["uncited_record_ids"]
    return {
        "release_fingerprint": published.release.fingerprint,
        "chunk_ids": result["chunk_ids"],
        "citations": len(result["citations"]),
    }


if __name__ == "__main__":
    import json as _json

    print(_json.dumps(demo(), indent=2, sort_keys=True))
