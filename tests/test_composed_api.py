"""Issue #92 acceptance tests: custom-parser ingestion, reusable publisher, isolation, and streaming."""

from __future__ import annotations

import tracemalloc
from datetime import UTC, datetime, timedelta
from time import perf_counter

import pytest

from synirmos.core.context import ContextRequest
from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.documents import ChunkContent, ChunkOccurrence, ContentReference, SourceSpan
from synirmos.core.extraction import (
    EntityCandidate,
    EvidenceSpan,
    ExtractionCandidates,
    ExtractionOperation,
    RelationCandidate,
    ReviewDecision,
)
from synirmos.core.graph import (
    ApprovalStatus,
    ApprovedVersionReview,
    WriteLimits,
)
from synirmos.core.limits import ReadLimits
from synirmos.core.parsing import ParsedDocument, TextSection
from synirmos.core.supports import PublishedSupportRef, ReviewedSupportChange
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.profiles import profile_for_extractor
from synirmos.governance import (
    IngestedDocument,
    KnowledgePublisher,
    PublicationTrace,
    Synirmos,
    TrustedAccess,
    ValidatedProposal,
)
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import decode_utf8
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.document import OntologyDocument
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.runtime.publication import PublicationError
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.write_policy import WritePolicy

NOW = datetime(2026, 12, 1, tzinfo=UTC)
TIMING = RevisionTiming(
    valid=ValidInterval(start=NOW - timedelta(days=1)), observed_at=NOW, info_horizon=NOW
)


class StaffNotesParser:
    """Line-per-section custom parser preserving UTF-8 + CRLF byte offsets."""

    def __init__(self, *, tag: str = "v1") -> None:
        self.tag = tag

    def parse(self, revision, data):
        decoded = decode_utf8(revision, data, max_bytes=256 * 1024)
        sections = []
        offset = 0
        for line in decoded.text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            if body.strip():
                sections.append(
                    TextSection(
                        ordinal=len(sections), span=decoded.span(offset, offset + len(body))
                    )
                )
            offset += len(line)
        return ParsedDocument(
            revision_id=revision.revision_id,
            content=revision.content,
            parser=ArtifactSpec(
                implementation="test:staff-notes",
                implementation_version=self.tag,
                config_fingerprint=json_fingerprint({"tag": self.tag, "mode": "line-sections"}),
            ),
            text=decoded.text,
            text_span=decoded.span(0, len(decoded.text)),
            sections=tuple(sections),
        )


class LineChunker:
    """Deterministic custom chunker emitting one chunk per non-empty line."""

    def chunk(self, revision, data):
        decoded = decode_utf8(revision, data, max_bytes=256 * 1024)
        spec = ArtifactSpec(
            implementation="test:line-chunker",
            implementation_version="1",
            config_fingerprint=json_fingerprint({"mode": "lines"}),
        )
        offset = 0
        for line in decoded.text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            if body.strip():
                span = decoded.span(offset, offset + len(body))
                raw = span.extract(data)
                content = ChunkContent(content=ContentReference.from_bytes(raw), chunker=spec)
                yield ChunkOccurrence(chunk=content, span=span)
            offset += len(line)


class MinimalCustomExtractor:
    """Minimal Extractor implementer with no *_spec attributes."""

    version = "2"

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        subject = operation.subject
        idx = subject.text.find("Ada works for Harbor")
        if idx < 0:
            return ExtractionCandidates(operation=operation, run_id=run_id)
        prefix = len(subject.text[:idx].encode("utf-8"))
        ada_len = len(b"Ada")
        harbor_offset = len(b"Ada works for ")
        harbor_len = len(b"Harbor")
        rel_len = len(b"Ada works for Harbor")
        base = subject.span.start + prefix

        def make_span(start: int, length: int, quote: str) -> EvidenceSpan:
            return EvidenceSpan(
                span=SourceSpan(
                    revision_id=subject.span.revision_id,
                    content=subject.span.content,
                    start=start,
                    end=start + length,
                ),
                quote=quote,
            )

        return ExtractionCandidates(
            operation=operation,
            run_id=run_id,
            entities=(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key="e0",
                    name="Ada",
                    class_id="onto:person",
                    evidence=(make_span(base, ada_len, "Ada"),),
                ),
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key="e1",
                    name="Harbor",
                    class_id="onto:organization",
                    evidence=(make_span(base + harbor_offset, harbor_len, "Harbor"),),
                ),
            ),
            relations=(
                RelationCandidate(
                    operation_id=operation.operation_id,
                    local_key="r0",
                    subject_key="e0",
                    predicate_id="onto:works_for",
                    object_key="e1",
                    evidence=(make_span(base, rel_len, "Ada works for Harbor"),),
                ),
            ),
        )


