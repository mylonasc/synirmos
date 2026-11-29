"""Ingest a Wikipedia excerpt and search LanceDB with real Ollama embeddings."""

import argparse
import re
from datetime import UTC, datetime
from hashlib import sha256
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

from gestaltdb.viz.api import VizOptions, visualize_nodes_edges

from synirmos.core.budgets import BudgetLedger
from synirmos.core.context import ContextRequest, ExposureSet, ResultStatus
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
    GraphScope,
    GraphWriteBatch,
    RelationshipRecord,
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
from synirmos.integrations.llm_providers import ollama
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


def ollama_indexer(base_url: str, model: str, dimension: int) -> GraphHybridIndexer:
    """Identify the installed model by digest, not just its mutable tag."""
    installed = ollama.get_installed_model(model, base_url=base_url, require_capability="embedding")
    options = {"dimensions": dimension, "num_gpu": 0}
    embedder = ollama.build_embedding_model(
        installed.name, base_url=base_url, client_kwargs={"timeout": 180}, keep_alive=60, **options
    )
    config = IndexerConfig(
        provider="ollama",
        model=installed.name,
        model_revision=installed.digest,
        model_options_fingerprint=json_fingerprint(options),
        dimension=dimension,
        projection=DEFAULT_PROJECTION,
    )
    return GraphHybridIndexer(config, LanceDBHybridIndex, embedder)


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


def render_graphs(
    graph: GestaltGraphStore, scope: GraphScope, hit: RelationshipRecord, quote: str, output: Path
) -> None:
    """Compare the full scoped snapshot and the hit's one-hop selection."""
    with GestaltReadSessionFactory(graph).open(scope) as session:
        context = session.reader.read(ContextRequest(subject_id=hit.relationship_id, scope=scope))
    if context.status != ResultStatus.COMPLETE or context.gaps or hit not in context.relationships:
        raise ValueError("Cannot render the result from a complete, matching graph snapshot")

    seeds = {hit.source_id, hit.target_id}
    neighbors = [
        edge
        for edge in context.relationships
        if seeds.intersection((edge.source_id, edge.target_id))
    ]
    node_ids = {key for edge in neighbors for key in (edge.source_id, edge.target_id)}

    def display_node(node):
        props = node.properties.to_dict()
        label = props.get("name") or props.get("title") or props.get("heading") or node.entity_id
        if "Chunk" in node.labels:
            label = f"Chunk: {props['text'].strip()[:70]}"
        return {"id": node.entity_id, "labels": list(node.labels), "properties": {"name": label}}

    def display_edge(edge):
        return {
            "id": edge.relationship_id,
            "source": edge.source_id,
            "target": edge.target_id,
            "properties": {"type": edge.predicate_id}
            | (
                {"label": f"{edge.predicate_id} (search hit)", "evidence": quote}
                if edge == hit
                else {"label": edge.predicate_id}
            ),
        }

    views = (
        ("Full graph", context.entities, context.relationships),
        (
            "Selection graph: one-hop neighborhood",
            [n for n in context.entities if n.entity_id in node_ids],
            neighbors,
        ),
    )
    sections = []
    for title, nodes, edges in views:
        figure = visualize_nodes_edges(
            [display_node(node) for node in nodes],
            [display_edge(edge) for edge in edges],
            options=VizOptions(
                title=title,
                node_label_property="name",
                edge_label_property="label",
                edge_labels="all",
            ),
        )
        # Each self-contained viewer gets its own DOM without a second output file.
        sections.append(
            f"<section><h2>{title}</h2><p>{len(nodes)} nodes, {len(edges)} edges</p>"
            f'<iframe title="{title}" sandbox="allow-scripts" '
            f'srcdoc="{escape(figure.as_html(), quote=True)}"></iframe></section>'
        )
    output.write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Wikipedia hybrid search graphs</title>"
        "<style>body{font:1rem system-ui;margin:1rem}main{display:grid;gap:1rem;"
        "grid-template-columns:repeat(auto-fit,minmax(min(100%,32rem),1fr))}"
        "iframe{width:100%;height:680px;border:0}</style>"
        "<h1>Wikipedia hybrid search graphs</h1>"
        "<p>Both views use the same approved snapshot as the search.</p>"
        f"<main>{''.join(sections)}</main></html>",
        encoding="utf-8",
    )
    print(f"Full graph and selection graph: {output.resolve()}")


def run_demo(indexer: GraphHybridIndexer, graph_output: Path) -> None:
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
            store = HybridVectorGraphStore(graph, root / "vectors", indexer)
            ledger = BudgetLedger(Budgets())
            generation = store.build(scope, ledger)
            matches = store.search(
                scope,
                generation.generation_id,
                "retrieval augmented generation",
                mode="hybrid",
                kind="chunk",
                top_k=2,
                ledger=ledger,
            )
            assert matches and matches[0].lexical_rank and matches[0].vector_rank
            print("Chunk hit:", matches[0].record.properties.to_dict()["text"].strip()[:120])
            query = "retrieval augmented generation enables large language models"
            entity_hits = store.search(
                scope,
                generation.generation_id,
                "retrieval augmented generation",
                mode="hybrid",
                metadata_filter=lambda metadata: (
                    metadata["record_type"] == "entity" and "Entity" in metadata["labels"]
                ),
                ledger=ledger,
            )
            assert any(hit.lexical_rank and hit.vector_rank for hit in entity_hits)
            print(
                "Entity hits:",
                ", ".join(hit.record.properties.to_dict()["name"] for hit in entity_hits),
            )
            (claim,) = store.search(
                scope,
                generation.generation_id,
                query,
                mode="hybrid",
                top_k=1,
                metadata_filter=lambda metadata: (
                    metadata["record_type"] == "relation" and metadata["predicate_id"] == PREDICATE
                ),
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
            mixed = store.search(
                scope,
                generation.generation_id,
                query,
                mode="hybrid",
                metadata_filter=lambda metadata: metadata["record_type"] in {"entity", "relation"},
                ledger=ledger,
            )
            assert claim.reference in {hit.reference for hit in mixed}
            assert any(hit.reference == entity_hits[0].reference for hit in mixed)
            print(f"Mixed entity/relation hits: {len(mixed)}")
            assert isinstance(claim.record, RelationshipRecord)
            render_graphs(graph, scope, claim.record, quote, graph_output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=ollama.DEFAULT_BASE_URL)
    parser.add_argument(
        "--model", default="qwen3-embedding:latest", help="Installed Ollama model name"
    )
    parser.add_argument(
        "--dimension", default=512, type=int, help="Requested embedding output dimension"
    )
    parser.add_argument(
        "--graph-output",
        type=Path,
        default=Path("rag-neighborhood.html"),
        help="Where to write both graph views as HTML (overwrites an existing file)",
    )
    args = parser.parse_args()
    indexer = ollama_indexer(args.base_url, args.model, args.dimension)
    print(f"Ollama embeddings: {indexer.config.model} ({indexer.config.dimension} dimensions)")
    run_demo(indexer, args.graph_output)


if __name__ == "__main__":
    main()
