"""Explicit workspace model settings; the app never probes a server at startup."""

from importlib.util import find_spec
from typing import Annotated

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from synirmos.integrations.llm_providers import ollama
from synirmos.integrations.llm_providers.ontology_induction import induction_chat_backend
from synirmos.processing.ontology.gliner import gliner_for_release

from .workspace import Missing

ChatTag = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9_./:-]{0,120}$")
]
Checkpoint = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,59}/[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$"),
]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gliner_checkpoint: Checkpoint = "fastino/gliner2.5-small-v1"
    gliner_threshold: float = Field(default=0.3, ge=0.01, le=1)
    ollama_port: int = Field(default=11434, ge=1024, le=65535)
    ollama_model: ChatTag = ""

    @property
    def ollama_url(self) -> str:
        return f"http://127.0.0.1:{self.ollama_port}"


def get(w) -> Settings:
    try:
        return Settings.model_validate(w.get("settings", "models"))
    except Missing:
        return Settings()


def capabilities() -> dict:
    return {
        "gliner": find_spec("gliner2") is not None,
        "ollama": find_spec("langchain_ollama") is not None,
    }


def local_gliner(settings: Settings, release):
    if not capabilities()["gliner"]:
        raise ValueError("GLiNER requires the gliner extra: uv sync --extra gliner")
    return gliner_for_release(
        release,
        model_id=settings.gliner_checkpoint,
        threshold=settings.gliner_threshold,
        device="cpu",
    )


def installed_models(settings: Settings) -> tuple[ollama.InstalledModel, ...]:
    # No proxies, redirects, credential injection or remote endpoints for source data.
    try:
        with httpx.Client(timeout=4, trust_env=False, follow_redirects=False) as client:
            response = client.get(f"{settings.ollama_url}/api/tags")
            response.raise_for_status()
            data = response.json()
            return tuple(ollama.InstalledModel.model_validate(row) for row in data["models"])
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        raise ValueError(
            f"Could not read the local Ollama catalog at {settings.ollama_url}"
        ) from exc


def select_model(settings: Settings, tag: str, *, capability: str) -> ollama.InstalledModel:
    if not tag:
        raise ValueError("Select an installed Ollama model in Model settings first")
    if "cloud" in tag.casefold() or ".." in tag:
        raise ValueError(
            "Only local model tags are supported; use an Ollama server with cloud disabled"
        )
    name = tag if ":" in tag.rsplit("/", 1)[-1] else f"{tag}:latest"
    selected = next((model for model in installed_models(settings) if model.name == name), None)
    if selected is None:
        raise ValueError(f"Ollama model {name!r} is not installed on the selected server")
    if selected.capabilities is not None and capability not in selected.capabilities:
        raise ValueError(f"Ollama model {name!r} does not advertise {capability!r}")
    return selected


def chat(settings: Settings, *, induction: bool = False):
    if not capabilities()["ollama"]:
        raise ValueError("Live JERE and induction require the ollama extra: uv sync --extra ollama")
    selected = select_model(
        settings, settings.ollama_model, capability="completion" if induction else "tools"
    )
    return selected, ollama.build_chat_model(
        selected.name,
        base_url=settings.ollama_url,
        num_gpu=0,
        temperature=0,
        num_ctx=8192,
        num_predict=1800,
        keep_alive=0,
        client_kwargs={"timeout": 90, "trust_env": False, "follow_redirects": False},
        **({"format": "json"} if induction else {}),
    )


def induction(settings: Settings):
    selected, model = chat(settings, induction=True)
    from ollama import ResponseError

    backend = induction_chat_backend(model)

    def request(payload: str, max_bytes: int) -> bytes:
        try:
            return backend(payload, max_bytes)
        except (httpx.HTTPError, ResponseError, ConnectionError) as exc:
            raise ValueError(
                "Local Ollama request failed; check the server and selected model"
            ) from exc

    return selected, request
