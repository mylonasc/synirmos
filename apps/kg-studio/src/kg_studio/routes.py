"""HTTP routes for the studio, grouped by resource.

Routes receive the shared :class:`~kg_studio.store.StudioStore` through FastAPI's
application state, so the same app factory can be used by tests with an isolated
store. Every handler is synchronous except file upload; extraction work is
delegated to the store's bounded background executor.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated, Any

from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.responses import PlainTextResponse, Response

from .config import (
    APP_NAME,
    APP_VERSION,
    MAX_CHUNKS,
    MAX_TEXT_CHARS,
    MAX_UPLOAD_BYTES,
    MEDIA_TYPE_BY_SUFFIX,
    OLLAMA_DEFAULT_BASE_URL,
    SUPPORTED_MEDIA_TYPES,
)
from .documents import (
    StudioDocument,
    add_mention_annotation,
    add_relation_annotation,
    annotation_to_dict,
    create_document,
    remove_annotation,
)
from .export import EXPORTERS
from .extractor_configs import (
    ExtractorConfigNotFound,
    ExtractorConfigStore,
    ProtectedConfig,
    probe,
)
from .models import (
    AddMentionRequest,
    AddRelationRequest,
    AnnotationRequest,
    CreateRunRequest,
    CreateTextRequest,
    ExtractorConfigCreate,
    ExtractorConfigUpdate,
    RemoveAnnotationRequest,
)
from .pipeline import DISCLAIMER, STUDIO_ANALYSIS
from .presets import DEFAULT_PRESET, SCHEMA_PRESETS
from .samples import SampleNotFound, list_samples, load_sample
from .store import (
    FAILED,
    SUCCEEDED,
    DocumentNotFound,
    RunNotFound,
    StudioStore,
)
from .strategies import catalog
from .strategies.ollama import list_models

logger = logging.getLogger("kg_studio")

MAX_UPLOAD_BYTES_READ = MAX_UPLOAD_BYTES + 1


def catalog_payload() -> dict[str, Any]:
    """Strategy metadata plus the live list of local Ollama models."""

    payload = catalog(ollama_base_url=OLLAMA_DEFAULT_BASE_URL)
    models, error = list_models(OLLAMA_DEFAULT_BASE_URL, timeout=2.0)
    payload["sources"] = {
        "ollama_models": {"values": models, "error": error},
    }
    return payload


def _require_document(store: StudioStore, document_id: str) -> StudioDocument:
    try:
        return store.get_document(document_id)
    except DocumentNotFound as exc:
        raise HTTPException(status_code=404, detail="document not found") from exc


def _require_run(store: StudioStore, run_id: str):
    try:
        return store.get_run(run_id)
    except RunNotFound as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc


def _annotation_payload(document: StudioDocument) -> dict[str, Any]:
    return {
        "document_id": document.id,
        "annotations": [annotation_to_dict(item) for item in document.annotations],
    }


def register_routes(
    app: FastAPI, store: StudioStore, extractor_configs: ExtractorConfigStore
) -> None:
    """Attach every API route to ``app``, closing over one store."""

    _register_metadata(app, store)
    _register_samples(app, store)
    _register_documents(app, store)
    _register_annotations(app, store)
    _register_runs(app, store)
    _register_extractor_configs(app, extractor_configs)


# -- metadata ---------------------------------------------------------------


def _register_metadata(app: FastAPI, store: StudioStore) -> None:
    del store

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "app": APP_NAME, "version": APP_VERSION}

    @app.get("/api/bootstrap")
    def bootstrap() -> dict[str, Any]:
        return {
            "app": {
                "name": APP_NAME,
                "version": APP_VERSION,
                "analysis": STUDIO_ANALYSIS,
                "disclaimer": DISCLAIMER,
            },
            "limits": {
                "max_text_chars": MAX_TEXT_CHARS,
                "max_upload_bytes": MAX_UPLOAD_BYTES,
                "max_chunks": MAX_CHUNKS,
                "supported_media_types": list(SUPPORTED_MEDIA_TYPES),
            },
            "catalog": catalog_payload(),
            "presets": SCHEMA_PRESETS,
            "default_preset": DEFAULT_PRESET["id"],
            "samples": list_samples(),
        }

    @app.get("/api/strategies")
    def strategies() -> dict[str, Any]:
        return catalog_payload()

    @app.get("/api/models")
    def models(base_url: str = Query(default=OLLAMA_DEFAULT_BASE_URL, max_length=300)):
        values, error = list_models(base_url, timeout=4.0)
        return {"source": "ollama_models", "values": values, "error": error}


# -- samples ----------------------------------------------------------------


def _register_samples(app: FastAPI, store: StudioStore) -> None:
    @app.get("/api/samples")
    def samples() -> dict[str, Any]:
        return {"samples": list_samples()}

    @app.get("/api/samples/{name}")
    def sample(name: str) -> dict[str, Any]:
        try:
            meta, text = load_sample(name)
        except SampleNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "name": meta.name,
            "title": meta.title,
            "description": meta.description,
            "preset_id": meta.preset_id,
            "media_type": meta.media_type,
            "text": text,
        }

    @app.post("/api/samples/{name}/documents", status_code=201)
    def open_sample(name: str) -> dict[str, Any]:
        try:
            meta, text = load_sample(name)
        except SampleNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        try:
            document = create_document(text, title=meta.title, media_type=meta.media_type)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.add_document(document)
        return document.detail()


# -- documents --------------------------------------------------------------


def _register_documents(app: FastAPI, store: StudioStore) -> None:
    @app.get("/api/documents")
    def documents() -> dict[str, Any]:
        return {"documents": store.list_documents()}

    @app.post("/api/documents/text", status_code=201)
    def create_from_text(body: CreateTextRequest) -> dict[str, Any]:
        try:
            document = create_document(body.text, title=body.title, media_type=body.media_type)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.add_document(document)
        return document.detail()

    @app.post("/api/documents/upload", status_code=201)
    async def upload_document(
        file: Annotated[UploadFile, File()],
        title: Annotated[str | None, Form()] = None,
    ) -> dict[str, Any]:
        data = await file.read(MAX_UPLOAD_BYTES_READ)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"file exceeds the {MAX_UPLOAD_BYTES} byte limit",
            )
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise HTTPException(
                status_code=415, detail="only UTF-8 text and Markdown files are supported"
            ) from exc
        filename = file.filename or "uploaded-document"
        suffix = Path(filename).suffix.casefold()
        media_type = MEDIA_TYPE_BY_SUFFIX.get(suffix)
        if media_type is None:
            content_type = (file.content_type or "").split(";")[0].strip()
            media_type = content_type if content_type in SUPPORTED_MEDIA_TYPES else "text/plain"
        document_title = (title or Path(filename).stem or "Uploaded document").strip()
        try:
            document = create_document(text, title=document_title, media_type=media_type)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        store.add_document(document)
        return document.detail()

    @app.get("/api/documents/{document_id}")
    def document_detail(document_id: str) -> dict[str, Any]:
        return _require_document(store, document_id).detail()

    @app.delete("/api/documents/{document_id}")
    def delete_document(document_id: str) -> dict[str, Any]:
        if not store.remove_document(document_id):
            raise HTTPException(status_code=404, detail="document not found")
        return {"removed": True, "document_id": document_id}


# -- annotations ------------------------------------------------------------


def _register_annotations(app: FastAPI, store: StudioStore) -> None:
    @app.post("/api/documents/{document_id}/annotations", status_code=201)
    def create_annotation(document_id: str, body: AnnotationRequest) -> dict[str, Any]:
        document = _require_document(store, document_id)
        annotation = None
        try:
            if isinstance(body, AddMentionRequest):
                annotation = add_mention_annotation(
                    document,
                    name=body.name,
                    class_id=body.class_id,
                    char_start=body.start,
                    char_end=body.end,
                )
            elif isinstance(body, AddRelationRequest):
                annotation = add_relation_annotation(
                    document,
                    subject_id=body.subject_id,
                    object_id=body.object_id,
                    predicate_id=body.predicate_id,
                    quote=body.quote,
                )
            elif isinstance(body, RemoveAnnotationRequest):
                removed = remove_annotation(document, body.annotation_id)
                if not removed:
                    raise HTTPException(status_code=404, detail="annotation not found")
            else:  # pragma: no cover - the discriminated union is exhaustive
                raise HTTPException(status_code=400, detail="unsupported annotation action")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        payload = _annotation_payload(document)
        payload["annotation"] = (
            {
                "id": annotation.id,
                "action": annotation.action,
                "created_at": annotation.created_at,
                **annotation.payload,
            }
            if annotation is not None
            else None
        )
        return payload

    @app.delete("/api/documents/{document_id}/annotations/{annotation_id}")
    def delete_annotation(document_id: str, annotation_id: str) -> dict[str, Any]:
        document = _require_document(store, document_id)
        if not remove_annotation(document, annotation_id):
            raise HTTPException(status_code=404, detail="annotation not found")
        return _annotation_payload(document)


# -- runs -------------------------------------------------------------------


def _register_runs(app: FastAPI, store: StudioStore) -> None:
    @app.post("/api/runs", status_code=202)
    def create_run(body: CreateRunRequest) -> dict[str, Any]:
        document = _require_document(store, body.document_id)
        record = store.submit_run(document, body.config)
        return record.summary()

    @app.get("/api/documents/{document_id}/runs")
    def document_runs(document_id: str) -> dict[str, Any]:
        _require_document(store, document_id)
        return {"runs": store.list_runs(document_id)}

    @app.get("/api/runs/{run_id}")
    def run_status(
        run_id: str,
        include_result: bool = Query(default=False),
    ) -> dict[str, Any]:
        record = _require_run(store, run_id)
        return record.summary(include_result=include_result and record.status == SUCCEEDED)

    @app.get("/api/runs/{run_id}/result")
    def run_result(run_id: str) -> dict[str, Any]:
        record = _require_run(store, run_id)
        if record.status == FAILED:
            raise HTTPException(
                status_code=409,
                detail={"message": record.error, "hint": record.hint},
            )
        if record.status != SUCCEEDED or record.result is None:
            raise HTTPException(status_code=409, detail="run has not finished")
        return record.result

    @app.get("/api/runs/{run_id}/export")
    def export_run(run_id: str, format: str = Query(default="json")) -> Response:
        exporter = EXPORTERS.get(format.casefold())
        if exporter is None:
            raise HTTPException(
                status_code=400,
                detail=f"unknown export format {format!r}; use json, markdown or csv",
            )
        record = _require_run(store, run_id)
        if record.status != SUCCEEDED or record.result is None:
            raise HTTPException(status_code=409, detail="run has not finished")
        render, media_type, extension = exporter
        body = render(record.result)
        filename = f"{run_id}.{extension}"
        headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
        if format.casefold() == "json":
            return Response(content=_encode(body), media_type=media_type, headers=headers)
        return PlainTextResponse(content=body, media_type=media_type, headers=headers)


def _register_extractor_configs(app: FastAPI, configs: ExtractorConfigStore) -> None:
    @app.get("/api/extractor-configs")
    def list_extractor_configs() -> dict[str, Any]:
        return {"configs": configs.list_configs()}

    @app.post("/api/extractor-configs", status_code=201)
    def create_extractor_config(body: ExtractorConfigCreate) -> dict[str, Any]:
        try:
            return configs.create(name=body.name, strategy=body.strategy, config=body.config)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/extractor-configs/{config_id}")
    def get_extractor_config(config_id: str) -> dict[str, Any]:
        try:
            return configs.get(config_id)
        except ExtractorConfigNotFound as exc:
            raise HTTPException(status_code=404, detail="extractor config not found") from exc

    @app.patch("/api/extractor-configs/{config_id}")
    def update_extractor_config(config_id: str, body: ExtractorConfigUpdate) -> dict[str, Any]:
        try:
            return configs.update(
                config_id, name=body.name, strategy=body.strategy, config=body.config
            )
        except ExtractorConfigNotFound as exc:
            raise HTTPException(status_code=404, detail="extractor config not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete("/api/extractor-configs/{config_id}", status_code=204)
    def delete_extractor_config(config_id: str) -> Response:
        try:
            configs.delete(config_id)
        except ExtractorConfigNotFound as exc:
            raise HTTPException(status_code=404, detail="extractor config not found") from exc
        except ProtectedConfig as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return Response(status_code=204)

    @app.post("/api/extractor-configs/{config_id}/reset")
    def reset_extractor_config(config_id: str) -> dict[str, Any]:
        try:
            return configs.reset(config_id)
        except ExtractorConfigNotFound as exc:
            raise HTTPException(status_code=404, detail="extractor config not found") from exc
        except ProtectedConfig as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/extractor-configs/{config_id}/test")
    def test_extractor_config(config_id: str) -> dict[str, Any]:
        """Probe the configured backend; may download a model on first use."""

        try:
            record = configs.get(config_id)
        except ExtractorConfigNotFound as exc:
            raise HTTPException(status_code=404, detail="extractor config not found") from exc
        return probe(record)


def _encode(body: str) -> bytes:
    return body.encode("utf-8")


__all__ = ["catalog_payload", "register_routes"]
