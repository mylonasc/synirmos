"""#88 matching-corpus read benchmark: a ~150-chunk LMDB store, then measured reads.

Run with ``uv run python scripts/benchmark_reads.py``. This is a bounded
measurement harness for the read-reuse slice, not a capacity claim and not part
of ``scripts/check.py``; the formal workload matrix stays in #71. It uses only
the installed GestaltDB/Synirmos stack with the deterministic extraction fake —
no network, models or user data.

It rebuilds the shape reported in #88 (a ~150-chunk reviewed publication over
LMDB) and measures, on the same store: the whole-graph ``select`` scan (the
original >10 s path), cold vs warm pinned ``select_pinned``, repeated
``retrieve()`` through the facade (fresh provider per call), audit-cache
hit/miss counts and repeated point-reasoning evaluations. Exit code is
non-zero when same-session reuse breaks or a measured regression exceeds the
post-fix bounds here; machine noise tolerates ~3x, while pre-fix behaviour is
quadratic and fails by an order of magnitude.
"""

from __future__ import annotations

import json
import platform
import resource
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from synirmos.core.context import ContextRequest, ExposureSet
from synirmos.core.contracts import ArtifactSpec, SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import ExtractionOperation, ExtractionProfile, ReviewDecision
from synirmos.core.graph import (
    ApprovalStatus,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    Visibility,
)
from synirmos.core.models import GraphSettings
from synirmos.core.reasoning import PointReasoningLimits
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.subjects import subject_for_span
from synirmos.extraction.validation import validate_proposal
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.parsing.text import TextParser
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import (
    OntologyClass,
    OntologyProperty,
    PropertyEntailment,
)
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.resolution import ResolutionMap
from synirmos.runtime.publication import publish_approved
from synirmos.sources.text_document import capture_text
from synirmos.staging.store import StagingStore
from synirmos.storage.backends.gestaltdb import GestaltGraphStore
from synirmos.storage.batches import iter_write_batches
from synirmos.storage.mappings.document import DocumentMapper
from synirmos.storage.mappings.evidence import EvidenceMapper
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider, OntologyMapper
from synirmos.storage.mappings.resolved import ResolvedMapper
from synirmos.storage.readers import GestaltReadSessionFactory
from synirmos.storage.write_policy import WritePolicy

AT = datetime(2026, 12, 1, tzinfo=UTC)
TIMING = RevisionTiming(valid=ValidInterval(start=AT), observed_at=AT, info_horizon=AT)
PERSON, ORG = "onto:person", "onto:organization"
WORKS, EMPLOYS = "onto:works_for", "onto:employs"
SOURCE, COLLECTION = "bench:reads", "bench:reads:col"
FILLER = "in the county of the valley a quiet morning passed over the moor"