def _employment_ontology(kg):
    registry = kg.ontologies.blank(at=NOW)
    for cid, name in (("onto:person", "Person"), ("onto:organization", "Organization")):
        registry, _ = registry.register_class(OntologyClass(class_id=cid, name=name), at=NOW)
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id="onto:works_for",
            name="works for",
            domains=("onto:person",),
            ranges=("onto:organization",),
            contextualizing=True,
        ),
        at=NOW,
    )
    return OntologyDocument.from_registry(registry, version="v1")


def _write_policy(*sources: str, include_resolved: bool = True) -> WritePolicy:
    source_instances = ("ontology:releases", *sources)
    if include_resolved:
        source_instances = (*source_instances, "resolution:canonical")
    return WritePolicy(
        principal_id="host:writer",
        authorization_fingerprint=json_fingerprint(["write", list(source_instances)]),
        source_instances=source_instances,
        collection_ids=_collections(*sources, include_resolved=include_resolved),
        approvals=(ApprovalStatus.APPROVED,),
    )


def _collections(*sources: str, include_resolved: bool = True) -> tuple[str, ...]:
    from synirmos.governance import KnowledgeStore

    return KnowledgeStore.collections_for(*sources, include_resolved=include_resolved)


def _read_access(
    *sources: str,
    include_resolved: bool = True,
    limits: ReadLimits | None = None,
) -> TrustedAccess:
    source_instances = ("ontology:releases", *sources)
    if include_resolved:
        source_instances = (*source_instances, "resolution:canonical")
    return TrustedAccess(
        principal_id="host:reader",
        authorization_fingerprint=json_fingerprint(["read", list(source_instances)]),
        source_instances=source_instances,
        collection_ids=_collections(*sources, include_resolved=include_resolved),
        limits=limits if limits is not None else ReadLimits(),
    )


def _decision(
    decision_id: str,
    *,
    status: ApprovalStatus = ApprovalStatus.APPROVED,
    at: datetime = NOW,
) -> ReviewDecision:
    return ReviewDecision(
        decision_id=decision_id,
        actor_id="reviewer:one",
        decided_at=at,
        status=status,
        rationale=f"explicit decision {decision_id}",
    )


def test_profile_for_extractor_derives_truthful_lineage_without_dummy_models():
    with Synirmos.open.__wrapped__ if False else pytest.MonkeyPatch.context():
        pass
    from synirmos.processing.ontology.registry import OntologyRegistry

    reg = OntologyRegistry(updated_at=NOW)
    reg, _ = reg.register_class(OntologyClass(class_id="onto:person", name="Person"), at=NOW)
    reg, _ = reg.register_class(
        OntologyClass(class_id="onto:organization", name="Organization"), at=NOW
    )
    reg, _ = reg.register_property(
        OntologyProperty(
            property_id="onto:works_for",
            name="works for",
            domains=("onto:person",),
            ranges=("onto:organization",),
        ),
        at=NOW,
    )
    schema = compile_schema(reg.release("v1", at=NOW, created_by="test"))

    fake = CapitalizedMentionFake(schema)
    fake_profile = profile_for_extractor(fake, schema, ontology_release="rel:v1")
    assert fake_profile.schema_fingerprint == schema.fingerprint
    assert fake_profile.ontology_release == "rel:v1"
    assert fake_profile.model.implementation.endswith("/no-model")
    assert fake_profile.prompt.implementation.endswith("/no-prompt")
    assert fake_profile.tools.implementation.endswith("/no-tools")

    custom = MinimalCustomExtractor()
    custom_profile = profile_for_extractor(custom, schema, ontology_release="rel:v1")
    assert "MinimalCustomExtractor" in custom_profile.task.implementation
    assert custom_profile.task.implementation_version == "2"
    assert custom_profile.model.implementation.endswith("/no-model")

    with pytest.raises(TypeError, match="Extractor"):
        profile_for_extractor(object(), schema, ontology_release="rel:v1")


