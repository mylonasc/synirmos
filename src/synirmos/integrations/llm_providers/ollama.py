"""Ollama LLM provider implementation and explicit installed-model discovery.

This module implements :class:`OllamaProvider` on top of the neutral
:class:`~synirmos.integrations.llm_providers.base.LLMProvider` base class,
translating portable :class:`~synirmos.integrations.llm_providers.base.ChatModelConfig`
and :class:`~synirmos.integrations.llm_providers.base.EmbeddingModelConfig`
settings into lazy ``langchain-ollama`` chat and embedding models.

Explicit catalog discovery (:func:`list_installed_models` and
:func:`get_installed_model`) queries ``GET /api/tags`` only when called and
never pulls, loads, or invokes a model implicitly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Final, Literal, cast

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .base import (
    ChatModelConfig,
    EmbeddingModelConfig,
    LLMProvider,
    ModelDescriptor,
    ProviderCapability,
    ProviderConfig,
    ProviderConfigurationError,
)

if TYPE_CHECKING:
    from langchain_ollama import ChatOllama, OllamaEmbeddings

__all__ = [
    "DEFAULT_BASE_URL",
    "InstalledModel",
    "OllamaProvider",
    "OllamaProviderConfig",
    "build_chat_model",
    "build_embedding_model",
    "get_installed_model",
    "list_installed_models",
]

DEFAULT_BASE_URL: Final[str] = "http://127.0.0.1:11434"
_DEFAULT_DISCOVERY_TIMEOUT: Final[float] = 10.0


class InstalledModel(BaseModel):
    """Metadata advertised by an Ollama server, without credentials or handles.

    Attributes:
        name: Full Ollama tag reported by ``/api/tags`` (for example,
            ``"qwen3-embedding:latest"``).
        digest: Observed SHA-256 content digest of the installed manifest.
        capabilities: Optional tuple of advertised capabilities reported by the
            server, or ``None`` when the server omits capability metadata.
    """

    model_config = ConfigDict(frozen=True)

    name: Annotated[str, Field(min_length=1)]
    digest: Annotated[str, Field(pattern=r"^(sha256:)?[0-9a-f]{64}$")]
    capabilities: tuple[str, ...] | None = None


class _ModelCatalog(BaseModel):
    """Internal response envelope for Ollama's ``/api/tags`` endpoint."""

    models: tuple[InstalledModel, ...]


def list_installed_models(
    *,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = _DEFAULT_DISCOVERY_TIMEOUT,
) -> tuple[InstalledModel, ...]:
    """Read an Ollama server's installed model catalog without loading models.

    Args:
        base_url: Base HTTP(S) URL of the Ollama server.
        timeout: Request timeout in seconds.

    Returns:
        A tuple of :class:`InstalledModel` records reported by ``/api/tags``.

    Raises:
        httpx.HTTPError: If the server cannot be reached or returns an error
            HTTP status.
        pydantic.ValidationError: If the server response does not conform to
            the expected catalog schema (for example, missing a valid digest).
    """
    response = httpx.get(f"{base_url.rstrip('/')}/api/tags", timeout=timeout)
    response.raise_for_status()
    return _ModelCatalog.model_validate_json(response.content).models


