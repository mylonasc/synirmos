"""Lazy Ollama model factories and explicit installed-model discovery."""

from typing import TYPE_CHECKING, Annotated, Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from langchain_ollama import ChatOllama, OllamaEmbeddings

_MISSING = "langchain-ollama is not installed; install synirmos[ollama]"
DEFAULT_BASE_URL = "http://127.0.0.1:11434"


class InstalledModel(BaseModel):
    """Metadata advertised by an Ollama server, without credentials or handles."""

    model_config = ConfigDict(frozen=True)
    name: Annotated[str, Field(min_length=1)]
    digest: Annotated[str, Field(pattern=r"^(sha256:)?[0-9a-f]{64}$")]
    capabilities: tuple[str, ...] | None = None


class _ModelCatalog(BaseModel):
    models: tuple[InstalledModel, ...]


def list_installed_models(
    *, base_url: str = DEFAULT_BASE_URL, timeout: float = 10
) -> tuple[InstalledModel, ...]:
    """Read the server's installed catalog; never pull or load a model."""
    response = httpx.get(f"{base_url.rstrip('/')}/api/tags", timeout=timeout)
    response.raise_for_status()
    return _ModelCatalog.model_validate_json(response.content).models


def get_installed_model(
    model: str,
    *,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = 10,
    require_capability: str | None = None,
) -> InstalledModel:
    """Resolve a tag to its observed digest and check capability when advertised.

    Some Ollama versions omit capabilities from the catalog. In that case
    capability is unknown, and the model endpoint decides whether it can run.
    The digest describes this lookup, not a guarantee that the tag cannot move.
    """
    name = model if ":" in model.rsplit("/", 1)[-1] else f"{model}:latest"
    entry = next(
        (
            entry
            for entry in list_installed_models(base_url=base_url, timeout=timeout)
            if entry.name == name
        ),
        None,
    )
    if entry is None:
        raise ValueError(f"Ollama model {name!r} is not installed; use ollama list or ollama pull")
    if (
        require_capability is not None
        and entry.capabilities is not None
        and require_capability not in entry.capabilities
    ):
        raise ValueError(f"Ollama model {name!r} does not advertise {require_capability!r} support")
    return entry


def build_chat_model(model: str, **options: Any) -> "ChatOllama":
    """Forward chat configuration to LangChain without invoking the model."""
    try:
        from langchain_ollama import ChatOllama
    except ImportError as exc:
        raise ImportError(_MISSING) from exc
    return ChatOllama(model=model, **options)


def build_embedding_model(model: str, **options: Any) -> "OllamaEmbeddings":
    """Forward embedding configuration to LangChain without embedding text."""
    try:
        from langchain_ollama import OllamaEmbeddings
    except ImportError as exc:
        raise ImportError(_MISSING) from exc
    return OllamaEmbeddings(model=model, **options)
