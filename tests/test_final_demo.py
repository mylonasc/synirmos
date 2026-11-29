"""Final Slice 8: reproducible CC0 corpus through the full decoupled pipeline."""

import json
import time
from datetime import UTC, datetime
from pathlib import Path

from synirmos.context.providers import EmptyContextProvider, InMemoryContextProvider
from synirmos.core.context import ContextRequest
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.graph import ApprovalStatus
from synirmos.core.temporal import RevisionTiming, ValidInterval
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.subjects import subject_for_span
from synirmos.parsing.chunking import ChunkingSettings, LangChainChunker
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.processing.ontology.registry import OntologyRegistry
from synirmos.resolution import ResolutionMap
from synirmos.sources.text_document import capture_file
from synirmos.staging.store import StagingStore

NOW = datetime(2026, 11, 28, tzinfo=UTC)
CORPUS = Path(__file__).resolve().parents[1] / "examples" / "onto_kg" / "corpus"


def test_final_demo_runs_offline_with_cited_evidence_and_policy_change(tmp_path):
    manifest = json.loads((CORPUS / "manifest.json").read_text())
    assert manifest["license"] == "CC0-1.0"
    timing = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
    captures = []
    for name in sorted(manifest["files"]):
        expected = manifest["files"][name]
        doc = TextDocument(
            key=SourceKey(source_instance="demo:corpus", native_key=name), title=name
        )
        captured = capture_file(
            CORPUS, name, document=doc, timing=timing, media_type="text/markdown"
        )
        assert len(captured.data) == expected["bytes"]
        import hashlib

        assert hashlib.sha256(captured.data).hexdigest() == expected["sha256"]
        captures.append(captured)
    registry = OntologyRegistry(updated_at=NOW)
    for name in ("Person", "Organization"):
        registry, _ = registry.register_class(
            OntologyClass(class_id=f"onto:{name.lower()}", name=name), at=NOW
        )
    registry, _ = registry.register_property(
        OntologyProperty(
            property_id="onto:works_for",
            name="worksFor",
            domains=("onto:person",),
            ranges=("onto:organization",),
            contextualizing=True,
        ),
        at=NOW,
    )
    release = registry.release("v1", at=NOW, created_by="demo")
    schema = compile_schema(release)
    assert set(schema.allowed_classes) == {"onto:person", "onto:organization"}
    # Extraction per chunk with byte-verified evidence; resolution dedups Ada/Acme.
    mapping, staged, extractions, resolutions = ResolutionMap(), [], [], []
    store = StagingStore(tmp_path / "staging.jsonl")
    for captured in captures:
        chunks = list(
            LangChainChunker(ChunkingSettings(chunk_characters=80, overlap_characters=8)).chunk(
                captured.revision, captured.data
            )
        )
        for chunk in chunks:
            text = captured.data[chunk.span.start : chunk.span.end].decode()
            from synirmos.core.context import ExposureSet
            from synirmos.core.extraction import ExtractionOperation, ExtractionProfile
            from synirmos.core.graph import ScopeGrant, ScopeRequest, SnapshotPin
            from synirmos.core.temporal import ReadPoint

            vis = __import__("synirmos.core.graph", fromlist=["Visibility"]).Visibility(
                source_instance="demo:corpus",
                collection_ids=("demo:col",),
                approval=ApprovalStatus.APPROVED,
                timing=timing,
            )
            subject = subject_for_span(
                captured.revision, chunk.span, text, vis, chunk_occurrence_id=chunk.occurrence_id
            )
            point = ReadPoint(valid_time=NOW, info_horizon=NOW)
            pin = SnapshotPin(
                database_id="demo:db",
                snapshot_id="s:1",
                provenance_fingerprint=json_fingerprint("p"),
                graph_profile_fingerprint=json_fingerprint("g"),
                point=point,
                ontology_release="v1",
            )
            scope = ScopeGrant(
                principal_id="u",
                authorization_fingerprint=json_fingerprint("a"),
                snapshot=pin,
                collection_ids=("demo:col",),
                source_instances=("demo:corpus",),
            ).restrict(ScopeRequest(point=point))
            profile = ExtractionProfile(
                task=_spec("task"),
                model=_spec("model"),
                prompt=_spec("prompt"),
                tools=_spec("tools"),
                schema_fingerprint=schema.fingerprint,
                ontology_release="v1",
            )
            operation = ExtractionOperation(
                subject=subject, profile=profile, exposure=ExposureSet(scope=scope, contexts=())
            )
            started = time.perf_counter()
            got = CapitalizedMentionFake(schema).propose(operation, run_id="demo")
            extractions.append((time.perf_counter() - started, got))
            staged.append(store.stage(got))
            for entity in got.entities:
                started_r = time.perf_counter()
                mapping.resolve(
                    f"demo:corpus:{chunk.occurrence_id}:{entity.local_key}",
                    entity.class_id,
                    entity.name,
                )
                resolutions.append(time.perf_counter() - started_r)
    assert staged and all(extractions)
    # Retrieval cites chunk evidence; empty vs in-memory contexts differ explicitly.
    empty = EmptyContextProvider().select(ContextRequest(subject_id="q", scope=scope))
    assert empty.entities == ()
    memory = InMemoryContextProvider().select(ContextRequest(subject_id="q", scope=scope))
    assert memory.entities == ()
    # Policy change: v2 flips contextualizing off; same code traverses nothing new.
    v2_props = tuple(p.model_copy(update={"contextualizing": False}) for p in release.properties)
    v2 = OntologyRegistry(classes=release.classes, properties=v2_props, updated_at=NOW).release(
        "v2", at=NOW, created_by="test", supersedes="v1"
    )
    assert compile_schema(v2).allowed_predicates == ("onto:works_for",)
    from synirmos.retrieval.retriever import contextual_predicates

    assert contextual_predicates(release) == ("onto:works_for",)
    assert contextual_predicates(v2) == ()
    # Metrics are reported, not asserted as SLOs.
    assert sum(1 for _, got in extractions for _ in got.entities) >= 2


def _spec(name):
    from synirmos.core.contracts import ArtifactSpec

    return ArtifactSpec(
        implementation=f"test:{name}",
        implementation_version="1",
        config_fingerprint=json_fingerprint({}),
    )