def get_installed_model(
    model: str,
    *,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = _DEFAULT_DISCOVERY_TIMEOUT,
    require_capability: str | None = None,
) -> InstalledModel:
    """Resolve an Ollama tag to its observed digest and check capability metadata.

    Some Ollama versions omit ``capabilities`` from ``/api/tags``. In that case
    capability support is treated as unknown and the model endpoint decides
    whether the operation can run. The returned digest reflects this lookup and
    is not a guarantee that the mutable tag cannot move later.

    Args:
        model: Ollama model name or tag (untagged names default to ``:latest``).
        base_url: Base HTTP(S) URL of the Ollama server.
        timeout: Request timeout in seconds.
        require_capability: Optional capability name (for example,
            ``"embedding"`` or ``"tools"``) that must be advertised when
            capability metadata is present.

    Returns:
        The matching :class:`InstalledModel` entry.

    Raises:
        ValueError: If the model is not installed or explicitly omits
            ``require_capability`` from its advertised capabilities.
        httpx.HTTPError: If the Ollama catalog request fails.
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


class OllamaProviderConfig(ProviderConfig):
    """Typed configuration for :class:`OllamaProvider`.

    Attributes:
        provider: Fixed discriminator literal ``"ollama"``.
        base_url: Optional Ollama server HTTP(S) URL. When ``None``, LangChain
            uses its default resolution and explicit catalog discovery uses
            :data:`DEFAULT_BASE_URL`.
        timeout: Optional default HTTP request timeout in seconds forwarded
            into ``client_kwargs["timeout"]`` and catalog discovery.
        default_headers: Optional HTTP headers merged into
            ``client_kwargs["headers"]`` when non-empty.
        num_gpu: Optional GPU layer count (for example, ``0`` to pin CPU-only
            execution). Participates in deterministic option fingerprints.
        num_ctx: Optional default context window size in tokens. Participates
            in deterministic option fingerprints.
        keep_alive: Optional model residency duration passed to Ollama (for
            example, ``0`` or ``60`` or ``"5m"``). Excluded from fingerprints.
        client_kwargs: Optional extra keyword arguments passed to the underlying
            ``ollama`` HTTP client (for example, ``trust_env=False``). Excluded
            from fingerprints.
    """

    provider: Literal["ollama"] = "ollama"
    num_gpu: int | None = Field(default=None, ge=0)
    num_ctx: int | None = Field(default=None, ge=1)
    keep_alive: int | str | None = None
    client_kwargs: dict[str, Any] = Field(default_factory=dict)

    @property
    def effective_base_url(self) -> str:
        """Return the configured ``base_url`` or :data:`DEFAULT_BASE_URL`."""
        return self.base_url or DEFAULT_BASE_URL

    def public_options(self) -> dict[str, Any]:
        """Return deterministic, model-affecting Ollama options for fingerprinting.

        Returns:
            A dictionary containing configured ``num_gpu`` and/or ``num_ctx``
            values, omitting transport and lifecycle settings.
        """
        options: dict[str, Any] = {}
        if self.num_gpu is not None:
            options["num_gpu"] = self.num_gpu
        if self.num_ctx is not None:
            options["num_ctx"] = self.num_ctx
        return options


class OllamaProvider(LLMProvider[OllamaProviderConfig]):
    """Concrete :class:`LLMProvider` backed by ``langchain-ollama``.

    Constructs :class:`langchain_ollama.ChatOllama` and
    :class:`langchain_ollama.OllamaEmbeddings` lazily without invoking the
    server. Supports explicit catalog discovery via :meth:`resolve_model` and
    :meth:`list_installed_models`.
    """

    provider_name: ClassVar[str] = "ollama"
    config_type: ClassVar[type[ProviderConfig]] = OllamaProviderConfig
    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset(
        {"chat", "embeddings", "tools", "json_mode", "discovery"}
    )
    dependency_module: ClassVar[str] = "langchain_ollama"
    dependency_package: ClassVar[str] = "langchain-ollama"
    install_extra: ClassVar[str] = "ollama"

    def _merged_client_kwargs(
        self,
        *,
        timeout: float | None,
        extra_client_kwargs: Any,
    ) -> dict[str, Any]:
        """Merge provider and per-model HTTP client kwargs without mutating inputs.

        Args:
            timeout: Per-model timeout override in seconds, if specified.
            extra_client_kwargs: Optional ``client_kwargs`` mapping from
                ``extra_options``.

        Returns:
            A fresh dictionary of Ollama client keyword arguments.
        """
        merged: dict[str, Any] = dict(self._config.client_kwargs)
        effective_timeout = timeout if timeout is not None else self._config.timeout
        if effective_timeout is not None and "timeout" not in merged:
            merged["timeout"] = effective_timeout
        if self._config.default_headers:
            existing_headers = merged.get("headers")
            headers = dict(existing_headers) if isinstance(existing_headers, dict) else {}
            merged["headers"] = {**self._config.default_headers, **headers}
        if isinstance(extra_client_kwargs, dict):
            merged.update(extra_client_kwargs)
        return merged

    def _build_chat_kwargs(self, config: ChatModelConfig) -> dict[str, Any]:
        """Translate portable :class:`ChatModelConfig` into ``ChatOllama`` kwargs.

        Args:
            config: Validated chat model configuration.

        Returns:
            Keyword arguments ready for ``ChatOllama(...)``.
        """
        kwargs: dict[str, Any] = {"model": config.model}
        if self._config.base_url is not None:
            kwargs["base_url"] = self._config.base_url
        if config.temperature is not None:
            kwargs["temperature"] = config.temperature
        if config.max_tokens is not None:
            kwargs["num_predict"] = config.max_tokens
        if config.top_p is not None:
            kwargs["top_p"] = config.top_p
        if config.seed is not None:
            kwargs["seed"] = config.seed
        if config.json_mode:
            kwargs["format"] = "json"
        if self._config.num_gpu is not None:
            kwargs["num_gpu"] = self._config.num_gpu
        if self._config.num_ctx is not None:
            kwargs["num_ctx"] = self._config.num_ctx
        if self._config.keep_alive is not None:
            kwargs["keep_alive"] = self._config.keep_alive

        extra = dict(config.extra_options)
        extra_client_kwargs = extra.pop("client_kwargs", None)
        client_kwargs = self._merged_client_kwargs(
            timeout=config.timeout,
            extra_client_kwargs=extra_client_kwargs,
        )
        if client_kwargs:
            kwargs["client_kwargs"] = client_kwargs
        kwargs.update(extra)
        return kwargs

    def _build_embedding_kwargs(self, config: EmbeddingModelConfig) -> dict[str, Any]:
        """Translate portable :class:`EmbeddingModelConfig` into ``OllamaEmbeddings`` kwargs.

        Args:
            config: Validated embedding model configuration.

        Returns:
            Keyword arguments ready for ``OllamaEmbeddings(...)``.
        """
        kwargs: dict[str, Any] = {"model": config.model}
        if self._config.base_url is not None:
            kwargs["base_url"] = self._config.base_url
        if config.dimensions is not None:
            kwargs["dimensions"] = config.dimensions
        if self._config.num_gpu is not None:
            kwargs["num_gpu"] = self._config.num_gpu
        if self._config.num_ctx is not None:
            kwargs["num_ctx"] = self._config.num_ctx
        if self._config.keep_alive is not None:
            kwargs["keep_alive"] = self._config.keep_alive

        extra = dict(config.extra_options)
        extra_client_kwargs = extra.pop("client_kwargs", None)
        client_kwargs = self._merged_client_kwargs(
            timeout=config.timeout,
            extra_client_kwargs=extra_client_kwargs,
        )
        if client_kwargs:
            kwargs["client_kwargs"] = client_kwargs
        kwargs.update(extra)
        return kwargs

    def _create_chat_model(self, config: ChatModelConfig) -> ChatOllama:
        """Lazily import and construct a :class:`langchain_ollama.ChatOllama`.

        Args:
            config: Validated chat model configuration.

        Returns:
            A configured ``ChatOllama`` instance.

        Raises:
            ProviderDependencyError: If ``langchain-ollama`` is not installed.
        """
        try:
            from langchain_ollama import ChatOllama
        except ImportError as exc:
            raise self._missing_dependency_error() from exc
        return ChatOllama(**self._build_chat_kwargs(config))

    def _create_embedding_model(self, config: EmbeddingModelConfig) -> OllamaEmbeddings:
        """Lazily import and construct an :class:`langchain_ollama.OllamaEmbeddings`.

        Args:
            config: Validated embedding model configuration.

        Returns:
            A configured ``OllamaEmbeddings`` instance.

        Raises:
            ProviderDependencyError: If ``langchain-ollama`` is not installed.
        """
        try:
            from langchain_ollama import OllamaEmbeddings
        except ImportError as exc:
            raise self._missing_dependency_error() from exc
        return OllamaEmbeddings(**self._build_embedding_kwargs(config))

    def list_installed_models(
        self,
        *,
        timeout: float | None = None,
    ) -> tuple[InstalledModel, ...]:
        """List models currently installed on the configured Ollama server.

        Args:
            timeout: Optional HTTP timeout override in seconds. Defaults to
                ``self.config.timeout`` or ``10.0`` seconds.

        Returns:
            A tuple of :class:`InstalledModel` entries advertised by the server.
        """
        effective_timeout = (
            timeout
            if timeout is not None
            else (
                self._config.timeout
                if self._config.timeout is not None
                else _DEFAULT_DISCOVERY_TIMEOUT
            )
        )
        return list_installed_models(
            base_url=self._config.effective_base_url,
            timeout=effective_timeout,
        )

    def _list_models(
        self,
        *,
        timeout: float | None = None,
    ) -> tuple[ModelDescriptor, ...]:
        """Query ``GET /api/tags`` and return provider-agnostic :class:`ModelDescriptor`s.

        Args:
            timeout: Optional HTTP timeout override in seconds.

        Returns:
            A tuple of :class:`ModelDescriptor` records with observed digests.
        """
        return tuple(
            ModelDescriptor(
                provider=self.name,
                name=entry.name,
                revision=entry.digest,
                capabilities=entry.capabilities,
            )
            for entry in self.list_installed_models(timeout=timeout)
        )

    def resolve_model(
        self,
        model: str,
        *,
        require_capability: str | None = None,
    ) -> ModelDescriptor:
        """Resolve an Ollama tag against ``/api/tags`` to observe its SHA-256 digest.

        Args:
            model: Ollama model name or tag.
            require_capability: Optional capability name that must be advertised
                when the server includes capability metadata.

        Returns:
            A :class:`ModelDescriptor` whose ``revision`` is the observed
            installed digest.

        Raises:
            ProviderConfigurationError: If ``model`` is blank.
            ValueError: If the model is not installed or lacks the required
                capability.
            httpx.HTTPError: If the Ollama catalog endpoint cannot be reached.
        """
        cleaned = model.strip()
        if not cleaned:
            raise ProviderConfigurationError("model name must not be blank")
        effective_timeout = (
            self._config.timeout if self._config.timeout is not None else _DEFAULT_DISCOVERY_TIMEOUT
        )
        entry = get_installed_model(
            cleaned,
            base_url=self._config.effective_base_url,
            timeout=effective_timeout,
            require_capability=require_capability,
        )
        return ModelDescriptor(
            provider=self.name,
            name=entry.name,
            revision=entry.digest,
            capabilities=entry.capabilities,
        )


def build_chat_model(model: str, **options: Any) -> ChatOllama:
    """Forward chat configuration to ``ChatOllama`` via :class:`OllamaProvider`.

    Args:
        model: Ollama model name or tag.
        **options: Additional keyword arguments forwarded to ``ChatOllama``.

    Returns:
        A configured ``ChatOllama`` instance without invoking the server.

    Raises:
        ProviderDependencyError: If ``langchain-ollama`` is not installed.
    """
    return cast("ChatOllama", OllamaProvider().build_chat_model(model, **options))


def build_embedding_model(model: str, **options: Any) -> OllamaEmbeddings:
    """Forward embedding configuration to ``OllamaEmbeddings`` via :class:`OllamaProvider`.

    Args:
        model: Ollama embedding model name or tag.
        **options: Additional keyword arguments forwarded to
            ``OllamaEmbeddings``.

    Returns:
        A configured ``OllamaEmbeddings`` instance without embedding text.

    Raises:
        ProviderDependencyError: If ``langchain-ollama`` is not installed.
    """
    return cast("OllamaEmbeddings", OllamaProvider().build_embedding_model(model, **options))
