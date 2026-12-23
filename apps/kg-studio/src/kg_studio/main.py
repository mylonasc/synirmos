"""Application composition for the KG Studio review UI.

This module only wires configuration, middleware, routes and static assets. The
HTTP handlers live in :mod:`kg_studio.routes`, the run orchestration in
:mod:`kg_studio.pipeline`, and the strategy adapters in
:mod:`kg_studio.strategies`.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from .config import APP_NAME, APP_VERSION
from .extractor_configs import ExtractorConfigStore
from .pipeline import DISCLAIMER
from .routes import register_routes
from .store import StudioStore

logger = logging.getLogger("kg_studio")

FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"

_MISSING_FRONTEND = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>KG Studio</title>
  <style>
    body {{ font-family: system-ui, sans-serif; max-width: 42rem; margin: 4rem auto;
           padding: 0 1.5rem; line-height: 1.6; color: #1f2933; }}
    code, pre {{ background: #f1f5f9; border-radius: 6px; padding: 0.15rem 0.35rem; }}
    pre {{ padding: 1rem; overflow-x: auto; }}
  </style>
</head>
<body>
  <h1>KG Studio backend is running</h1>
  <p>The React frontend has not been built yet. From
     <code>apps/kg-studio/frontend</code> run:</p>
  <pre>npm install &amp;&amp; npm run build</pre>
  <p>Then reload this page. The API documentation is available at
     <a href="/docs">/docs</a>.</p>
</body>
</html>
"""


def create_app(
    *,
    store: StudioStore | None = None,
    frontend_dist: Path | None = None,
    extractor_configs: ExtractorConfigStore | None = None,
) -> FastAPI:
    """Build the FastAPI app; tests may inject an isolated store and dist path."""

    owned_store = store is None
    studio_store = store or StudioStore()
    config_store = extractor_configs or ExtractorConfigStore()
    dist = frontend_dist if frontend_dist is not None else FRONTEND_DIST

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            if owned_store:
                studio_store.shutdown()

    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description=DISCLAIMER,
        lifespan=lifespan,
    )
    app.state.store = studio_store
    app.state.extractor_configs = config_store
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_routes(app, studio_store, config_store)

    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
    else:

        @app.get("/", response_class=HTMLResponse)
        def frontend_missing() -> str:
            return _MISSING_FRONTEND

    return app


app = create_app()


def main() -> None:
    import uvicorn

    uvicorn.run("kg_studio.main:app", host="127.0.0.1", port=8765, reload=False)


__all__ = ["app", "create_app", "main"]