def spec(name: str) -> ArtifactSpec:
    return ArtifactSpec(
        implementation=f"bench:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )


def corpus_text(sentences: int) -> str:
    return "\n".join(f"Ada{i} works at Acme{i}. {FILLER}"[:92] for i in range(sentences))


def build_mappers() -> tuple:
    return (
        DocumentMapper(SOURCE, approval=ApprovalStatus.APPROVED),
        OntologyMapper(),
        ResolvedMapper(domain_predicates=(WORKS,)),
        EvidenceMapper(),
    )


def publish_workload(directory: Path, sentences: int = 150) -> dict:
    registry = OntologyRegistry(updated_at=AT)
    registry, _ = registry.register_class(OntologyClass(class_id=PERSON, name="Person"), at=AT)
    registry, _ = registry.register_class(OntologyClass(class_id=ORG, name="Organization"), at=AT)
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id=WORKS,
            name="worksFor",
            domains=(PERSON,),
            ranges=(ORG,),
            contextualizing=True,
            entailment=PropertyEntailment(inverse_of=EMPLOYS),
        ),
        at=AT,
    )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id=EMPLOYS,
            name="employs",
            domains=(ORG,),
            ranges=(PERSON,),
            contextualizing=True,
            entailment=PropertyEntailment(inverse_of=WORKS),
        ),
        at=AT,
    )
    release = registry.release("v1", at=AT, created_by="bench")
    schema = compile_schema(release)

    captured = capture_text(
        corpus_text(sentences),
        document=TextDocument(key=SourceKey(source_instance=SOURCE, native_key="moor")),
        timing=TIMING,
        media_type="text/plain",
    )
    parsed = TextParser().parse(captured.revision, captured.data)
    chunks = tuple(
        LangChainChunker(ChunkingSettings(chunk_characters=90, overlap_characters=0)).chunk(
            captured.revision, captured.data
        )
    )

    visibility = Visibility(
        source_instance=SOURCE,
        collection_ids=(COLLECTION,),
        approval=ApprovalStatus.APPROVED,
        timing=TIMING,
    )
    point = ReadPoint(valid_time=AT, info_horizon=AT)
    exposure_scope = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=SnapshotPin(
            database_id="bench:db",
            snapshot_id="s:1",
            provenance_fingerprint=json_fingerprint("p"),
            graph_profile_fingerprint=json_fingerprint("g"),
            point=point,
            ontology_release="v1",
        ),
        collection_ids=(COLLECTION,),
        source_instances=(SOURCE,),
    ).restrict(ScopeRequest(point=point))
    profile = ExtractionProfile(
        task=spec("task"),
        model=spec("model"),
        prompt=spec("prompt"),
        tools=spec("tools"),
        schema_fingerprint=schema.fingerprint,
        ontology_release="v1",
    )

    document_mapper, ontology_mapper, resolved_mapper, evidence_mapper = build_mappers()
    mappers = (document_mapper, ontology_mapper, resolved_mapper)
    policy = WritePolicy(
        principal_id="bench",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=tuple(m.source_instance for m in mappers),
        collection_ids=tuple(m.collection_id for m in mappers),
        approvals=(ApprovalStatus.APPROVED,),
    )
    evidence_policy = WritePolicy(
        principal_id="bench",
        authorization_fingerprint=json_fingerprint("p"),
        source_instances=(SOURCE,),
        collection_ids=(COLLECTION,),
        approvals=(ApprovalStatus.APPROVED,),
    )

    started = time.perf_counter()
    with GestaltGraphStore.create(
        GraphSettings(path=str(directory / "g")), run_id="bench", node_indexes=("prov_run_id",)
    ) as store:
        writers = {
            "document": store.writer(profile=document_mapper.profile, policy=policy),
            "ontology": store.writer(profile=ontology_mapper.profile, policy=policy),
            "resolved": store.writer(profile=resolved_mapper.profile, policy=policy),
            "evidence": store.writer(profile=evidence_mapper.profile, policy=evidence_policy),
        }
        for batch in iter_write_batches(
            list(document_mapper.project(captured.revision, parsed, chunks, captured.data)),
            context=document_mapper.context(run_id="bench", capture_id="moor"),
            payload_size=writers["document"].encoded_payload_bytes,
        ):
            writers["document"].write(batch)
        for batch in iter_write_batches(
            list(ontology_mapper.project(release)),
            context=ontology_mapper.context(run_id="bench", capture_id="v1"),
            payload_size=writers["ontology"].encoded_payload_bytes,
        ):
            writers["ontology"].write(batch)
        store.prepare_reads()

        staging = StagingStore(directory / "staging.jsonl")
        fake = CapitalizedMentionFake(schema)
        resolution = ResolutionMap()
        receipts = []
        for chunk in chunks:
            subject = subject_for_span(
                captured.revision,
                chunk.span,
                captured.data[chunk.span.start : chunk.span.end].decode(),
                visibility,
                chunk_occurrence_id=chunk.occurrence_id,
            )
            operation = ExtractionOperation(
                subject=subject,
                profile=profile,
                exposure=ExposureSet(scope=exposure_scope, contexts=()),
            )
            proposal = fake.propose(operation, run_id="bench:run")
            valid, gaps = validate_proposal(proposal, schema, captured.data)
            assert not gaps, gaps
            staged_id = staging.stage(valid)
            staging.review(
                staged_id,
                ReviewDecision(
                    decision_id=f"bench:{chunk.occurrence_id}",
                    actor_id="reviewer:bench",
                    decided_at=AT,
                    status=ApprovalStatus.APPROVED,
                    rationale="benchmark corpus",
                ),
            )
            receipts.append(
                publish_approved(
                    staging=staging,
                    staged_id=staged_id,
                    resolution=resolution,
                    mapper=resolved_mapper,
                    evidence_mapper=evidence_mapper,
                    resolved_writer=writers["resolved"],
                    evidence_writer=writers["evidence"],
                    schema=schema,
                    reads={captured.revision.revision_id: captured.data},
                    run_id="bench",
                )
            )
        store.prepare_reads()
        publish_seconds = time.perf_counter() - started

    return {
        "publish_seconds": round(publish_seconds, 3),
        "chunks": len(chunks),
        "publication_count": len(receipts),
        "evidence_records": sum(len(r.evidence_ids) for r in receipts),
        "activation_id": ontology_mapper.release_id("v1"),
        "database": str(directory / "g"),
        "captured": captured,
        "mappers": mappers,
    }


def full_scope(store, mappers: tuple, activation_id: str):
    from synirmos.core.limits import ReadLimits

    bounds = ReadLimits(max_results=100_000, max_output_bytes=512 * 1024 * 1024)
    point = ReadPoint(valid_time=AT, info_horizon=AT)
    pin = GestaltReadSessionFactory(store).pin(
        graph_profile_fingerprint=mappers[2].profile.fingerprint,
        point=point,
        ontology_release=activation_id,
    )
    grant = ScopeGrant(
        principal_id="u",
        authorization_fingerprint=json_fingerprint("a"),
        snapshot=pin,
        collection_ids=(*tuple(m.collection_id for m in mappers), COLLECTION),
        source_instances=tuple(m.source_instance for m in mappers),
        approvals=(ApprovalStatus.APPROVED,),
        limits=bounds,
    )
    return grant.restrict(ScopeRequest(point=point, limits=bounds))


