"""Ingest a Wikipedia excerpt, publish reviewed extraction, and search offline."""

import re
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from sklearn.feature_extraction.text import HashingVectorizer

from synirmos.core.budgets import BudgetLedger
from synirmos.core.context import ExposureSet
from synirmos.core.contracts import ArtifactSpec, SourceKey, json_fingerprint
from synirmos.core.documents import SourceSpan, TextDocument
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
    GraphWriteBatch,
    ScopeGrant,
    ScopeRequest,
    Visibility,
)
from synirmos.core.models import Budgets, GraphSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.embeddings.hybrid import IndexerConfig
from synirmos.extraction.profiles import profile_for_schema, propose_and_validate
from synirmos.extraction.schema import ExtractionSchema
from synirmos.extraction.subjects import subject_for_span
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import TextParser
from synirmos.resolution import ResolutionMap
from synirmos.retrieval.graph_hybrid import DEFAULT_PROJECTION, GraphHybridIndexer
from synirmos.runtime.publication import publish_approved
from synirmos.sources.text_document import capture_text
from synirmos.staging.store import StagingStore
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.hybrid import HybridVectorGraphStore
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.mappings.evidence import EvidenceMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy

ASSET = Path(__file__).with_name("assets") / "retrieval_augmented_generation.txt"
REVISION = "1388271822"
ASSET_SHA256 = "c90b38b15a39e2db97fb3799da2990651cf7f8d1513759e2614c6830b2ba70ff"
SOURCE = "wikipedia:en"
RUN = "wiki-rag-demo"
PREDICATE = "demo:enables"
SCHEMA_RELEASE = "demo:lead-schema-v1"
RULE = re.compile(
    r"(?P<technique>retrieval-augmented generation) \(RAG\) is a technique that enables "
    r"(?P<model>large language models)",
    re.IGNORECASE,
)
SCHEMA = ExtractionSchema(
    allowed_classes=("demo:Technique", "demo:ModelFamily"),
    allowed_predicates=(PREDICATE,),
    domains={PREDICATE: ("demo:Technique",)},
    ranges={PREDICATE: ("demo:ModelFamily",)},
)
RULE_SPEC = ArtifactSpec(
    implementation="demo:wikipedia-lead-rule",
    implementation_version="1",
    config_fingerprint=json_fingerprint(RULE.pattern),
)


class LeadExtractor:
    """Recognize two terms and their relation in the lead pattern, not general NER."""

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        subject = operation.subject
        match = RULE.search(subject.text)
        if match is None:
            return ExtractionCandidates(operation=operation, run_id=run_id)

        def evidence(group: str | int) -> EvidenceSpan:
            start, end = match.span(group)
            offset = subject.span.start + len(subject.text[:start].encode("utf-8"))
            return EvidenceSpan(
                span=SourceSpan(
                    revision_id=subject.span.revision_id,
                    content=subject.span.content,
                    start=offset,
                    end=offset + len(subject.text[start:end].encode("utf-8")),
                ),
                quote=match[group],
            )

        return ExtractionCandidates(
            operation=operation,
            run_id=run_id,
            entities=tuple(
                EntityCandidate(
                    operation_id=operation.operation_id,
                    local_key=key,
                    name=match[key],
                    class_id=class_id,
                    evidence=(evidence(key),),
                )
                for key, class_id in (
                    ("technique", "demo:Technique"),
                    ("model", "demo:ModelFamily"),
                )
            ),
            relations=(
                RelationCandidate(
                    operation_id=operation.operation_id,
                    local_key="enables",
                    subject_key="technique",
                    object_key="model",
                    predicate_id=PREDICATE,
                    evidence=(evidence(0),),
                ),
            ),
        )


class LocalEmbeddings:
    """Hashed bag-of-words baseline: no model server or semantic quality claim."""

    dimension = 128

    def __init__(self) -> None:
        self.vectorizer = HashingVectorizer(n_features=self.dimension, alternate_sign=False)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.vectorizer.transform(texts).toarray().tolist()

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


