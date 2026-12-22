"""Simplified public API over the merged ontology internals (Stage 6).

`Synirmos.open` is the one obvious entry point. The facade composes stores,
documents, bundles, scoped sessions and retrieval; it never invents
principals, policies, or approvals — the host supplies every trust input.
All lower-level mappers, readers, pins and policies remain importable for
advanced use.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from .core.context import EvidenceRecord
from .core.contracts import SourceKey, contract_id, json_fingerprint
from .core.documents import TextDocument
from .core.graph import (
    ApprovalStatus,
    Properties,
    ScopeGrant,
    ScopeRequest,
    Visibility,
)
from .core.models import ensure_utc
from .core.reasoning import PointReasoningLimits, ReasoningSession, RulePack, WorldAccessibility
from .core.supports import (
    ReviewedEqualityMerge,
    ReviewedEqualityUnmerge,
    ReviewedSupportChange,
)
from .core.synthesis import SynthesisDecision, SynthesisRetraction
from .core.temporal import ReadPoint, RevisionTiming, ValidInterval
from .parsing.chunking import ChunkingSettings, LangChainChunker
from .parsing.text import TextParser
from .processing.ontology.document import OntologyDocument
from .processing.ontology.models import OntologyClass, OntologyRelease
from .processing.ontology.rdf import import_ontology_document
from .processing.ontology.registry import OntologyRegistry
from .retrieval.retriever import retrieve
from .sources.text_document import capture_text
from .storage.batches import iter_write_batches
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

        return import_ontology_document(
            document, base_iri=manifest["base_iri"], manifest=manifest
        ).registry

    def publish(
        self,
        document: OntologyDocument,
        *,
        at: datetime,
        policy: WritePolicy,
        run_id: str | None = None,
    ) -> PublishedRelease:
        """Publish the original pair at the host's approval/publication time."""

        from .storage.mappings.ontology_bundle import OntologyBundleMapper

        mapper = OntologyBundleMapper()
        release = document.release(at=at, created_by=policy.principal_id)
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


class Session:
    """An open scoped session with same-pin ontology policy and retrieval."""

    def __init__(self, session, *, ontology: PublishedRelease) -> None:
        self._session = session
        self._ontology = ontology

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
            ontology=GraphOntologyContextProvider(expected_release=self._ontology.release),
            expected_release_id=self._ontology.activation_id,
            **bounds,
        )

    def reasoning(
        self, *, frozen_reads: Mapping[str, bytes], limits: PointReasoningLimits | None = None
    ) -> ReasoningSession:
        """Borrow bounded point entailment at this pin, with host-supplied frozen bytes."""
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.point_reasoning import GestaltPointReasoningSession

        return GestaltPointReasoningSession(
            self.reader,
            GraphOntologyContextProvider(expected_release=self._ontology.release),
            frozen_reads=frozen_reads,
            limits=limits,
        )


