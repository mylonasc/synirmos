"""Studio's passage adapter: pin inputs, compute outside the lock, then stage."""

from dataclasses import asdict, dataclass
from pathlib import Path

from langsmith import tracing_context

from synirmos.core.context import ContextResult, ExposureSet
from synirmos.core.contracts import contract_id
from synirmos.core.extraction import ExtractionLimits, ExtractionOperation, ExtractionSubject
from synirmos.core.graph import GraphScope
from synirmos.core.ports.extraction import ExtractionActivity, observe_extraction
from synirmos.extraction.correction import CorrectingExtractor
from synirmos.extraction.fakes import CapitalizedMentionFake
from synirmos.extraction.profiles import profile_for_extractor, propose_and_validate
from synirmos.facade import PublishedRelease
from synirmos.processing.ontology.compiler import compile_schema, correction_policy_for_release
from synirmos.runtime.extraction_jobs import PassageArtifact
from synirmos.runtime.jobs import TaskProgress

from . import models, workflow
from .workspace import RESOLVED


@dataclass(frozen=True)
class PassageInputs:
    subject: ExtractionSubject
    original: bytes
    sample: str | None
    ontology: PublishedRelease
    available: ContextResult
    known: ContextResult | None
    exposure: ExposureSet
    settings: models.Settings
    chat: models.PreparedChatProvider | None
    root: Path


def prepare(w, record, chunk, scope: GraphScope) -> PassageInputs:
    source = w.get("source", record["source_id"])
    subject, original = w.subject(source, chunk)
    config = models.get(w)
    live = record["engine"] in {"ollama", "llm"}
    with w.replay_scope(scope) as (session, ontology):
        available = workflow.context(session)
        known, exposure = (
            workflow.prepare_jere_context(session, live=live, share_context=record["share_context"])
            if record["engine"] in {"jere", "ollama", "llm"}
            else (None, ExposureSet(scope=session.scope))
        )
    chat = (
        models.prepare_chat_provider(w, config, provider_id=record["provider_id"]) if live else None
    )
    return PassageInputs(
        subject,
        original,
        source["sample"],
        ontology,
        available,
        known,
        exposure,
        config,
        chat,
        w.root,
    )


def compute(ctx, inputs: PassageInputs, record, *, bind, run_id: str):
    engine = record["engine"]
    schema = compile_schema(inputs.ontology.release)
    report = {}
    if engine in {"jere", "ollama", "llm"}:
        cache = inputs.root / "artifacts" / f"queued-jere-{record['id']}.json"
        cache.parent.mkdir(exist_ok=True)
        ctx.report(TaskProgress(stage="resolving-model"))
        extractor, _, report = workflow.make_prepared_jere(
            inputs.root,
            schema,
            inputs.sample,
            inputs.subject,
            inputs.settings,
            known=inputs.known,
            exposure=inputs.exposure,
            chat=inputs.chat,
            cache_path=cache,
        )
    elif engine in {"gliner", "gliner-relex"}:
        extractor = models.local_gliner(inputs.settings, inputs.ontology.release, engine)
        report.update(model=extractor.model_id, device="cpu", threshold=extractor.threshold)
    else:
        extractor = CapitalizedMentionFake(schema)
    correcting = engine != "lexical"
    proposer = (
        CorrectingExtractor(
            extractor,
            schema,
            policy=correction_policy_for_release(inputs.ontology.release),
            known_entities=tuple(
                e for e in inputs.available.entities if e.visibility.source_instance == RESOLVED
            ),
        )
        if correcting
        else extractor
    )
    operation = ExtractionOperation(
        subject=inputs.subject,
        exposure=inputs.exposure,
        profile=profile_for_extractor(
            proposer,
            schema,
            ontology_release=inputs.ontology.activation_id,
            limits=ExtractionLimits(**inputs.settings.candidates.model_dump()),
        ),
    )
    bind(operation.operation_id)
    if ctx.should_abort():
        return None, {}, None
    failure = None

    def fail(code):
        nonlocal failure
        failure = code

    def event(stage, index, limit):
        ctx.report(TaskProgress(stage=stage, attempt_index=index, attempt_limit=limit))

    ctx.report(TaskProgress(stage="extracting"))
    with (
        tracing_context(enabled=False),
        observe_extraction(ExtractionActivity(event, ctx.should_abort, fail)),
    ):
        candidates, gaps = propose_and_validate(
            operation, proposer, schema, inputs.original, run_id=run_id
        )
    if correcting:
        report.update(asdict(extractor.report))
        if proposer.correction_report.actions:
            report["correction"] = proposer.correction_report.model_dump(mode="json")
    if failure is not None or ctx.should_abort():
        return None, report, failure
    ctx.report(TaskProgress(stage="linking"))
    candidates, links, targets = workflow.link_prepared(
        inputs.available, inputs.ontology, candidates, source_id=record["source_id"], run_id=run_id
    )
    if links is not None:
        report.update(linking=links.model_dump(mode="json"), link_targets=targets)
    return (
        PassageArtifact(phase="linked", candidates=candidates, gaps=gaps, linking=links),
        report,
        None,
    )


def artifact_ref(job_id: str, chunk: int) -> str:
    return contract_id("studio-passage-artifact", job_id, str(chunk))