def ingest(graph, root, captured, now):
    """Write lexical nodes, recognize mentions in chunks, then review and publish."""
    parsed = TextParser().parse(captured.revision, captured.data)
    chunks = tuple(
        LangChainChunker(ChunkingSettings(chunk_characters=500, overlap_characters=0)).chunk(
            captured.revision, captured.data
        )
    )
    lexical = DocumentMapper(SOURCE, approval=ApprovalStatus.APPROVED)
    resolved = ResolvedMapper(domain_predicates=(PREDICATE,))
    evidence = EvidenceMapper()
    authority = dict(
        principal_id="demo:host",
        authorization_fingerprint=json_fingerprint(RUN),
        collection_ids=(lexical.collection_id, resolved.collection_id),
        source_instances=(SOURCE, resolved.source_instance),
        approvals=(ApprovalStatus.APPROVED,),
    )
    policy = WritePolicy(**authority)
    writer = graph.writer(profile=lexical.profile, policy=policy)
    for batch in iter_write_batches(
        lexical.project(captured.revision, parsed, chunks, captured.data),
        context=lexical.context(run_id=RUN, capture_id=REVISION),
        payload_size=writer.encoded_payload_bytes,
    ):
        assert isinstance(batch, GraphWriteBatch), batch
        writer.write(batch)

    point = ReadPoint(valid_time=now, info_horizon=now)
    factory = GestaltReadSessionFactory(graph)

    def scoped_view():
        pin = factory.pin(
            point=point,
            graph_profile_fingerprint=resolved.profile.fingerprint,
            ontology_release=SCHEMA_RELEASE,
        )
        return ScopeGrant(snapshot=pin, **authority).restrict(ScopeRequest(point=point))

    graph.prepare_reads()
    exposure = ExposureSet(scope=scoped_view())
    profile = profile_for_schema(
        SCHEMA,
        ontology_release=SCHEMA_RELEASE,
        task=RULE_SPEC,
        model=RULE_SPEC,
        prompt=RULE_SPEC,
        tools=RULE_SPEC,
    )
    visibility = Visibility(
        source_instance=SOURCE,
        collection_ids=(lexical.collection_id,),
        approval=ApprovalStatus.APPROVED,
        timing=captured.revision.timing,
    )
    staging = StagingStore(root / "staging.jsonl")
    resolution = ResolutionMap()
    for chunk in chunks:
        subject = subject_for_span(
            captured.revision,
            chunk.span,
            chunk.span.extract(captured.data).decode(),
            # Use the same source/collection visibility as the written chunk.
            visibility,
            chunk_occurrence_id=chunk.occurrence_id,
        )
        operation = ExtractionOperation(subject=subject, profile=profile, exposure=exposure)
        candidates, gaps = propose_and_validate(
            operation, LeadExtractor(), SCHEMA, captured.data, run_id=RUN
        )
        assert not gaps, gaps
        if not candidates.relations:
            continue
        staged_id = staging.stage(candidates, gaps)
        # Example of an explicit review decision for this verified fixture only.
        assert len(candidates.entities) == 2 and len(candidates.relations) == 1
        assert candidates.relations[0].evidence[0].quote == (
            "Retrieval-augmented generation (RAG) is a technique that enables large language models"
        )
        staging.review(
            staged_id,
            ReviewDecision(
                decision_id="demo:review-lead",
                actor_id="demo:reviewer",
                decided_at=now,
                status=ApprovalStatus.APPROVED,
                rationale="The pinned lead explicitly states this relation.",
            ),
        )
        publish_approved(
            staging=staging,
            staged_id=staged_id,
            resolution=resolution,
            mapper=resolved,
            evidence_mapper=evidence,
            resolved_writer=graph.writer(profile=resolved.profile, policy=policy),
            evidence_writer=graph.writer(profile=evidence.profile, policy=policy),
            schema=SCHEMA,
            reads={captured.revision.revision_id: captured.data},
            run_id=RUN,
        )
    graph.prepare_reads()
    print(f"Ingested Wikipedia revision {REVISION}: {len(chunks)} chunks")
    return scoped_view()


def main() -> None:
    asset = ASSET.read_bytes()
    assert sha256(asset).hexdigest() == ASSET_SHA256
    now = datetime.now(UTC)
    captured = capture_text(
        asset.decode(),
        document=TextDocument(
            key=SourceKey(source_instance=SOURCE, native_key=REVISION),
            title="Retrieval-augmented generation",
        ),
        timing=RevisionTiming(valid=ValidInterval(start=now), observed_at=now, info_horizon=now),
        media_type="text/plain",
    )
    with TemporaryDirectory(prefix="synirmos-wikipedia-") as directory:
        root = Path(directory)
        with GestaltGraphStore.create(
            GraphSettings(path=str(root / "graph")), run_id=RUN, node_indexes=("prov_run_id",)
        ) as graph:
            scope = ingest(graph, root, captured, now)
            embedder = LocalEmbeddings()
            config = IndexerConfig(
                provider="scikit-learn",
                model="HashingVectorizer",
                model_revision=version("scikit-learn"),
                model_options_fingerprint=json_fingerprint({"alternate_sign": False}),
                dimension=embedder.dimension,
                projection=DEFAULT_PROJECTION,
            )
            store = HybridVectorGraphStore(
                graph, root / "vectors", GraphHybridIndexer(config, LanceDBHybridIndex, embedder)
            )
            ledger = BudgetLedger(Budgets())
            generation = store.build(scope, ledger)
            matches = store.search(
                scope,
                generation.generation_id,
                "retrieval augmented generation",
                kind="chunk",
                top_k=2,
                ledger=ledger,
            )
            assert matches and matches[0].lexical_rank and matches[0].vector_rank
            print("Chunk hit:", matches[0].record.properties.to_dict()["text"].strip()[:120])
            (claim,) = store.search(
                scope,
                generation.generation_id,
                "retrieval augmented generation enables large language models",
                kind="relation",
                top_k=1,
                metadata_filter=lambda metadata: metadata["predicate_id"] == PREDICATE,
                ledger=ledger,
            )
            assert claim.lexical_rank and claim.vector_rank
            assert store.resolve(scope, claim.reference, ledger=ledger) == claim.record
            (support,) = claim.evidence
            quote = support.properties.to_dict()["quote"]
            assert support.span is not None and support.span.extract(asset).decode() == quote
            print(f"Relation hit: {claim.record.predicate_id} — {quote!r}")
            print(
                f"Evidence: Wikipedia revision {REVISION}, bytes [{support.span.start}:{support.span.end}]"
            )


if __name__ == "__main__":
    main()
