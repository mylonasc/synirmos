"""Run one offline JERE → linking → review job without a server or a graph database.

Run: ``uv run python examples/onto_kg/queued_passage.py``.
Production hosts restore captured revisions and pins from durable storage instead
of rebuilding these fixed demonstration inputs.
"""

from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from synirmos.core.context import ExposureSet
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import ExtractionOperation
from synirmos.core.graph import ApprovalStatus, ScopeGrant, ScopeRequest, SnapshotPin, Visibility
from synirmos.core.linking import LinkingContext
from synirmos.core.models import LLMSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.extraction.agentic import JereExtractor
from synirmos.extraction.fakes import FakeChatMessage, scripted_chat_model
from synirmos.extraction.profiles import profile_for_extractor
from synirmos.extraction.schema import ExtractionSchema
from synirmos.extraction.subjects import subject_for_span
from synirmos.parsing.text import TextParser
from synirmos.processing.agentic import AgentCache, JereLimits, ProposerVocabulary
from synirmos.resolution.linking import ExactNameEntityLinker
from synirmos.runtime.extraction_jobs import (
    EXTRACT,
    LINK,
    STAGE,
    PassageArtifacts,
    PassageJobHandlers,
    PreparedExtraction,
    PreparedLinking,
    extraction_input_ref,
    linking_input_ref,
)
from synirmos.runtime.job_worker import JobDispatcher
from synirmos.runtime.jobs import Dependency, JobSpec, SqliteJobQueue, TaskSpec
from synirmos.sources.text_document import capture_text
from synirmos.staging.store import StagingStore


def _inputs(root):
    at = datetime(2026, 12, 1, tzinfo=UTC)
    source, release, collection = "example:source", "example:release", "example:collection"
    execution = json_fingerprint("offline-demonstration-v1")
    timing = RevisionTiming(valid=ValidInterval(start=at), observed_at=at, info_horizon=at)
    captured = capture_text(
        "Ada visits London.",
        document=TextDocument(key=SourceKey(source_instance=source, native_key="passage")),
        timing=timing,
        media_type="text/plain",
    )
    visibility = Visibility(
        source_instance=source,
        collection_ids=(collection,),
        approval=ApprovalStatus.APPROVED,
        timing=timing,
    )
    parsed = TextParser().parse(captured.revision, captured.data)
    subject = subject_for_span(captured.revision, parsed.text_span, parsed.text, visibility)
    read = ReadPoint(valid_time=at, info_horizon=at)
    pin = SnapshotPin(
        database_id="example:db",
        snapshot_id="example:snapshot",
        point=read,
        provenance_fingerprint=execution,
        graph_profile_fingerprint=execution,
        ontology_release=release,
    )
    scope = ScopeGrant(
        principal_id="example:user",
        authorization_fingerprint=execution,
        snapshot=pin,
        source_instances=(source,),
        collection_ids=(collection,),
    ).restrict(ScopeRequest(point=read))
    allowed = ("onto:person",)
    schema = ExtractionSchema(allowed_classes=allowed)
    scripted = scripted_chat_model(
        (
            FakeChatMessage(
                content=(
                    '{"entities":[{"key":"a","name":"Ada","class_id":"onto:person",'
                    '"evidence_quotes":["Ada"]}],"relations":[]}'
                )
            ),
        )
    )
    extractor = JereExtractor(
        scripted,
        LLMSettings(provider="fixture", model="script", max_attempts=1),
        cache=AgentCache(root / "agent-cache.json"),
        limits=JereLimits(max_tool_steps=0),
        vocabulary=ProposerVocabulary(allowed_classes=allowed),
    )
    operation = ExtractionOperation(
        subject=subject,
        exposure=ExposureSet(scope=scope),
        profile=profile_for_extractor(extractor, schema, ontology_release=release),
    )
    return PreparedExtraction(operation, schema, captured.data, extractor, execution)


def run(root):
    prepared = _inputs(root)
    scope = prepared.operation.exposure.scope
    execution = prepared.execution_fingerprint
    extract_ref = extraction_input_ref(prepared.operation, execution)
    link_ref = linking_input_ref(scope, execution)
    queue = SqliteJobQueue(root / "queue.sqlite3")
    staging = StagingStore(root / "staging.jsonl")

    def prepare_extraction(ref, /):
        if ref != extract_ref:
            raise ValueError("The host has no such authorized input")
        return nullcontext(prepared)

    def prepare_linking(ref, candidates, /):
        if ref != link_ref:
            raise ValueError("The host has no such authorized linking context")
        return nullcontext(
            PreparedLinking(
                scope, LinkingContext(candidates=candidates), ExactNameEntityLinker(), execution
            )
        )

    pipeline = PassageJobHandlers(
        PassageArtifacts(root / "candidates.sqlite3"),
        prepare_extraction=prepare_extraction,
        prepare_linking=prepare_linking,
        open_staging=lambda: nullcontext(staging),
    )
    queue.submit(
        JobSpec(
            job_id="demo",
            tasks=(
                TaskSpec(task_id="extract", kind=EXTRACT, input_ref=extract_ref),
                TaskSpec(
                    task_id="link",
                    kind=LINK,
                    input_ref=link_ref,
                    depends_on=(Dependency(task_id="extract", requires_output=True),),
                ),
                TaskSpec(
                    task_id="stage",
                    kind=STAGE,
                    depends_on=(Dependency(task_id="link", requires_output=True),),
                ),
            ),
        )
    )
    worker = JobDispatcher(queue, pipeline.handlers(), recovery=pipeline.recovery())
    worker.start()
    try:
        deadline = monotonic() + 10
        while True:
            snapshot = queue.snapshot("demo")
            if all(task.status == "succeeded" for task in snapshot.tasks):
                break
            if monotonic() >= deadline or any(task.error_code for task in snapshot.tasks):
                raise RuntimeError("Demo did not stage a proposal")
            sleep(0.05)
    finally:
        if not worker.stop(timeout=10):
            raise RuntimeError("Worker did not drain")
    for event in queue.events():
        label = event.progress.stage if event.progress else event.kind
        print(event.cursor, event.task_id or event.job_id, label)
    proposal = staging.get(snapshot.tasks[-1].output_ref)
    assert not proposal["reviews"]
    print("Staged for review:", ", ".join(item.name for item in proposal["candidates"].entities))


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory))
