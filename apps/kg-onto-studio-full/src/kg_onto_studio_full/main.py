"""Loopback-only application and its small JSON API."""

import argparse
import json
import os
from collections.abc import Iterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from synirmos.core.limits import ReadLimitError
from synirmos.core.logging import get_logger, log_stage
from synirmos.core.reasoning import HornRule, ReasoningLimitExceeded
from synirmos.core.supports import PublishedEqualityRef
from synirmos.processing.ontology.compiler import compile_schema
from synirmos.processing.ontology.induction_review import TermDecision
from synirmos.processing.ontology.models import OntologyClass, OntologyProperty
from synirmos.retrieval.retriever import retrieve
from synirmos.storage.errors import GraphError
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider

from . import demo, indexed, logs, maintenance, models, rules, simple_workflow, turtle, workflow
from . import jobs as jobs_module
from .multipart import PayloadTooLargeError, parse_multipart_stream
from .structure import passage_tags
from .workspace import Missing, Workbench, Workspace, point

_LOGGER = get_logger("kg_onto_studio_full.api")

STATIC = Path(__file__).with_name("static")
FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
_MISSING_REACT_UI = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Synirmos KB Studio (React UI)</title>
</head>
<body>
  <h1>Synirmos KB Studio React UI is not built yet</h1>
  <p>Run <code>cd apps/kg-onto-studio-full/frontend &amp;&amp; npm install &amp;&amp; npm run build</code>, then reload <code>/app</code>.</p>
  <p>You can still use the existing Studio UI at <a href="/">/</a>.</p>