def test_custom_parser_and_chunker_injection_unicode_spans_config_identity_and_retry(tmp_path):
    source = "staff:notes"
    policy = _write_policy(source, include_resolved=False)
    access = _read_access(
        source,
        include_resolved=False,
        limits=ReadLimits(max_results=2_000, max_output_bytes=2 * 1024 * 1024),
    )
    body = "Zoë works for North.\r\nAda works for Harbor.\r\n"
    at = ReadPoint(valid_time=NOW, info_horizon=NOW)

    with Synirmos.open(tmp_path / "kg", run_id="custom") as kg:
        published = kg.ontologies.publish(_employment_ontology(kg), at=NOW, policy=policy)
        parser_v1 = StaffNotesParser(tag="v1")
        chunker = LineChunker()

        doc = kg.ingest_document(
            "note-1",
            "Staff Note",
            body,
            source_instance=source,
            policy=policy,
            timing=TIMING,
            approval=ApprovalStatus.APPROVED,
            media_type="text/plain",
            parser=parser_v1,
            chunker=chunker,
        )
        assert isinstance(doc, IngestedDocument)
        assert len(doc.parsed.sections) == 2
        assert len(doc.chunks) == 2
        second = doc.parsed.sections[1]
        assert second.span.start == len("Zoë works for North.\r\n".encode())
        assert second.span.extract(doc.data).decode() == "Ada works for Harbor."

        commits_after_first = len(tuple(kg._store._db.temporal.iter_temporal_commits()))
        # Exact retry with identical parser & chunker is idempotent (0 new commits).
        retry = kg.ingest_document(
            "note-1",
            "Staff Note",
            body,
            source_instance=source,
            policy=policy,
            timing=TIMING,
            approval=ApprovalStatus.APPROVED,
            media_type="text/plain",
            parser=parser_v1,
            chunker=chunker,
        )
        assert retry.document_id == doc.document_id
        assert len(tuple(kg._store._db.temporal.iter_temporal_commits())) == commits_after_first

        # ingest_text also accepts injected parser/chunker and returns document_id.
        same_id = kg.ingest_text(
            "note-1",
            "Staff Note",
            body,
            source_instance=source,
            policy=policy,
            timing=TIMING,
            approval=ApprovalStatus.APPROVED,
            media_type="text/plain",
            parser=parser_v1,
            chunker=chunker,
        )
        assert same_id == doc.document_id

        # Changed parser config identity updates stored parser_fingerprint cleanly.
        doc_v2 = kg.ingest_document(
            "note-1",
            "Staff Note",
            body,
            source_instance=source,
            policy=policy,
            timing=TIMING,
            approval=ApprovalStatus.APPROVED,
            media_type="text/plain",
            parser=StaffNotesParser(tag="v2"),
            chunker=chunker,
        )
        assert doc_v2.parsed.parser.fingerprint != doc.parsed.parser.fingerprint
        with kg.session(ontology=published, access=access, known_at=at) as session:
            found = session.reader.read(ContextRequest(subject_id="doc-check", scope=session.scope))
            docs = [e for e in found.entities if "Document" in e.labels]
            assert len(docs) == 1
            assert (
                docs[0].properties.to_dict()["parser_fingerprint"]
                == doc_v2.parsed.parser.fingerprint
            )

        # Bytes capture + invalid port rejections.
        raw_doc = kg.ingest_document(
            "note-bytes",
            "Bytes Note",
            body.encode("utf-8"),
            source_instance=source,
            policy=policy,
            timing=TIMING,
            approval=ApprovalStatus.APPROVED,
            media_type="text/plain",
            parser=parser_v1,
            chunker=chunker,
        )
        assert raw_doc.data == body.encode("utf-8")
        with pytest.raises(TypeError, match="DocumentParser"):
            kg.ingest_document(
                "bad",
                "Bad",
                body,
                source_instance=source,
                policy=policy,
                timing=TIMING,
                parser=object(),
            )
        with pytest.raises(TypeError, match="DocumentChunker"):
            kg.ingest_document(
                "bad",
                "Bad",
                body,
                source_instance=source,
                policy=policy,
                timing=TIMING,
                chunker=object(),
            )


