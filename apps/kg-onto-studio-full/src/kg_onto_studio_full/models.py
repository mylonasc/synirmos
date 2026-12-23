"""Explicit workspace model settings; the app never probes a server at startup."""

from importlib.util import find_spec
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from synirmos.extraction.gliner_relex import DEFAULT_RELEX_MODEL_ID
from synirmos.integrations.llm_providers import ollama
from synirmos.integrations.llm_providers.ontology_induction import induction_chat_backend
from synirmos.processing.ontology.gliner import gliner_for_release, relex_for_release

from .workspace import Missing

ChatTag = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9_./:-]{0,120}$")
]
Checkpoint = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,59}/[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$"),
]


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Windows(Options):
    long_above_chars: int = Field(6000, ge=1, le=24000, title="Long-text threshold (characters)")
    long_chunk_words: int = Field(384, ge=1, le=1024, title="Window size (words)")
    long_chunk_overlap: int = Field(64, ge=0, le=1023, title="Window overlap (words)")
    max_relation_evidence_chars: int = Field(
        400, ge=1, le=24000, title="Maximum relation evidence (characters)"
    )
    compile_model: bool = Field(False, title="Compile model on CPU")

    @model_validator(mode="after")
    def check_overlap(self):
        if self.long_chunk_overlap >= self.long_chunk_words:
            raise ValueError("Window overlap must be smaller than the window size")
        return self


class GlinerOptions(Windows):
    word_splitter: Literal["whitespace", "char"] = Field("whitespace", title="Word splitter")


Probability = Annotated[float, Field(ge=0, le=1)]


class RelexOptions(Windows):
    model_id: Checkpoint = Field(DEFAULT_RELEX_MODEL_ID, title="Relex checkpoint")
    threshold: Probability = Field(0.3, title="Entity threshold")
    relation_threshold: Probability | None = Field(
        None, title="Relation threshold", description="Blank uses the entity threshold."
    )
    adjacency_threshold: Probability | None = Field(
        None, title="Adjacency threshold", description="Blank uses the entity threshold."
    )


class ChatOptions(Options):
    temperature: float = Field(0, ge=0, le=2)
    top_p: Probability | None = None
    top_k: int | None = Field(None, ge=0, le=100)
    seed: int | None = Field(None, ge=0, le=2**31 - 1)
    num_ctx: int = Field(8192, ge=1024, le=32768, title="Context window (tokens)")
    num_predict: int = Field(1800, ge=64, le=4096, title="Maximum output tokens per response")
    timeout: int = Field(90, ge=5, le=180, title="Request timeout (seconds)")


class JereOptions(Options):
    max_context_chars: int = Field(4000, ge=1, le=24000, title="Maximum passage (characters)")
    max_observation_chars: int = Field(
        2000, ge=1, le=8000, title="Maximum tool observation (characters)"
    )
    max_tool_steps: int = Field(3, ge=0, le=6, title="Tool steps (accepted result)")
    max_attempts: int = Field(1, ge=1, le=3, title="Proposal attempts")


class CandidateOptions(Options):
    max_entities: int = Field(32, ge=0, le=32)
    max_relations: int = Field(48, ge=0, le=48)
    max_evidence_spans: int = Field(112, ge=0, le=112)
    max_input_tokens: int = Field(16000, ge=1, le=16000, title="GLiNER input token estimate limit")


class Settings(Options):
    gliner_checkpoint: Checkpoint = "fastino/gliner2.5-small-v1"
    gliner_threshold: Probability = 0.3
    gliner: GlinerOptions = Field(default_factory=GlinerOptions)
    relex: RelexOptions = Field(default_factory=RelexOptions)
    ollama_port: int = Field(default=11434, ge=1024, le=65535)
    ollama_model: ChatTag = ""
    ollama: ChatOptions = Field(default_factory=ChatOptions)
    jere: JereOptions = Field(default_factory=JereOptions)
    candidates: CandidateOptions = Field(default_factory=CandidateOptions)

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
        "gliner-relex": find_spec("gliner") is not None,
        "ollama": find_spec("langchain_ollama") is not None,
    }


def configuration_schema() -> dict:
    schema = Settings.model_json_schema()
    return {
        key: schema["$defs"][item["$ref"].split("/")[-1]]["properties"]
        for key, item in schema["properties"].items()
        if "$ref" in item
    }


def local_gliner(settings: Settings, release, engine):
    if not capabilities()[engine]:
        raise ValueError(f"This extractor requires the {engine} extra: uv sync --extra {engine}")
    if engine == "gliner-relex":
        return relex_for_release(release, device="cpu", **settings.relex.model_dump())
    return gliner_for_release(
        release,
        model_id=settings.gliner_checkpoint,
        threshold=settings.gliner_threshold,
        device="cpu",
        **settings.gliner.model_dump(),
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
    options = settings.ollama.model_dump(exclude_none=True)
    timeout = options.pop("timeout")
    return selected, ollama.build_chat_model(
        selected.name,
        base_url=settings.ollama_url,
        num_gpu=0,
        keep_alive=0,
        client_kwargs={"timeout": timeout, "trust_env": False, "follow_redirects": False},
        **options,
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