</body>
</html>
"""
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Rationale = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Version = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")]
ChunkIndex = Annotated[int, Field(ge=0, le=64)]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Author(Command):
    version: Version
    classes: list[OntologyClass] = Field(min_length=1, max_length=20)
    properties: list[OntologyProperty] = Field(max_length=30)
    supersedes: Short | None = None


class TurtleDraft(Command):
    version: Version
    text: str = Field(min_length=1, max_length=256_000)
    base_iri: Short
    supersedes: Short | None = None
    manifest: dict | None = None
    traversal: list[Short] | None = Field(default=None, max_length=512)


class Capture(Command):
    title: Short
    text: str = Field(min_length=1, max_length=24_000)
    media_type: Literal["text/plain", "text/markdown"] = "text/plain"


class Propose(Command):
    source_id: Short
    chunk: int = Field(default=0, ge=0, le=64)
    activation: Short | None = None
    engine: Literal["jere", "lexical", "ollama", "llm", "gliner", "gliner-relex"] = "jere"
    provider_id: models.ProviderId | None = None
    consent: bool = False
    share_context: bool = False
    auto_approve: bool = False


class JobDependency(Command):
    job_id: Short
    chunk: ChunkIndex
    requires_output: bool = False


class JobCommand(Command):
    source_id: Short
    chunks: list[ChunkIndex] | None = Field(default=None, max_length=65)
    activation: Short | None = None
    engine: Literal["jere", "lexical", "ollama", "llm", "gliner", "gliner-relex"] = "jere"
    provider_id: models.ProviderId | None = None
    consent: bool = False
    share_context: bool = False
    auto_approve: bool = False
    budget: int | None = Field(default=None, ge=1, le=65)
    depends_on: list[JobDependency] = Field(default_factory=list, max_length=64)


class JobResume(Command):
    consent: bool = False
    budget: int | None = Field(default=None, ge=1, le=65)


def _source_view(row: dict) -> dict:
    return {**row, "passages": passage_tags(row)}


def _staged_proposals(w):
    ledger = workflow.staging(w)
    offset = 0
    while offset is not None:
        page, offset = ledger.list(limit=1000, offset=offset)
        yield from (workflow.proposal_view(w, row) for row in page)


class Induce(Command):
    engine: Literal["fixture", "ollama", "llm"] = "fixture"
    provider_id: models.ProviderId | None = None
    consent: bool = False
    brief: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    chunks: list[ChunkIndex] = Field(default_factory=lambda: [0], min_length=1, max_length=8)


class Review(Command):
    status: Literal["approved", "rejected"]
    rationale: Rationale


class Selection(Command):
    entity_keys: list[Short] = Field(min_length=1, max_length=32)
    relation_keys: list[Short] = Field(max_length=48)


class EntityLinks(Command):
    links: dict[Short, Short | None] = Field(min_length=1, max_length=32)


class SavePin(Command):
    label: Short
    activation: Short | None = None


class Search(Command):
    query: Rationale
    activation: Short | None = None
    pin: Short | None = None
    include_inferred: bool = False
    mode: Literal["reference", "lexical", "vector", "hybrid"] = "reference"
    generation: Short | None = None
    consent: bool = False
    top_k: int = Field(3, ge=1, le=25)
    max_hops: int = Field(2, ge=0, le=4)
    max_fanout: int = Field(10, ge=1, le=25)
    candidate_k: int | None = Field(None, ge=1, le=100)


class Evolve(Command):
    version: Version
    decisions: list[TermDecision] = Field(min_length=1, max_length=20)


class Merge(Command):
    left: Short
    right: Short
    rationale: Rationale
    revision: PublishedEqualityRef | None = None


class Revise(Command):
    version_id: Short
    rationale: Rationale


class WorkspaceReset(Command):
    confirm: bool = False


class LogLevelUpdate(Command):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class PublishRules(Command):
    preset: Short | None = None
    version: Version | None = None
    rules: list[HornRule] | None = Field(default=None, min_length=1, max_length=32)
    activation: Short | None = None


class SimpleOntologyUpdate(Command):
    ontology: dict
    preset: Short | None = None


class SimpleOntologyImport(Command):
    preset_key: Short


class SimpleOntologySyncIndex(Command):
    vector_search: Literal["exact", "ann", "auto"] = "auto"
    embedding_provider_id: models.ProviderId | Literal["hash"] | None = None
    embedding_dimension: int | None = Field(default=None, ge=8, le=4096)
    consent: bool = False
    force_rebuild: bool = False


class SimpleOntologySearch(Command):
    query: Rationale
    mode: Literal["hybrid", "lexical", "vector"] = "hybrid"
    top_k: int = Field(12, ge=1, le=50)
    kind: Literal["ontology_class", "ontology_property"] | None = None
    branch: Short | None = None
    preview_slice: bool = False
    max_classes: int = Field(18, ge=3, le=60)
    max_predicates: int = Field(6, ge=1, le=32)
    consent: bool = False


class SimpleIngest(Command):
    key: Short
    text: str = Field(min_length=1, max_length=simple_workflow.MAX_TEXT_CHARS)
    media_type: Literal["text/plain", "text/markdown"] = "text/plain"
    metadata: dict[str, str | int | float | bool] | None = None
    engine: Short = "demo"
    provider_id: models.ProviderId | None = None
    context_mode: Literal["none", "structural", "graph", "hybrid"] = "none"
    consent: bool = False
    ontology_slice_max_classes: int = Field(18, ge=4, le=60)
    ontology_slice_max_predicates: int = Field(6, ge=1, le=32)
    ontology_search_mode: Literal["hybrid", "lexical", "vector"] = "hybrid"
    max_tool_steps: int = Field(8, ge=1, le=20)
    max_repairs: int = Field(2, ge=0, le=5)


class SimpleReplace(SimpleIngest):
    replacing: Short


class SimpleDoclingCheck(Command):
    docling_url: Short = simple_workflow.DEFAULT_DOCLING_URL


class SimpleRetrieve(Command):
    query: Rationale
    mode: Literal["graph", "lexical", "vector", "hybrid"] = "graph"
    filters: dict[str, str | int | float | bool] | None = None
    entity_types: list[Short] | None = Field(default=None, max_length=32)
    reasoning: bool = False
    max_tokens: int = Field(1200, ge=64, le=16_000)
    top_k: int = Field(8, ge=1, le=50)
    include_ontology: bool = False
    ontology_top_k: int = Field(6, ge=1, le=25)


class SimpleCypher(Command):
    query: str = Field(min_length=1, max_length=4000)


class SimpleSyncIndex(Command):
    force_rebuild: bool = False
    retire_previous: bool = True
    embedding_provider_id: models.ProviderId | Literal["hash"] | None = None
    embedding_dimension: int | None = Field(default=None, ge=8, le=4096)
    consent: bool = False


def _mount_react_ui(app: FastAPI, dist_dir: Path) -> None:
    resolved = dist_dir.resolve()
    assets_dir = resolved / "assets"
    if assets_dir.is_dir():
        app.mount("/app/assets", StaticFiles(directory=assets_dir), name="react-ui-assets")

    def _serve(subpath: str = ""):
        index_file = resolved / "index.html"
        if not index_file.is_file():
            return HTMLResponse(_MISSING_REACT_UI)
        if subpath:
            candidate = (resolved / subpath).resolve()
            if candidate.is_file() and resolved in candidate.parents:
                return FileResponse(candidate)
        return FileResponse(index_file)

    @app.get("/app", include_in_schema=False)
    def react_app_root():
        return _serve()

    @app.get("/app/{subpath:path}", include_in_schema=False)
    def react_app_spa(subpath: str):
        return _serve(subpath)


def create_app(
    root: Path,
    *,
    env: Mapping[str, str] | None = None,
    frontend_dist: Path | None = None,
) -> FastAPI:
    log_buffer = logs.install_app_logging(env=env)
    workspace = Workspace(root, env=env)
    jobs_api = jobs_module.Jobs(workspace)
    pdf_runs = simple_workflow.SimplePdfRunManager()

    @asynccontextmanager
    async def lifespan(_app):
        jobs_api.startup()
        try:
            yield
        finally:
            pdf_runs.shutdown()
            jobs_api.shutdown()

    app = FastAPI(title="KG Onto Studio Full", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    with log_stage("studio.startup"), workspace.transaction() as w:
        seeded = models.bootstrap_env_providers(w)
        if seeded is not None:
            _LOGGER.info(
                "Auto-configured OpenAI provider from environment (base_url=%s, chat=%s, embedding=%s)",
                seeded["base_url"],
                seeded["chat_model"] or "unset",
                seeded["embedding_model"] or "unset",
            )
        _LOGGER.info("KG Onto Studio ready (log_level=%s)", logs.get_log_level())

    dist_dir = (frontend_dist if frontend_dist is not None else FRONTEND_DIST).resolve()

    @app.middleware("http")
    async def local_json(request: Request, call_next):
        if request.method == "POST":
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            path = request.url.path.rstrip("/")
            if path in {
                "/api/simple/ingest-pdf",
                "/api/simple/ingest-pdf-async",
                "/api/simple/ontology/upload",
            }:
                if content_type != "multipart/form-data":
                    return JSONResponse({"detail": "Use multipart/form-data"}, status_code=415)
            elif content_type != "application/json":
                return JSONResponse({"detail": "Use application/json"}, status_code=415)
            origin = request.headers.get("origin")
            if origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}":
                return JSONResponse({"detail": "Cross-origin writes are disabled"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        react_built = (dist_dir / "index.html").is_file()
        is_react_route = (
            request.url.path == "/app"
            or request.url.path.startswith("/app/")
            or (request.url.path == "/" and react_built)
        )
        if is_react_route:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; frame-ancestors 'none'"
            )
            if not request.url.path.startswith("/app/assets/"):
                response.headers["Cache-Control"] = "no-cache"
        else:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; frame-ancestors 'none'"
            )
            if request.url.path in {"/", "/governed"} or request.url.path.startswith("/static/"):
                # Revalidate the UI so a page can never initialize with a previous editor.
                response.headers["Cache-Control"] = "no-cache"
        return response

    def workbench() -> Iterator[Workbench]:
        with workspace.transaction() as work:
            yield work

    def state_workbench() -> Iterator[Workbench]:
        # A reload can land during a short worker prepare or stage transaction.
        with workspace.transaction(lock_timeout=2) as work:
            yield work

    def problem(_request, exc):
        if isinstance(exc, PayloadTooLargeError):
            code = 413
        elif isinstance(exc, Missing):
            code = 404
        elif isinstance(exc, GraphError):
            code = 409
        else:
            code = 400
        return JSONResponse({"detail": str(exc)}, status_code=code)

    for error in (
        PayloadTooLargeError,
        ValueError,
        Missing,
        GraphError,
        ReadLimitError,
        ReasoningLimitExceeded,
    ):
        app.add_exception_handler(error, problem)

    def server_problem(_request, exc):
        # Unexpected backend failures (e.g. a failed local checkpoint load) must
        # still be JSON, or the browser UI chokes parsing a plain-text 500
        # (Refs #119).
        return JSONResponse({"detail": f"Unexpected {type(exc).__name__}: {exc}"}, status_code=500)

    for error in (OSError, RuntimeError):
        app.add_exception_handler(error, server_problem)

    register_build_routes(app, workbench, state_workbench, jobs_api)
    register_read_and_maintenance_routes(app, workbench)
    register_simple_routes(app, workbench, workspace, pdf_runs)
    register_model_routes(app, workbench)
    register_log_routes(app, log_buffer)

    @app.post("/api/workspace/reset")
    def reset_workspace(data: WorkspaceReset):
        if not data.confirm:
            raise ValueError("Confirm full workspace reset with confirm=true")
        with log_stage("studio.reset"):
            result = jobs_api.reset_workspace()
            _LOGGER.info("Workspace reset completed")
            return result

    @app.get("/", include_in_schema=False)
    def index():
        react_index = dist_dir / "index.html"
        if react_index.is_file():
            return FileResponse(react_index)
        return FileResponse(STATIC / "index.html")

    @app.get("/governed", include_in_schema=False)
    def governed_index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    _mount_react_ui(app, dist_dir)
    return app


def register_build_routes(app, workbench, state_workbench, jobs_api):
    W = Annotated[Workbench, Depends(workbench)]

    @app.get("/api/state")
    def state(w: Annotated[Workbench, Depends(state_workbench)]):
        return {
            "template": demo.ONTOLOGY,
            "turtle_template": turtle.template(),
            "models": {
                "settings": models.get(w),
                "providers": models.list_providers(w),
                "capabilities": models.capabilities(),
                "fields": models.configuration_schema(),
            },
            "samples": {key: title for key, (title, _) in demo.SAMPLES.items()}
            | {demo.HOUND_SAMPLE: demo.HOUND_TITLE},
            "releases": w.rows("release"),
            "sources": [
                {
                    "id": row["id"],
                    "title": row["title"],
                    "sample": row["sample"],
                    "chunks": len(row["chunks"]),
                    "sections": row.get("sections", []),
                    "passages": passage_tags(row),
                }
                for row in w.rows("source")
            ],
            "pins": w.rows("pin"),
            "rulepacks": w.rows("rulepack"),
            "index_available": indexed.available(),
            "indexes": w.rows("index"),
            "induction": w.rows("induction"),
            "proposals": list(_staged_proposals(w)),
            "jobs": jobs_api.recent(),
        }

    @app.post("/api/ontology", status_code=201)
    def author(data: Author, w: W):
        return w.author(**data.model_dump())

    @app.post("/api/ontology/turtle/preview")
    def preview_turtle(data: TurtleDraft, w: W):
        return turtle.draft(w, data)

    @app.post("/api/ontology/turtle", status_code=201)
    def publish_turtle(data: TurtleDraft, w: W):
        return turtle.draft(w, data, publish=True)

    @app.get("/api/ontology/template/drammar")
    def drammar_template():
        return turtle.drammar_template()

    @app.get("/api/ontology/{activation}")
    def ontology(activation: str, w: W):
        release = w.release(activation, at=point())
        return {
            "activation": release.activation_id,
            "release": release.release,
            "schema": compile_schema(release.release),
            "base_iri": w.get("release", activation).get("base_iri", turtle.DEFAULT_BASE_IRI),
        }

    @app.get("/api/ontology/{activation}/artifact/{kind}")
    def artifact(activation: str, kind: Literal["ttl", "policy", "review"], w: W):
        folder = w.root / "artifacts" / w.get("release", activation)["artifact"]
        file = (
            folder
            / {"ttl": "ontology.ttl", "policy": "ontology.policy.json", "review": "review.json"}[
                kind
            ]
        )
        if not file.is_file():
            raise Missing("This release has no such artifact")
        return FileResponse(file, filename=file.name)

    @app.post("/api/sources", status_code=201)
    def capture(data: Capture, w: W):
        return _source_view(w.capture(**data.model_dump()))

    @app.post("/api/samples/hound", status_code=201)
    def sample_hound(w: W):
        rows = [
            w.capture(title=title, text=text, media_type="text/markdown", sample=sample)
            for sample, title, text in demo.hound_chapters()
        ]
        chapters = [
            {"id": row["id"], "title": row["title"], "chunk_count": len(row["chunks"])}
            for row in rows
        ]
        return {"title": demo.HOUND_TITLE, "chapters": chapters}

    @app.post("/api/samples/{sample}", status_code=201)
    def sample_source(sample: str, w: W):
        if sample not in demo.SAMPLES:
            raise Missing("Unknown sample")
        for row in w.rows("source"):
            if row["sample"] == sample:
                return _source_view(row)
        title, text = demo.SAMPLES[sample]
        media_type = "text/markdown" if sample == demo.REPORT_SAMPLE else "text/plain"
        return _source_view(w.capture(title=title, text=text, media_type=media_type, sample=sample))

    @app.get("/api/sources/{source_id}")
    def source(source_id: str, w: W):
        return _source_view(w.get("source", source_id))

    @app.post("/api/proposals", status_code=201)
    def propose(data: Propose, w: W):
        return workflow.propose(w, **data.model_dump())

    # Resumable extraction jobs. Job reads and Stop stay outside the workspace
    # transaction so the progress bar works while a passage is extracting;
    # start/resume claim the single job slot first, then validate consent and
    # chunk bounds in one short transaction of their own.
    @app.post("/api/jobs/extract", status_code=201)
    def start_job(data: JobCommand):
        return jobs_api.start(**data.model_dump())

    @app.get("/api/jobs")
    def extract_jobs():
        return jobs_api.recent()

    @app.get("/api/jobs/{job_id}")
    def extract_job(job_id: str):
        return jobs_api.read(job_id)

    @app.post("/api/jobs/{job_id}/stop")
    def stop_job(job_id: str):
        return jobs_api.stop(job_id)

    @app.post("/api/jobs/{job_id}/resume")
    def resume_job(job_id: str, data: JobResume):
        return jobs_api.resume(job_id, **data.model_dump())

    @app.get("/api/jobs/{job_id}/events")
    def job_events(
        job_id: str,
        after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int, Query(ge=1, le=256)] = 100,
    ):
        return jobs_api.events(job_id, after, limit)

    @app.post("/api/jobs/{job_id}/abort")
    def abort_job(job_id: str):
        return jobs_api.abort(job_id)

    @app.post("/api/jobs/{job_id}/tasks/{task_id}/abort")
    def abort_task(job_id: str, task_id: Short):
        return jobs_api.abort(job_id, task_id)

    @app.post("/api/proposals/{handle}/review")
    def review(handle: str, data: Review, w: W):
        return workflow.review(w, handle, **data.model_dump())

    @app.post("/api/proposals/{handle}/selection", status_code=201)
    def select_candidates(handle: str, data: Selection, w: W):
        return workflow.select_candidates(w, handle, **data.model_dump())

    @app.post("/api/proposals/{handle}/links", status_code=201)
    def update_proposal_links(handle: str, data: EntityLinks, w: W):
        return workflow.update_links(w, handle, links=data.links)

    @app.post("/api/proposals/{handle}/publish")
    def publish(handle: str, w: W):
        return workflow.publish(w, handle)


async def _parse_pdf_multipart_request(request: Request) -> dict:
    form = await parse_multipart_stream(request, max_file_bytes=simple_workflow.MAX_PDF_BYTES)
    uploaded = form.files.get("file")
    if uploaded is None:
        raise ValueError("Multipart upload requires a 'file' part")
    filename = (uploaded.filename or "document.pdf").strip() or "document.pdf"
    fields = form.fields
    context_mode = fields.get("context_mode", "").strip() or "none"
    if context_mode not in {"none", "structural", "graph", "hybrid"}:
        raise ValueError("context_mode must be one of 'none', 'structural', 'graph', 'hybrid'")
    raw_pages = fields.get("max_pages_per_batch", "").strip()
    if raw_pages:
        try:
            max_pages_per_batch = int(raw_pages)
        except ValueError as exc:
            raise ValueError("max_pages_per_batch must be a positive integer") from exc
        if max_pages_per_batch < 1 or max_pages_per_batch > 100:
            raise ValueError("max_pages_per_batch must be between 1 and 100")
    else:
        max_pages_per_batch = 10
    raw_meta = fields.get("metadata", "").strip()
    metadata = None
    if raw_meta:
        try:
            parsed_meta = json.loads(raw_meta)
        except ValueError as exc:
            raise ValueError("metadata must be a JSON object") from exc
        if not isinstance(parsed_meta, dict):
            raise ValueError("metadata must be a JSON object")
        metadata = parsed_meta
    return {
        "filename": filename,
        "content": uploaded.data,
        "key": fields.get("key", "").strip() or None,
        "metadata": metadata,
        "docling_url": fields.get("docling_url", "").strip() or simple_workflow.DEFAULT_DOCLING_URL,
        "engine": fields.get("engine", "").strip() or "demo",
        "provider_id": fields.get("provider_id", "").strip() or None,
        "context_mode": context_mode,
        "consent": fields.get("consent", "").strip().lower() in {"1", "true", "yes", "on"},
        "run_id": fields.get("run_id", "").strip() or None,
        "max_pages_per_batch": max_pages_per_batch,
        "bypass_docling_cache": fields.get("bypass_docling_cache", "").strip().lower()
        in {"1", "true", "yes", "on"},
    }


def register_simple_routes(
    app: FastAPI,
    workbench,
    workspace: Workspace,
    pdf_runs: simple_workflow.SimplePdfRunManager,
) -> None:
    W = Annotated[Workbench, Depends(workbench)]

    @app.get("/api/simple/state")
    def simple_state(w: W):
        return simple_workflow.get_state(w)

    @app.get("/api/simple/graph")
    def simple_graph(
        document_id: str | None = Query(default=None),
        revision_id: str | None = Query(default=None),
        seed_entity_id: str | None = Query(default=None),
        query: str | None = Query(default=None),
        query_mode: Literal["graph", "lexical", "vector", "hybrid"] = Query(default="graph"),
        project: str | None = Query(default=None),
        entity_type: str | None = Query(default=None),
        hops: int = Query(default=1, ge=0, le=4),
        fanout: int = Query(default=25, ge=1, le=500),
        limit: int = Query(default=150, ge=1, le=1000),
        max_edges: int = Query(default=400, ge=1, le=2000),
        cursor: str | None = Query(default=None),
    ):
        return simple_workflow.get_graph_viz(
            workspace.root,
            document_id=document_id,
            revision_id=revision_id,
            seed_entity_id=seed_entity_id,
            query=query,
            query_mode=query_mode,
            project=project,
            entity_type=entity_type,
            hops=hops,
            fanout=fanout,
            limit=limit,
            max_edges=max_edges,
            cursor=cursor,
        )

    @app.get("/api/simple/sources/{revision_id:path}")
    def simple_source(revision_id: str, w: W):
        return simple_workflow.get_source(w, revision_id)

    @app.get("/api/simple/entities/{entity_id:path}/citations")
    def simple_entity_citations(entity_id: str):
        return simple_workflow.get_entity_citations(workspace.root, entity_id)

    @app.post("/api/simple/ontology")
    def simple_set_ontology(data: SimpleOntologyUpdate, w: W):
        return simple_workflow.set_ontology(w, ontology_dict=data.ontology, preset=data.preset)

    @app.post("/api/simple/ontology/import")
    def simple_import_ontology(data: SimpleOntologyImport, w: W):
        with log_stage("studio.simple.ontology.import", preset=data.preset_key):
            return simple_workflow.import_ontology(w, preset_key=data.preset_key)

    @app.post("/api/simple/ontology/upload")
    async def simple_upload_ontology(request: Request):
        form = await parse_multipart_stream(
            request, max_file_bytes=simple_workflow.large_onto.MAX_ONTOLOGY_BYTES
        )
        uploaded = form.files.get("file")
        if uploaded is None:
            raise ValueError("Multipart upload requires a 'file' part")
        filename = (uploaded.filename or "ontology.obo").strip() or "ontology.obo"

        def _do_upload():
            with workspace.transaction(lock_timeout=4) as w:
                return simple_workflow.import_ontology(w, filename=filename, content=uploaded.data)

        with log_stage("studio.simple.ontology.upload", filename=filename):
            return await run_in_threadpool(_do_upload)

    @app.post("/api/simple/ontology/sync-index")
    def simple_sync_ontology_index(w: W, data: SimpleOntologySyncIndex | None = None):
        opts = data or SimpleOntologySyncIndex()
        with log_stage(
            "studio.simple.ontology.sync_index",
            vector_search=opts.vector_search,
            provider=opts.embedding_provider_id or "default",
        ):
            return simple_workflow.sync_ontology_index(
                w,
                vector_search=opts.vector_search,
                embedding_provider_id=opts.embedding_provider_id,
                embedding_dimension=opts.embedding_dimension,
                consent=opts.consent,
                force_rebuild=opts.force_rebuild,
            )

    @app.post("/api/simple/ontology/search")
    def simple_search_ontology(data: SimpleOntologySearch, w: W):
        with log_stage("studio.simple.ontology.search", mode=data.mode):
            return simple_workflow.search_ontology(w, **data.model_dump())

    @app.get("/api/simple/ontology/terms/{term_id:path}")
    def simple_get_ontology_term(term_id: str):
        return simple_workflow.get_ontology_term(workspace.root, term_id)

    @app.post("/api/simple/ingest", status_code=201)
    def simple_ingest(data: SimpleIngest, w: W):
        with log_stage("studio.simple.ingest", key=data.key, engine=data.engine):
            return simple_workflow.ingest_text(w, **data.model_dump())

    @app.post("/api/simple/replace", status_code=201)
    def simple_replace(data: SimpleReplace, w: W):
        with log_stage("studio.simple.replace", key=data.key, replacing=data.replacing):
            return simple_workflow.replace_text(w, **data.model_dump())

    @app.post("/api/simple/ingest-pdf", status_code=201)
    async def simple_ingest_pdf(request: Request):
        parsed = await _parse_pdf_multipart_request(request)

        def _prepare():
            with workspace.transaction(lock_timeout=4) as w:
                return simple_workflow.prepare_extractor(
                    w,
                    engine=parsed["engine"],
                    provider_id=parsed["provider_id"],
                    consent=parsed["consent"],
                )

        ontology, extractor = await run_in_threadpool(_prepare)
        with log_stage(
            "studio.simple.ingest_pdf", filename=parsed["filename"], engine=parsed["engine"]
        ):
            return await run_in_threadpool(
                simple_workflow.ingest_pdf,
                workspace.root,
                **parsed,
                ontology=ontology,
                extractor=extractor,
                extractor_prepared=True,
            )

    @app.post("/api/simple/ingest-pdf-async", status_code=202)
    async def simple_ingest_pdf_async(request: Request):
        parsed = await _parse_pdf_multipart_request(request)

        def _prepare():
            with workspace.transaction(lock_timeout=4) as w:
                return simple_workflow.prepare_extractor(
                    w,
                    engine=parsed["engine"],
                    provider_id=parsed["provider_id"],
                    consent=parsed["consent"],
                )

        ontology, extractor = await run_in_threadpool(_prepare)
        with log_stage(
            "studio.simple.ingest_pdf_async",
            filename=parsed["filename"],
            engine=parsed["engine"],
        ):
            return pdf_runs.start(
                workspace.root,
                **parsed,
                ontology=ontology,
                extractor=extractor,
                extractor_prepared=True,
            )

    @app.get("/api/simple/ingest-runs")
    def simple_list_ingest_runs():
        return {"runs": pdf_runs.list_runs(workspace.root)}

    @app.get("/api/simple/ingest-runs/{run_id}")
    def simple_get_ingest_run(run_id: str):
        return pdf_runs.get_run(workspace.root, run_id)

    @app.post("/api/simple/ingest-runs/{run_id}/cancel")
    def simple_cancel_ingest_run(run_id: str):
        return pdf_runs.cancel(run_id)

    @app.post("/api/simple/docling-check")
    def simple_docling_check(data: SimpleDoclingCheck):
        return simple_workflow.check_docling(docling_url=data.docling_url)

    @app.post("/api/simple/sync-index")
    def simple_sync_index(w: W, data: SimpleSyncIndex | None = None):
        opts = data or SimpleSyncIndex()
        with log_stage("studio.simple.sync_index", force_rebuild=opts.force_rebuild):
            return simple_workflow.sync_index(
                w,
                force_rebuild=opts.force_rebuild,
                retire_previous=opts.retire_previous,
                embedding_provider_id=opts.embedding_provider_id,
                embedding_dimension=opts.embedding_dimension,
                consent=opts.consent,
            )

    @app.post("/api/simple/prune-indexes")
    def simple_prune_indexes(w: W):
        with log_stage("studio.simple.prune_indexes"):
            return simple_workflow.prune_indexes(w)

    @app.post("/api/simple/retrieve")
    def simple_retrieve(data: SimpleRetrieve, w: W):
        with log_stage(
            "studio.simple.retrieve", mode=data.mode, include_ontology=data.include_ontology
        ):
            return simple_workflow.retrieve(w, **data.model_dump())

    @app.post("/api/simple/cypher")
    def simple_cypher(data: SimpleCypher):
        with log_stage("studio.simple.cypher"):
            return simple_workflow.run_cypher(workspace.root, query=data.query)

    @app.post("/api/simple/reset")
    def simple_reset(w: W):
        del w
        with log_stage("studio.simple.reset"):
            pdf_runs.clear()
            return simple_workflow.reset_simple_kb(workspace.root)


def register_model_routes(app, workbench):
    W = Annotated[Workbench, Depends(workbench)]

    @app.get("/api/models/state")
    def model_state(w: W):
        return {
            "settings": models.get(w).model_dump(mode="json"),
            "providers": models.list_providers(w),
            "capabilities": models.capabilities(),
        }

    @app.post("/api/models")
    def save_models(data: models.Settings, w: W):
        return w.put("settings", "models", data.model_dump())

    @app.post("/api/models/ollama/catalog")
    def model_catalog(w: W):
        return {"models": models.installed_models(models.get(w))}

    @app.post("/api/models/providers", status_code=201)
    def save_provider(data: models.ProviderProfileInput, w: W):
        return models.save_provider(w, data)

    @app.post("/api/models/providers/catalog")
    def probe_provider_catalog(data: models.ProviderCatalogProbe, w: W):
        return {"models": models.probe_provider_models(w, data)}

    @app.post("/api/models/providers/{provider_id}/delete")
    def delete_provider(provider_id: str, w: W):
        return models.delete_provider(w, provider_id)

    @app.post("/api/models/providers/{provider_id}/catalog")
    def provider_catalog(provider_id: str, w: W):
        with log_stage("studio.provider.catalog", provider_id=provider_id):
            items = models.discover_provider_models(w, provider_id)
            _LOGGER.info("Fetched %d model(s) for provider %s", len(items), provider_id)
            return {"models": items}


def register_log_routes(app: FastAPI, log_buffer: logs.LogBufferHandler) -> None:
    @app.get("/api/logs")
    def list_logs(
        limit: int = 200,
        level: str | None = None,
        stage: str | None = None,
        since: int | None = None,
    ):
        return log_buffer.query(limit=limit, level=level, stage=stage, since=since)

    @app.post("/api/logs/level")
    def update_log_level(data: LogLevelUpdate):
        active = logs.set_app_log_level(data.level)
        with log_stage("studio.logging"):
            _LOGGER.info("Log level updated to %s", active)
        return {"level": active}

    @app.post("/api/logs/clear")
    def clear_logs():
        cleared = log_buffer.clear()
        return {"cleared": cleared, "level": logs.get_log_level()}


def register_read_and_maintenance_routes(app, workbench):
    W = Annotated[Workbench, Depends(workbench)]

    @app.post("/api/pins", status_code=201)
    def save_pin(data: SavePin, w: W):
        return w.save_pin(**data.model_dump())

    @app.post("/api/pins/{pin}/index", status_code=201)
    def build_index(pin: str, data: indexed.BuildRecipe, w: W):
        return indexed.build(w, pin, data)

    @app.get("/api/graph")
    def graph(w: W, pin: str | None = None, activation: str | None = None):
        with w.replay(pin) if pin else w.session(activation) as (session, release):
            return workflow.graph_view(session, release)

    @app.post("/api/retrieve")
    def search(data: Search, w: W):
        if data.mode != "reference" and not data.pin:
            raise ValueError("Indexed retrieval requires a saved snapshot and its index")
        if data.candidate_k is not None and (
            data.mode != "hybrid" or data.candidate_k < data.top_k
        ):
            raise ValueError("Hybrid candidates per leg must be at least the result count")
        bounds = data.model_dump(include={"top_k", "max_hops", "max_fanout"})
        with w.replay(data.pin) if data.pin else w.session(data.activation) as (session, release):
            if data.mode == "reference":
                result = retrieve(
                    data.query,
                    session.scope,
                    reader=session.reader,
                    ontology=GraphOntologyContextProvider(expected_release=release.release),
                    expected_release_id=release.activation_id,
                    include_inferred=data.include_inferred,
                    **bounds,
                )
            else:
                result = indexed.search(
                    w,
                    session,
                    release,
                    pin=data.pin,
                    query=data.query,
                    mode=data.mode,
                    include_inferred=data.include_inferred,
                    generation=data.generation,
                    consent=data.consent,
                    candidate_k=data.candidate_k,
                    **bounds,
                )
            return {
                "snapshot": session.scope.snapshot,
                "release": release.release.version,
                **result,
            }

    @app.get("/api/reason")
    def reason(
        w: W, pin: str | None = None, activation: str | None = None, predicate: str | None = None
    ):
        with w.replay(pin) if pin else w.session(activation) as (session, _):
            return maintenance.reason(w, session, predicate)

    @app.get("/api/rules")
    def rule_packs(w: W):
        return rules.list_packs(w)

    @app.post("/api/rules", status_code=201)
    def publish_rules(data: PublishRules, w: W):
        return rules.publish(w, **data.model_dump())

    @app.post("/api/rules/{pack}/evaluate")
    def evaluate_rule_pack(
        pack: str,
        w: W,
        predicate: str | None = None,
        equality: Literal["on", "off"] = "off",
        pin: str | None = None,
    ):
        return rules.evaluate(w, pack, predicate=predicate, equality=equality == "on", pin=pin)

    @app.post("/api/induction/{source_id}", status_code=201)
    def induce(source_id: str, data: Induce, w: W):
        return maintenance.induce(w, source_id, **data.model_dump())

    @app.post("/api/induction/{handle}/release", status_code=201)
    def evolve(handle: str, data: Evolve, w: W):
        return maintenance.evolve(w, handle, version=data.version, decisions=data.decisions)

    @app.post("/api/identity/merge")
    def merge(data: Merge, w: W):
        return maintenance.decide_identity(w, **data.model_dump())

    @app.post("/api/identity/{record_id}/unmerge")
    def unmerge(record_id: str, data: Revise, w: W):
        return maintenance.undo_identity(w, record_id=record_id, **data.model_dump())

    @app.post("/api/supports/{relationship_id}/retract")
    def retract(relationship_id: str, data: Revise, w: W):
        return maintenance.retract_support(w, relationship_id, **data.model_dump())


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Run the loopback-only KG Onto Studio")
    parser.add_argument(
        "--data", type=Path, default=Path(os.getenv("KG_ONTO_STUDIO_DATA", ".workspace"))
    )
    parser.add_argument("--port", type=int, default=8776)
    args = parser.parse_args()
    uvicorn.run(create_app(args.data.resolve()), host="127.0.0.1", port=args.port)