class KnowledgeStore:
    """An open knowledge store; owns the native lifetime, nothing else."""

    def __init__(self, store, *, run_id: str) -> None:
        self._store = store
        self._run_id = run_id
        self.ontologies = OntologyGateway(store, run_id=run_id)

    def close(self) -> None:
        self._store.close()

    def revise_support(
        self,
        session: Session,
        change: ReviewedSupportChange,
        *,
        policy: WritePolicy,
        frozen_reads: Mapping[str, bytes] | None = None,
        source_instance: str = "resolution:canonical",
    ):
        """Record a trusted reviewed correction or retraction of one published support."""
        from .runtime.supports import revise_published_support
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.mappings.resolved import ResolvedMapper

        reader = self._review_reader(session)
        ontology = GraphOntologyContextProvider(
            expected_release=session._ontology.release
        ).select_pinned(reader=reader)
        mapper = ResolvedMapper(
            source_instance=source_instance,
            domain_predicates=tuple(
                p.property_id
                for p in ontology.release.properties
                if p.datatype is None and p.status.value == "active"
            ),
        )
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        return revise_published_support(
            change,
            reader=reader,
            ontology=ontology,
            mapper=mapper,
            writer=writer,
            run_id=self._run_id,
            frozen_reads=frozen_reads,
        )

    def merge_entities(
        self,
        session: Session,
        decision: ReviewedEqualityMerge,
        *,
        policy: WritePolicy,
        source_instance: str = "resolution:reviewed-identity",
    ):
        """Publish one host-approved identity decision as an audited temporal record."""
        from .runtime.equality import merge_reviewed_equality
        from .storage.mappings.equality import EqualityMapper
        from .storage.mappings.ontology import GraphOntologyContextProvider

        reader = self._review_reader(session)
        ontology = GraphOntologyContextProvider(
            expected_release=session._ontology.release
        ).select_pinned(reader=reader)
        mapper = EqualityMapper(source_instance=source_instance)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        return merge_reviewed_equality(
            decision,
            reader=reader,
            ontology=ontology,
            mapper=mapper,
            writer=writer,
            run_id=self._run_id,
        )

    def unmerge_entities(
        self,
        session: Session,
        decision: ReviewedEqualityUnmerge,
        *,
        policy: WritePolicy,
        source_instance: str = "resolution:reviewed-identity",
    ):
        """Retract one exact approved identity decision; separation is restored on read."""
        from .runtime.equality import unmerge_reviewed_equality
        from .storage.mappings.equality import EqualityMapper
        from .storage.mappings.ontology import GraphOntologyContextProvider

        reader = self._review_reader(session)
        ontology = GraphOntologyContextProvider(
            expected_release=session._ontology.release
        ).select_pinned(reader=reader)
        mapper = EqualityMapper(source_instance=source_instance)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        return unmerge_reviewed_equality(
            decision,
            reader=reader,
            ontology=ontology,
            mapper=mapper,
            writer=writer,
            run_id=self._run_id,
        )

    def record_synthesis(
        self,
        session: Session,
        decision: SynthesisDecision,
        revisions: Mapping[str, bytes],
        *,
        policy: WritePolicy,
        source_instance: str = "synthesis:reviewed",
    ):
        """Publish one host-approved cross-chunk synthesis as an audited temporal record.

        ``revisions`` must carry the frozen bytes of every cited source revision;
        each span is re-verified against its own revision before anything is written.
        """
        from .runtime.synthesis import record_reviewed_synthesis
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.mappings.synthesis import SynthesisMapper

        reader = self._review_reader(session)
        ontology = GraphOntologyContextProvider(
            expected_release=session._ontology.release
        ).select_pinned(reader=reader)
        mapper = SynthesisMapper(source_instance=source_instance)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        return record_reviewed_synthesis(
            decision,
            reader=reader,
            ontology=ontology,
            revisions=dict(revisions),
            mapper=mapper,
            writer=writer,
            run_id=self._run_id,
        )

    def retract_synthesis(
        self,
        session: Session,
        retraction: SynthesisRetraction,
        *,
        policy: WritePolicy,
        source_instance: str = "synthesis:reviewed",
    ):
        """Retract one exact approved synthesis version; nothing observed is rewritten."""
        from .runtime.synthesis import retract_reviewed_synthesis
        from .storage.mappings.ontology import GraphOntologyContextProvider
        from .storage.mappings.synthesis import SynthesisMapper

        reader = self._review_reader(session)
        ontology = GraphOntologyContextProvider(
            expected_release=session._ontology.release
        ).select_pinned(reader=reader)
        mapper = SynthesisMapper(source_instance=source_instance)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        return retract_reviewed_synthesis(
            retraction,
            reader=reader,
            ontology=ontology,
            mapper=mapper,
            writer=writer,
            run_id=self._run_id,
        )

    def _review_reader(self, session: Session):
        reader = session.reader
        belongs_to = getattr(reader, "belongs_to", None)
        if not callable(belongs_to) or not belongs_to(self._store):
            raise ValueError("review session belongs to a different knowledge store")
        return reader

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
        timing: RevisionTiming,
        approval: ApprovalStatus = ApprovalStatus.PROPOSED,
        media_type: str = "text/markdown",
    ) -> str:
        """Capture, parse, chunk and publish one text document with evidence.

        Ingested content defaults to PROPOSED: the host opts into APPROVED
        explicitly. Returns the logical document ID. Replay with the same
        timing and inputs. A storage error may leave a committed prefix;
        repeat the exact ingest to complete it.
        """

        mapper = DocumentMapper(source_instance, approval=approval)
        visibility = Visibility(
            source_instance=source_instance,
            collection_ids=(mapper.collection_id,),
            approval=approval,
            timing=timing,
        )
        policy.check(visibility)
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
        evidence_mapper = EvidenceMapper()
        evidence_ids: dict[str, tuple[str, ...]] = {}
        evidence_writes = []
        for chunk in chunks:
            record = EvidenceRecord(
                evidence_id=contract_id("evidence", chunk.occurrence_id),
                version_id=contract_id("capture", chunk.occurrence_id, approval.value),
                visibility=visibility,
                span=chunk.span,
                properties=Properties({"quote": chunk.span.extract(captured.data).decode()}),
            )
            evidence_writes.append(evidence_mapper.project(record))
            evidence_ids[chunk.occurrence_id] = (record.evidence_id,)
        revision_id = captured.revision.revision_id
        run_id = run_id or self._run_id
        document_writes = mapper.project(
            captured.revision, parsed, chunks, captured.data, chunk_evidence_ids=evidence_ids
        )
        plans = []
        for profile, context, items in (
            (
                evidence_mapper.profile,
                evidence_mapper.context(run_id=run_id, operation_id=revision_id),
                evidence_writes,
            ),
            (
                mapper.profile,
                mapper.context(run_id=run_id, capture_id=revision_id),
                document_writes,
            ),
        ):
            writer = self._store.writer(profile=profile, policy=policy)
            # Admit both bounded projections before the first native write.
            batches = tuple(
                iter_write_batches(
                    items, context=context, payload_size=writer.encoded_payload_bytes
                )
            )
            plans.append((writer, batches))
        for writer, batches in plans:
            for batch in batches:
                writer.write(batch)
        self._store.prepare_reads()
        return captured.revision.document.document_id

    @contextmanager
    def session(
        self,
        *,
        ontology: PublishedRelease,
        access: TrustedAccess,
        known_at: ReadPoint,
        ontology_profile=None,
        rule_pack_id: str | None = None,
        event_end: datetime | None = None,
    ) -> Iterator[Session]:
        """Capture the current native pin; retrieval verifies the full release there."""

        with self._scoped_read(
            activation_id=ontology.activation_id,
            access=access,
            known_at=known_at,
            ontology_profile=ontology_profile,
            rule_pack_id=rule_pack_id,
            event_end=event_end,
        ) as inner:
            yield Session(inner, ontology=ontology)

    def select_release(
        self,
        *,
        access: TrustedAccess,
        known_at: ReadPoint,
        activation_id: str | None = None,
        ontology_profile=None,
    ) -> PublishedRelease:
        """Resolve an approved release from an existing store under a fresh pin."""

        from .storage.mappings.ontology import GraphOntologyContextProvider

        with self._scoped_read(
            activation_id=activation_id,
            access=access,
            known_at=known_at,
            ontology_profile=ontology_profile,
        ) as inner:
            provider = GraphOntologyContextProvider()
            select = provider.select if activation_id is None else provider.select_pinned
            selected = select(reader=inner.reader)
            return PublishedRelease(release=selected.release, activation_id=selected.activation_id)

    @contextmanager
    def _scoped_read(
        self,
        *,
        activation_id,
        access,
        known_at,
        ontology_profile,
        rule_pack_id=None,
        event_end=None,
    ):
        from .storage.mappings.ontology_bundle import OntologyBundleMapper
        from .storage.readers import GestaltReadSessionFactory

        profile = ontology_profile or OntologyBundleMapper().profile
        factory = GestaltReadSessionFactory(self._store)
        pin = factory.pin(
            point=known_at,
            graph_profile_fingerprint=profile.fingerprint,
            ontology_release=activation_id,
            rule_pack_id=rule_pack_id,
            event_end=event_end,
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
            yield inner

    def publish_rule_pack(
        self, pack: RulePack, *, policy: WritePolicy, source_instance: str = "reasoning:rule-packs"
    ) -> str:
        """Explicit trusted publication of an immutable, approved rule artifact."""
        from .core.graph import GraphWriteBatch
        from .storage.mappings.rule_pack import RulePackMapper

        mapper = RulePackMapper(source_instance=source_instance)
        record = mapper.project(pack)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        writer.write(
            GraphWriteBatch(
                context=mapper.context(run_id=self._run_id, record_id=record.entity_id),
                entities=(record,),
            )
        )
        return record.entity_id

    def publish_world_accessibility(
        self,
        link: WorldAccessibility,
        *,
        timing: RevisionTiming,
        policy: WritePolicy,
        source_instance: str = "reasoning:world-access",
    ) -> str:
        """Explicitly approve an accessibility link; holder fields never create one."""
        from .core.graph import GraphWriteBatch
        from .storage.mappings.accessibility import WorldAccessMapper

        mapper = WorldAccessMapper(source_instance)
        record = mapper.project(link, timing)
        writer = self._store.writer(profile=mapper.profile, policy=policy)
        writer.write(
            GraphWriteBatch(
                context=mapper.context(run_id=self._run_id, record_id=record.entity_id),
                entities=(record,),
            )
        )
        return record.entity_id


class Synirmos:
    """One obvious entry point for opening a Synirmos knowledge store."""

    @classmethod
    @contextmanager
    def open(cls, path: str | Path, *, run_id: str = "synirmos") -> Iterator[KnowledgeStore]:
        """Open (creating if needed) a knowledge store with profile indexes."""

        from .storage.ontology import ontology_bundle_profile

        with open_graph_store(
            path, profile=ontology_bundle_profile(), run_id=run_id, reopen=True
        ) as store:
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
            published = kg.ontologies.publish(document, at=moment, policy=policy, run_id="demo")
            kg.ingest_text(
                "guide",
                "Guide",
                "Ada holds the artifact.",
                source_instance="documents:demo",
                policy=policy,
                run_id="demo",
                timing=RevisionTiming(
                    valid=ValidInterval(start=moment), observed_at=moment, info_horizon=moment
                ),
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
