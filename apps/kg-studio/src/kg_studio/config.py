"""Studio constants and runtime limits."""

from __future__ import annotations

import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

APP_NAME = "kg-studio"
try:
    APP_VERSION = version(APP_NAME)
except PackageNotFoundError:
    APP_VERSION = "0.1.0"

#: Uploads stay well below the library's 2 MiB default so the browser can render
#: the annotated source without virtualisation.
MAX_UPLOAD_BYTES = 512 * 1024
MAX_TEXT_CHARS = MAX_UPLOAD_BYTES
MAX_CHUNKS = 120
MAX_DOCUMENTS = 40
MAX_RUNS = 30
RUN_TTL_SECONDS = 24 * 60 * 60

SUPPORTED_MEDIA_TYPES = ("text/plain", "text/markdown")
MEDIA_TYPE_BY_SUFFIX = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".mdown": "text/markdown",
    ".txt": "text/plain",
    ".text": "text/plain",
}

DATA_DIR = Path(os.environ.get("KG_STUDIO_DATA", Path(__file__).resolve().parent / ".data"))
SAMPLES_DIR = Path(__file__).resolve().parent.parent.parent / "samples"

OLLAMA_DEFAULT_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