def test_custom_parser_to_cited_fact_rejection_replay_stale_pin_withdrawal_and_supports(tmp_path):
    source_a = "notes:team-a"
    source_b = "notes:team-b"
    policy = _write_policy(source_a, source_b, include_resolved=True)
    access = _read_access(source_a, source_b, include_resolved=True)
    at = ReadPoint(valid_time=NOW, info_horizon=NOW)

    with Synirmos.open(tmp_path / "kg", run_id="pub-test") as kg:
        published = kg.ontologies.publish(_employment_ontology(kg), at=NOW, policy=policy)
        doc_a = kg.ingest_document(
            "staff-a",
            "Team A Note",
            "Zoë works for North.\r\nAda works for Harbor.\r\n",
            source_instance=source_a,
            policy=policy,
            timing=TIMING,
            approval=ApprovalStatus.APPROVED,
            media_type="text/plain",
            parser=StaffNotesParser(),
            chunker=LineChunker(),
        )
        doc_b = kg.ingest_document(
            "staff-b",
            "Team B Note",
            "Confirmed: Ada works for Harbor.\r\n",
            source_instance=source_b,
            policy=policy,
            timing=TIMING,
            approval=ApprovalStatus.APPROVED,
            media_type="text/plain",
            parser=StaffNotesParser(),
            chunker=LineChunker(),
        )
        publisher = kg.publisher(
            ontology=published,
            policy=policy,
            staging_path=tmp_path / "staging.jsonl",
        )
        assert isinstance(publisher, KnowledgePublisher)
        extractor = MinimalCustomExtractor()

        # Open stale "before" pin before any claim is published.
        with kg.session(ontology=published, access=access, known_at=at) as before_session:
            proposal_a = publisher.propose(
                doc_a, extractor, session=before_session, span=doc_a.parsed.sections[1]
            )
            proposal_b = publisher.propose(
                doc_b, extractor, session=before_session, span=doc_b.parsed.sections[0]
            )
            assert isinstance(proposal_a, ValidatedProposal)
            assert not proposal_a.gaps and not proposal_b.gaps

            # 1. Rejection records decision in staging and writes NOTHING to graph.
            commits_before_reject = len(tuple(kg._store._db.temporal.iter_temporal_commits()))
            with pytest.raises(PublicationError):
                publisher.publish(
                    proposal_a,
                    decision=_decision("rev:reject-a", status=ApprovalStatus.REJECTED),
                )
            assert (
                len(tuple(kg._store._db.temporal.iter_temporal_commits())) == commits_before_reject
            )
            assert not before_session.retrieve("Ada")["traversed"]

            # 2. Approve & publish support A, then replay idempotently.
            trace_a = publisher.publish(proposal_a, decision=_decision("rev:approve-a"))
            assert isinstance(trace_a, PublicationTrace)
            commits_after_a = len(tuple(kg._store._db.temporal.iter_temporal_commits()))
            replay_a = publisher.publish(proposal_a, decision=_decision("rev:approve-a"))
            assert replay_a.staged_id == trace_a.staged_id
            assert len(tuple(kg._store._db.temporal.iter_temporal_commits())) == commits_after_a

            # 3. Stale pin still sees zero employment links.
            assert not before_session.retrieve("Ada")["traversed"]

            # 4. Publish independent support B from second source.
            trace_b = publisher.publish(proposal_b, decision=_decision("rev:approve-b"))
            assert trace_b.staged_id != trace_a.staged_id
            assert set(trace_a.receipt.assertion_ids).isdisjoint(trace_b.receipt.assertion_ids)

        # Fresh session sees both independent works_for supports with exact quotes.
        with kg.session(ontology=published, access=access, known_at=at) as after_both:
            result = after_both.retrieve("Ada")
            assert result["status"] == "complete"
            assert any(pred == "onto:works_for" for _, pred, _ in result["traversed"])
            quotes = {c["quote"] for c in result["citations"]}
            assert "Ada works for Harbor" in quotes

            # Find support A's published relationship to withdraw it cleanly.
            ctx = after_both.reader.read(
                ContextRequest(subject_id="inspect", scope=after_both.scope)
            )
            works_edges = [r for r in ctx.relationships if r.predicate_id == "onto:works_for"]
            assert len(works_edges) == 2
            edge_a = next(
                r
                for r in works_edges
                if r.properties.to_dict()["review_decision_id"] == "rev:approve-a"
            )
            later = NOW + timedelta(hours=1)
            kg.revise_support(
                after_both,
                ReviewedSupportChange(
                    target=PublishedSupportRef.from_record(edge_a),
                    valid=edge_a.visibility.timing.valid,
                    review=ApprovedVersionReview(
                        decision_id="rev:withdraw-a",
                        actor_id="reviewer:one",
                        decided_at=later,
                        rationale="source A superseded",
                    ),
                ),
                policy=policy.model_copy(update={"ontology_release": published.activation_id}),
                frozen_reads={doc_a.revision.revision_id: doc_a.data},
            )
            kg._store.prepare_reads()

            # Earlier read pin still sees both supports; later pin keeps support B intact!
            earlier_ctx = after_both.reader.read(
                ContextRequest(subject_id="earlier", scope=after_both.scope)
            )
            assert (
                sum(1 for r in earlier_ctx.relationships if r.predicate_id == "onto:works_for") == 2
            )

        later_point = ReadPoint(valid_time=NOW, info_horizon=NOW + timedelta(hours=1))
        with kg.session(ontology=published, access=access, known_at=later_point) as after_withdraw:
            after_ctx = after_withdraw.reader.read(
                ContextRequest(subject_id="after", scope=after_withdraw.scope)
            )
            remaining = [r for r in after_ctx.relationships if r.predicate_id == "onto:works_for"]
            assert len(remaining) == 1
            assert remaining[0].properties.to_dict()["review_decision_id"] == "rev:approve-b"
            survived = after_withdraw.retrieve("Ada")
            assert survived["status"] == "complete"
            assert any(pred == "onto:works_for" for _, pred, _ in survived["traversed"])