def timed(fn, repeats: int):
    samples = []
    result = None
    for _ in range(repeats):
        started = time.perf_counter()
        result = fn()
        samples.append(time.perf_counter() - started)
    return {
        "first_s": round(samples[0], 4),
        "median_s": round(statistics.median(samples), 4),
        "total_s": round(sum(samples), 4),
    }, result


def main() -> int:
    from synirmos.facade import PublishedRelease, Session

    with tempfile.TemporaryDirectory(prefix="synirmos-bench-reads-") as tmp:
        built = publish_workload(Path(tmp))
        captured = built.pop("captured")
        mappers = built.pop("mappers")
        store = GestaltGraphStore.open(GraphSettings(path=built["database"]), run_id="bench:reads")
        try:
            scope = full_scope(store, mappers, built["activation_id"])
            timings: dict = {"corpus": built}

            started = time.perf_counter()
            session = GestaltReadSessionFactory(store).open(scope)
            timings["session_open_s"] = round(time.perf_counter() - started, 4)
            try:
                reader = session.reader
                exact_reads: list = []
                original_read = reader.read

                def counting(request: ContextRequest):
                    if request.subject_id == "ontology:exact-release":
                        exact_reads.append(request)
                    return original_read(request)

                reader.read = counting  # type: ignore[method-assign]

                scan_spec, scan = timed(
                    lambda: GraphOntologyContextProvider().select(reader=reader), 1
                )
                timings["whole_graph_select_scan"] = {
                    **scan_spec,
                    "records": len(scan.context.entities) + len(scan.context.relationships),
                }

                cold_spec, policy = timed(
                    lambda: GraphOntologyContextProvider().select_pinned(reader=reader), 1
                )
                cold_loads = len(exact_reads)
                warm_spec, _ = timed(
                    lambda: GraphOntologyContextProvider().select_pinned(reader=reader), 20
                )
                timings["pinned_select_cold"] = cold_spec
                timings["pinned_select_warm_x20"] = warm_spec
                assert policy.activation_id == built["activation_id"]

                before = reader.audit_cache_stats
                facade = Session(
                    session,
                    ontology=PublishedRelease(
                        release=policy.release, activation_id=policy.activation_id
                    ),
                )
                first, _ = timed(lambda: facade.retrieve("Ada7 works at Acme7", top_k=3), 1)
                repeat, result = timed(
                    lambda: facade.retrieve("Ada42 works at Acme42", top_k=3), 10
                )
                after = reader.audit_cache_stats
                timings["retrieve_first"] = first
                timings["retrieve_x10"] = repeat
                assert result["citations"], "expected cited retrieval"

                reasoning = facade.reasoning(
                    frozen_reads={captured.revision.revision_id: captured.data},
                    limits=PointReasoningLimits(max_results=5_000),
                )
                r_first, observed = timed(lambda: reasoning.evaluate(predicate=WORKS), 1)
                r_repeat, _ = timed(lambda: reasoning.evaluate(predicate=WORKS), 10)
                timings["point_reason_first"] = {**r_first, "observed": len(observed.observed)}
                timings["point_reason_x10"] = r_repeat

                reader.read = original_read  # type: ignore[method-assign]
                warm_exact_reads = len(exact_reads) - cold_loads
                timings["audit_cache"] = {
                    "before_retrieve": before,
                    "after_retrieve": after,
                    "warm_exact_release_reads": warm_exact_reads,
                }
                timings["commits"] = len(tuple(store._db.temporal.iter_temporal_commits()))
            finally:
                session.close()

            violations = []
            if warm_spec["total_s"] > 0.1:
                violations.append(f"warm select_pinned x20 took {warm_spec['total_s']} s")
            if warm_exact_reads:
                violations.append("warm retrieve re-read the exact ontology release")
            scan_total = timings["whole_graph_select_scan"]["total_s"]
            if scan_total > 3.0:
                violations.append(f"whole-graph scan took {scan_total} s (> 3 s)")
            if repeat["total_s"] >= 30.0:
                violations.append(f"retrieve x10 took {repeat['total_s']} s (>= 30 s)")

            print(
                json.dumps(
                    {
                        "platform": platform.platform(),
                        "python": platform.python_version(),
                        "synirmos": version("synirmos"),
                        "gestaltdb": version("gestaltdb"),
                        "peak_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                        "timings": timings,
                        "violations": violations,
                    },
                    indent=2,
                )
            )
            return 1 if violations else 0
        finally:
            store.close()


if __name__ == "__main__":
    sys.exit(main())
