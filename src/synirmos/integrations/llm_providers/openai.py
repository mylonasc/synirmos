"""OpenAI LLM provider implementation on top of ``langchain-openai``.

This module implements :class:`OpenAIProvider` and :class:`OpenAIProviderConfig`
so OpenAI chat and embedding models are fully interchangeable with
:class:`~synirmos.integrations.llm_providers.ollama.OllamaProvider` behind the
:class:`~synirmos.integrations.llm_providers.base.LLMProvider` abstraction.

Credentials (``api_key``) are stored using :class:`pydantic.SecretStr` and are
never exposed in string representations or deterministic option fingerprints.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, ClassVar, Final, Literal, cast
from urllib.parse import urlparse

import httpx
from pydantic import Field, SecretStr

from .base import (
    ChatModelConfig,
    EmbeddingModelConfig,
    LLMProvider,
    LLMProviderError,
    ModelDescriptor,
    ProviderCapability,
    ProviderConfig,
)

if TYPE_CHECKING:
    from langchain_openai import ChatOpenAI, OpenAIEmbeddings

__all__ = [
    "DEFAULT_BASE_URL",
    "OpenAIProvider",
    "OpenAIProviderConfig",
    "build_chat_model",
    "build_embedding_model",
    "list_available_models",
]

DEFAULT_BASE_URL: Final[str] = "https://api.openai.com/v1"
_DEFAULT_DISCOVERY_TIMEOUT: Final[float] = 10.0
_LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_loopback_url(url: str) -> bool:
    """Return ``True`` when ``url`` targets a local loopback host."""
    host = (urlparse(url).hostname or "").lower()
    return host in _LOOPBACK_HOSTS


def _extract_model_ids(payload: Any) -> tuple[str, ...]:
    """Parse model identifiers from OpenAI and OpenAI-compatible catalog payloads.

    Supports the standard OpenAI ``{"object": "list", "data": [{"id": ...}]}``
    format as well as common gateway variants (``{"models": [...]}`` or a top-
    level JSON array).

    Args:
        payload: Decoded JSON response payload from ``GET /models``.

    Returns:
        Sorted tuple of unique, non-blank model identifiers.

    Raises:
        LLMProviderError: If ``payload`` does not match any supported model
            catalog structure.
    """
    rows: Any
    if isinstance(payload, Mapping):
        if isinstance(payload.get("data"), list):
            rows = payload["data"]
        elif isinstance(payload.get("models"), list):
            rows = payload["models"]
        else:
            raise LLMProviderError("OpenAI-compatible /models response has no 'data' list")
    elif isinstance(payload, list):
        rows = payload
    else:
        raise LLMProviderError("OpenAI-compatible /models response must be a JSON object or list")

    ids: set[str] = set()
    for item in rows:
        if isinstance(item, str) and item.strip():
            ids.add(item.strip())
        elif isinstance(item, Mapping):
            raw_id = item.get("id") or item.get("name")
            if isinstance(raw_id, str) and raw_id.strip():
                ids.add(raw_id.strip())
    return tuple(sorted(ids))


def list_available_models(
    *,
    base_url: str = DEFAULT_BASE_URL,
    api_key: str | None = None,
    organization: str | None = None,
    default_headers: Mapping[str, str] | None = None,
    timeout: float = _DEFAULT_DISCOVERY_TIMEOUT,
) -> tuple[ModelDescriptor, ...]:
    """Query an OpenAI or OpenAI-compatible ``GET /models`` endpoint.

    Never invokes chat or embedding inference. When ``api_key`` is omitted,
    falls back to the ``OPENAI_API_KEY`` environment variable if present.

    Args:
        base_url: Base HTTP(S) URL of the OpenAI-compatible API (typically
            ending in ``/v1``).
        api_key: Optional Bearer API key.
        organization: Optional ``OpenAI-Organization`` header value.
        default_headers: Optional additional HTTP headers to include.
        timeout: Request timeout in seconds.

    Returns:
        Sorted tuple of :class:`ModelDescriptor` records advertised by the
        endpoint.

    Raises:
        httpx.HTTPError: If the endpoint cannot be reached or returns an error
            HTTP status (for example, ``401 Unauthorized``).
        LLMProviderError: If the server returns malformed JSON or an
            unrecognized catalog schema.
    """
    url = base_url.rstrip("/")
    headers: dict[str, str] = dict(default_headers) if default_headers else {}
    resolved_key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY")
    if resolved_key:
        headers.setdefault("Authorization", f"Bearer {resolved_key}")
    if organization:
        headers.setdefault("OpenAI-Organization", organization)

    with httpx.Client(
        timeout=timeout,
        trust_env=not _is_loopback_url(url),
        follow_redirects=False,
    ) as client:
        response = client.get(f"{url}/models", headers=headers)
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            raise LLMProviderError(f"Invalid JSON from {url}/models") from exc

    return tuple(
        ModelDescriptor(provider="openai", name=model_id, revision=model_id)
        for model_id in _extract_model_ids(payload)
    )


class OpenAIProviderConfig(ProviderConfig):
    """Typed configuration for :class:`OpenAIProvider`.

    Attributes:
        provider: Fixed discriminator literal ``"openai"``.
        base_url: Optional OpenAI-compatible HTTP(S) API base URL.
        timeout: Optional default request timeout in seconds.
        default_headers: Optional extra HTTP headers forwarded to OpenAI
            requests.
        api_key: Optional OpenAI API key wrapped in :class:`pydantic.SecretStr`.
            When ``None``, ``langchain-openai`` reads ``OPENAI_API_KEY`` from
            the environment upon construction.
        organization: Optional OpenAI organization identifier.
        max_retries: Default retry limit forwarded to ``ChatOpenAI`` and
            ``OpenAIEmbeddings``. Defaults to ``0`` so callers and budget
            ledgers own retry policy explicitly. Set to ``None`` to defer to
            ``langchain-openai`` defaults.
        check_embedding_ctx_length: Optional flag forwarded to
            ``OpenAIEmbeddings``. Set to ``False`` for OpenAI-compatible
            local/offline servers to send raw strings without triggering
            client-side ``tiktoken`` encoding downloads.
    """

    provider: Literal["openai"] = "openai"
    api_key: SecretStr | None = None
    organization: str | None = None
    max_retries: int | None = Field(default=0, ge=0)
    check_embedding_ctx_length: bool | None = None

    @property
    def effective_base_url(self) -> str:
        """Return the configured ``base_url`` or :data:`DEFAULT_BASE_URL`."""
        return self.base_url or DEFAULT_BASE_URL


class OpenAIProvider(LLMProvider[OpenAIProviderConfig]):
    """Concrete :class:`LLMProvider` backed by ``langchain-openai``.

    Constructs :class:`langchain_openai.ChatOpenAI` and
    :class:`langchain_openai.OpenAIEmbeddings` lazily without issuing network
    requests during initialization. Supports explicit model catalog discovery
    via :meth:`list_models` (``GET /models``).
    """

    provider_name: ClassVar[str] = "openai"
    config_type: ClassVar[type[ProviderConfig]] = OpenAIProviderConfig
    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset(
        {"chat", "embeddings", "tools", "json_mode", "discovery"}
    )
    dependency_module: ClassVar[str] = "langchain_openai"
    dependency_package: ClassVar[str] = "langchain-openai"
    install_extra: ClassVar[str] = "openai"

    def _shared_transport_kwargs(
        self,
        *,
        timeout: float | None,
        max_retries: int | None,
    ) -> dict[str, Any]:
        """Build common transport and authentication kwargs for OpenAI models.

        Args:
            timeout: Optional per-model timeout override in seconds.
            max_retries: Optional per-model retry limit override.

        Returns:
            Keyword arguments shared by ``ChatOpenAI`` and ``OpenAIEmbeddings``.
        """
        kwargs: dict[str, Any] = {}
        if self._config.base_url is not None:
            kwargs["base_url"] = self._config.base_url
        if self._config.api_key is not None:
            kwargs["api_key"] = self._config.api_key.get_secret_value()
        if self._config.organization is not None:
            kwargs["organization"] = self._config.organization
        if self._config.default_headers:
            kwargs["default_headers"] = dict(self._config.default_headers)
        effective_timeout = timeout if timeout is not None else self._config.timeout
        if effective_timeout is not None:
            kwargs["timeout"] = effective_timeout
        effective_retries = max_retries if max_retries is not None else self._config.max_retries
        if effective_retries is not None:
            kwargs["max_retries"] = effective_retries
        return kwargs

    def _build_chat_kwargs(self, config: ChatModelConfig) -> dict[str, Any]:
        """Translate portable :class:`ChatModelConfig` into ``ChatOpenAI`` kwargs.

        Args:
            config: Validated chat model configuration.

        Returns:
            Keyword arguments ready for ``ChatOpenAI(...)``.
        """
        kwargs: dict[str, Any] = {"model": config.model}
        kwargs.update(
            self._shared_transport_kwargs(
                timeout=config.timeout,
                max_retries=config.max_retries,
            )
        )
        if config.temperature is not None:
            kwargs["temperature"] = config.temperature
        if config.max_tokens is not None:
            kwargs["max_tokens"] = config.max_tokens
        if config.top_p is not None:
            kwargs["top_p"] = config.top_p
        if config.seed is not None:
            kwargs["seed"] = config.seed

        extra = dict(config.extra_options)
        extra_model_kwargs = extra.pop("model_kwargs", None)
        model_kwargs: dict[str, Any] = (
            dict(extra_model_kwargs) if isinstance(extra_model_kwargs, dict) else {}
        )
        if config.json_mode and "response_format" not in model_kwargs:
            model_kwargs["response_format"] = {"type": "json_object"}
        if model_kwargs:
            kwargs["model_kwargs"] = model_kwargs
        kwargs.update(extra)
        return kwargs

    def _build_embedding_kwargs(self, config: EmbeddingModelConfig) -> dict[str, Any]:
        """Translate portable :class:`EmbeddingModelConfig` into ``OpenAIEmbeddings`` kwargs.

        Args:
            config: Validated embedding model configuration.

        Returns:
            Keyword arguments ready for ``OpenAIEmbeddings(...)``.
        """
        kwargs: dict[str, Any] = {"model": config.model}
        kwargs.update(
            self._shared_transport_kwargs(
                timeout=config.timeout,
                max_retries=config.max_retries,
            )
        )
        if config.dimensions is not None:
            kwargs["dimensions"] = config.dimensions
        if self._config.check_embedding_ctx_length is not None:
            kwargs["check_embedding_ctx_length"] = self._config.check_embedding_ctx_length
        kwargs.update(config.extra_options)
        return kwargs

    def _create_chat_model(self, config: ChatModelConfig) -> ChatOpenAI:
        """Lazily import and construct a :class:`langchain_openai.ChatOpenAI`.

        Args:
            config: Validated chat model configuration.

        Returns:
            A configured ``ChatOpenAI`` instance.

        Raises:
            ProviderDependencyError: If ``langchain-openai`` is not installed.
        """
        try:
            from langchain_openai import ChatOpenAI
        except ImportError as exc:
            raise self._missing_dependency_error() from exc
        return ChatOpenAI(**self._build_chat_kwargs(config))

    def _create_embedding_model(self, config: EmbeddingModelConfig) -> OpenAIEmbeddings:
        """Lazily import and construct an :class:`langchain_openai.OpenAIEmbeddings`.

        Args:
            config: Validated embedding model configuration.

        Returns:
            A configured ``OpenAIEmbeddings`` instance.

        Raises:
            ProviderDependencyError: If ``langchain-openai`` is not installed.
        """
        try:
            from langchain_openai import OpenAIEmbeddings
        except ImportError as exc:
            raise self._missing_dependency_error() from exc
        return OpenAIEmbeddings(**self._build_embedding_kwargs(config))

    def _list_models(
        self,
        *,
        timeout: float | None = None,
    ) -> tuple[ModelDescriptor, ...]:
        """Query ``GET /models`` on the configured OpenAI-compatible endpoint.

        Args:
            timeout: Optional HTTP timeout override in seconds. Defaults to
                ``self.config.timeout`` or ``10.0`` seconds.

        Returns:
            Sorted tuple of :class:`ModelDescriptor` records advertised by the
            endpoint.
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
        return list_available_models(
            base_url=self._config.effective_base_url,
            api_key=(
                self._config.api_key.get_secret_value()
                if self._config.api_key is not None
                else None
            ),
            organization=self._config.organization,
            default_headers=self._config.default_headers,
            timeout=effective_timeout,
        )