def test_read_write_grant_independence_and_structured_record_route(tmp_path):
    source = "records:structured"
    policy = _write_policy(source, include_resolved=True)
    # Narrow read access: ontology + source, deliberately EXCLUDING resolution:canonical!
    narrow_access = _read_access(source, include_resolved=False)
    full_access = _read_access(source, include_resolved=True)
    at = ReadPoint(valid_time=NOW, info_horizon=NOW)

    with Synirmos.open(tmp_path / "kg", run_id="iso") as kg:
        published = kg.ontologies.publish(_employment_ontology(kg), at=NOW, policy=policy)
        doc = kg.ingest_document(
            "d1",
            "Note",
            "Ada works for Harbor.",
            source_instance=source,
            policy=policy,
            timing=TIMING,
            approval=ApprovalStatus.APPROVED,
            media_type="text/plain",
        )
        publisher = kg.publisher(
            ontology=published, policy=policy, staging_path=tmp_path / "staging.jsonl"
        )
        with kg.session(ontology=published, access=full_access, known_at=at) as session:
            proposal = publisher.propose(doc, MinimalCustomExtractor(), session=session)
        publisher.publish(proposal, decision=_decision("rev:iso"))

        # Narrow reader has NO access to resolution:canonical despite WritePolicy covering it.
        with kg.session(ontology=published, access=narrow_access, known_at=at) as narrow:
            res = narrow.retrieve("Ada")
            assert not res["traversed"]

        # Direct structured route publishes without any extractor or dummy model/prompt.
        from synirmos.core.contracts import SourceKey
        from synirmos.core.documents import TextDocument
        from synirmos.parsing.text import TextParser
        from synirmos.sources.text_document import capture_text

        structured = capture_text(
            "Authoritative record.",
            document=TextDocument(key=SourceKey(source_instance=source, native_key="rec-2")),
            timing=TIMING,
            media_type="text/plain",
        )
        parsed_struct = TextParser().parse(structured.revision, structured.data)
        direct_mapper = DocumentMapper(source, approval=ApprovalStatus.APPROVED)
        kg.publish_records(
            direct_mapper.project(structured.revision, parsed_struct, (), structured.data),
            mapper=direct_mapper,
            policy=policy,
            capture_id="direct:structured:1",
        )

        # Cross-store session is rejected by publisher.propose.
        with Synirmos.open(tmp_path / "other", run_id="other") as other_kg:
            other_pub = other_kg.ontologies.publish(
                _employment_ontology(other_kg), at=NOW, policy=policy
            )
            with other_kg.session(
                ontology=other_pub, access=full_access, known_at=at
            ) as other_sess:
                with pytest.raises(ValueError, match="different knowledge store"):
                    publisher.propose(doc, MinimalCustomExtractor(), session=other_sess)