def build_chat_model(model: str, **options: Any) -> ChatOpenAI:
    """Forward chat configuration to ``ChatOpenAI`` via :class:`OpenAIProvider`.

    Unlike ``OpenAIProvider()`` (which defaults ``max_retries=0``), this
    low-level wrapper forwards only the options explicitly provided by the
    caller.

    Args:
        model: OpenAI chat model identifier.
        **options: Additional keyword arguments forwarded to ``ChatOpenAI``.

    Returns:
        A configured ``ChatOpenAI`` instance without invoking the API.

    Raises:
        ProviderDependencyError: If ``langchain-openai`` is not installed.
    """
    provider = OpenAIProvider(OpenAIProviderConfig(max_retries=None))
    return cast("ChatOpenAI", provider.build_chat_model(model, **options))


def build_embedding_model(model: str, **options: Any) -> OpenAIEmbeddings:
    """Forward embedding configuration to ``OpenAIEmbeddings`` via :class:`OpenAIProvider`.

    Unlike ``OpenAIProvider()`` (which defaults ``max_retries=0``), this
    low-level wrapper forwards only the options explicitly provided by the
    caller.

    Args:
        model: OpenAI embedding model identifier.
        **options: Additional keyword arguments forwarded to
            ``OpenAIEmbeddings``.

    Returns:
        A configured ``OpenAIEmbeddings`` instance without embedding text.

    Raises:
        ProviderDependencyError: If ``langchain-openai`` is not installed.
    """
    provider = OpenAIProvider(OpenAIProviderConfig(max_retries=None))
    return cast("OpenAIEmbeddings", provider.build_embedding_model(model, **options))