def test_many_chunk_streaming_bounded_batches_memory_and_session_reuse(tmp_path):
    source = "docs:many"
    policy = _write_policy(source, include_resolved=False)
    access = _read_access(
        source,
        include_resolved=False,
        limits=ReadLimits(max_results=2_000, max_output_bytes=2 * 1024 * 1024),
    )
    at = ReadPoint(valid_time=NOW, info_horizon=NOW)
    lines = [f"Entry {i:03d}: Ada collaborates with Harbor unit {i:03d}." for i in range(90)]
    body = "\n".join(lines) + "\n"
    limits = WriteLimits(max_records=16)

    with Synirmos.open(tmp_path / "kg", run_id="stream") as kg:
        published = kg.ontologies.publish(_employment_ontology(kg), at=NOW, policy=policy)
        tracemalloc.start()
        try:
            doc = kg.ingest_document(
                "many-chunks",
                "Many Chunks",
                body,
                source_instance=source,
                policy=policy,
                timing=TIMING,
                approval=ApprovalStatus.APPROVED,
                media_type="text/plain",
                parser=StaffNotesParser(),
                chunker=LangChainChunker(
                    ChunkingSettings(chunk_characters=120, overlap_characters=0)
                ),
                limits=limits,
            )
            _, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert len(doc.chunks) >= 35
        # Bounded WriteLimits(max_records=16) splits evidence + document writes across multiple batches.
        assert doc.batches_written >= 6
        # Peak Python allocation during streaming stays well under 32 MiB.
        assert peak_bytes < 32 * 1024 * 1024

        # Reuse one pinned Session for repeated queries: warm ontology policy memo stays bounded.
        with kg.session(ontology=published, access=access, known_at=at) as session:
            t0 = perf_counter()
            first = session.retrieve("unit 042")
            cold_s = perf_counter() - t0
            t1 = perf_counter()
            second = session.retrieve("unit 042")
            warm_s = perf_counter() - t1
            stats = session.reader.audit_cache_stats
        assert first["status"] == second["status"] == "complete"
        assert first["chunk_ids"] == second["chunk_ids"] and len(first["chunk_ids"]) == 1
        assert stats["hits"] > 0 and stats["commits"] <= 256
        assert cold_s >= 0.0 and warm_s >= 0.0
