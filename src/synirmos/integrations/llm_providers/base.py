"""Abstract base class, typed configuration models, and errors for LLM providers.

This module establishes the object-oriented provider seam for interchangeable
LangChain chat and embedding integrations in Synirmos. Concrete providers (such
as :class:`~synirmos.integrations.llm_providers.ollama.OllamaProvider` and
:class:`~synirmos.integrations.llm_providers.openai.OpenAIProvider`) inherit
from :class:`LLMProvider`, bind a typed :class:`ProviderConfig` subclass, and
translate portable :class:`ChatModelConfig` and :class:`EmbeddingModelConfig`
inputs into native LangChain ``BaseChatModel`` and ``Embeddings`` instances.

Design invariants:
    - Provider and model construction is explicit and lazy: instantiating a
      provider or building a model never performs network I/O until the caller
      invokes the returned model or explicitly requests model discovery.
    - Credentials (such as API keys wrapped in :class:`pydantic.SecretStr`) are
      excluded from string representations, diagnostics, and deterministic
      option fingerprints.
    - Access control, privacy consent, and call budgets belong to the calling
      layer, not to provider adapters.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from importlib.util import find_spec
from typing import Any, ClassVar, Generic, Literal, Self, TypeVar, cast

from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from ...core.contracts import SHA256, ArtifactSpec, NonBlank, json_fingerprint
from ...core.logging import get_logger, log_stage
from ...core.models import LLMSettings
from ...embeddings.hybrid import IndexerConfig, VectorDimension, VectorSearch

_LOGGER = get_logger(__name__)

__all__ = [
    "ChatModelConfig",
    "ConfigT",
    "EmbeddingModelConfig",
    "LLMProvider",
    "LLMProviderError",
    "ModelDescriptor",
    "ProviderCapability",
    "ProviderConfig",
    "ProviderConfigurationError",
    "ProviderDependencyError",
    "ProviderNotRegisteredError",
]

ProviderCapability = Literal["chat", "embeddings", "tools", "json_mode", "discovery"]

_NON_FINGERPRINTED_KEYS: frozenset[str] = frozenset(
    {
        "api_key",
        "async_client",
        "async_client_kwargs",
        "base_url",
        "cache",
        "callbacks",
        "client",
        "client_kwargs",
        "default_headers",
        "headers",
        "http_async_client",
        "http_client",
        "keep_alive",
        "max_retries",
        "openai_api_base",
        "openai_api_key",
        "openai_organization",
        "openai_proxy",
        "organization",
        "rate_limiter",
        "request_timeout",
        "root_async_client",
        "root_client",
        "sync_client_kwargs",
        "timeout",
    }
)


def _sanitize_for_fingerprint(value: Any) -> Any:
    """Recursively strip secrets and transport handles from fingerprint inputs.

    Args:
        value: Arbitrary configuration value to sanitize.

    Returns:
        A JSON-serializable structure containing only deterministic,
        non-secret configuration values, or ``None`` if the value is a secret
        or opaque runtime handle.
    """
    if isinstance(value, SecretStr):
        return None
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str in _NON_FINGERPRINTED_KEYS or isinstance(item, SecretStr):
                continue
            cleaned = _sanitize_for_fingerprint(item)
            if cleaned is not None or item is None:
                sanitized[key_str] = cleaned
        return sanitized
    if isinstance(value, (list, tuple)):
        items: list[Any] = []
        for item in value:
            if isinstance(item, SecretStr):
                continue
            cleaned = _sanitize_for_fingerprint(item)
            if cleaned is not None or item is None:
                items.append(cleaned)
        return items
    return None


class LLMProviderError(RuntimeError):
    """Base exception for LLM provider configuration, registration, and construction errors."""


class ProviderDependencyError(LLMProviderError, ImportError):
    """Raised when an optional LangChain provider package is not installed.

    Subclasses both :class:`LLMProviderError` and :class:`ImportError` so
    callers handling either provider failures or missing optional extras can
    intercept it cleanly.

    Attributes:
        provider: Canonical provider identifier (for example, ``"ollama"``).
        package: Missing distribution name (for example, ``"langchain-ollama"``).
        extra: Synirmos optional extra name (for example, ``"ollama"``).
    """

    def __init__(self, provider: str, package: str, extra: str) -> None:
        """Initialize a missing-dependency error with actionable install guidance.

        Args:
            provider: Canonical provider identifier.
            package: Missing Python distribution name.
            extra: Synirmos optional dependency extra that provides ``package``.
        """
        self.provider = provider
        self.package = package
        self.extra = extra
        super().__init__(f"{package} is not installed; install synirmos[{extra}]")


class ProviderConfigurationError(LLMProviderError, ValueError):
    """Raised when provider or model configuration is invalid or unsupported."""


class ProviderNotRegisteredError(ProviderConfigurationError, KeyError):
    """Raised when a factory lookup references an unregistered provider identifier.

    Attributes:
        provider: Requested provider identifier.
        registered: Sorted tuple of currently registered provider identifiers.
    """

    def __init__(self, provider: str, registered: tuple[str, ...] = ()) -> None:
        """Initialize an unregistered-provider lookup error.

        Args:
            provider: The unknown provider identifier requested by the caller.
            registered: Currently registered provider identifiers in the factory.
        """
        self.provider = provider
        self.registered = tuple(sorted(registered))
        available = ", ".join(self.registered) if self.registered else "none"
        super().__init__(
            f"Unsupported LLM provider {provider!r}; registered providers: {available}"
        )


class ModelDescriptor(BaseModel):
    """Provider-agnostic metadata describing a resolved model artifact.

    Attributes:
        provider: Canonical provider identifier that owns the model.
        name: Normalized model identifier or tag understood by the provider.
        revision: Immutable or observed revision identifier (for example, an
            Ollama SHA-256 manifest digest or an explicit OpenAI snapshot name).
        capabilities: Optional tuple of advertised capabilities (such as
            ``("completion", "tools")`` or ``("embedding",)``), or ``None`` when
            the provider does not expose capability metadata.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: NonBlank
    name: NonBlank
    revision: NonBlank
    capabilities: tuple[str, ...] | None = None


class ProviderConfig(BaseModel):
    """Base configuration shared across interchangeable LLM provider instances.

    Subclasses add provider-specific transport and credential settings while
    preserving strict validation and secret-safe serialization.

    Attributes:
        provider: Canonical provider identifier (for example, ``"ollama"`` or
            ``"openai"``).
        base_url: Optional absolute HTTP(S) base URL overriding the provider's
            default endpoint.
        timeout: Optional default request timeout in seconds.
        default_headers: Optional non-credential HTTP headers forwarded to the
            provider client when supported.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: NonBlank
    base_url: str | None = None
    timeout: float | None = Field(default=None, gt=0.0)
    default_headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        """Validate that an explicitly provided base URL uses HTTP(S)."""
        if value is None:
            return None
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        return cleaned

    def public_options(self) -> dict[str, Any]:
        """Return model-affecting, non-secret provider options for fingerprinting.

        Subclasses override this method to expose deterministic options that
        affect model outputs (for example, ``num_gpu`` or ``num_ctx``) while
        omitting credentials, URLs, timeouts, and transport handles.

        Returns:
            A JSON-serializable mapping of non-secret provider options.
        """
        return {}


class ChatModelConfig(BaseModel):
    """Provider-agnostic configuration for constructing a LangChain chat model.

    Portable fields are translated by each concrete :class:`LLMProvider` into
    the target backend's native keyword arguments (for example, ``max_tokens``
    maps to ``num_predict`` for Ollama and ``max_tokens`` for OpenAI).

    Attributes:
        model: Non-blank model name or tag.
        temperature: Optional sampling temperature in ``[0.0, 2.0]``. ``None``
            defers to the backend's default (useful for reasoning models that
            forbid explicit temperature overrides).
        max_tokens: Optional maximum number of output tokens per response.
        top_p: Optional nucleus sampling threshold in ``[0.0, 1.0]``.
        seed: Optional deterministic decoding seed when supported by the backend.
        timeout: Optional per-model request timeout in seconds overriding the
            provider-level timeout.
        max_retries: Optional retry count overriding the provider-level default.
        json_mode: When ``True``, instructs the provider to constrain replies to
            JSON output if supported.
        extra_options: Optional escape hatch for provider-specific keyword
            arguments forwarded directly to the underlying LangChain constructor.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: NonBlank
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    top_p: float | None = Field(default=None, ge=0.0, le=1.0)
    seed: int | None = Field(default=None, ge=0)
    timeout: float | None = Field(default=None, gt=0.0)
    max_retries: int | None = Field(default=None, ge=0)
    json_mode: bool = False
    extra_options: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_llm_settings(cls, settings: LLMSettings, **overrides: Any) -> Self:
        """Create a :class:`ChatModelConfig` from Synirmos :class:`LLMSettings`.

        Args:
            settings: Runtime LLM settings providing ``model`` and
                ``temperature``.
            **overrides: Additional :class:`ChatModelConfig` field overrides
                (for example, ``max_tokens=1024`` or ``json_mode=True``).

        Returns:
            A validated :class:`ChatModelConfig` instance.
        """
        data: dict[str, Any] = {
            "model": settings.model,
            "temperature": settings.temperature,
        }
        data.update(overrides)
        return cls.model_validate(data)

    def with_extra_options(self, extra_options: Mapping[str, Any]) -> Self:
        """Return a copy with ``extra_options`` merged on top of existing ones.

        Args:
            extra_options: Provider-specific keyword arguments to merge.

        Returns:
            A new :class:`ChatModelConfig` with merged ``extra_options``.
        """
        if not extra_options:
            return self
        merged = {**self.extra_options, **extra_options}
        return self.model_copy(update={"extra_options": merged})

    def fingerprint_payload(self) -> dict[str, Any]:
        """Build a secret-free, transport-free dictionary for option hashing.

        Returns:
            A JSON-serializable dictionary of deterministic chat options.
        """
        payload: dict[str, Any] = {}
        for field_name in ("temperature", "max_tokens", "top_p", "seed"):
            value = getattr(self, field_name)
            if value is not None:
                payload[field_name] = value
        if self.json_mode:
            payload["json_mode"] = True
        sanitized_extra = _sanitize_for_fingerprint(self.extra_options)
        if sanitized_extra:
            payload["extra_options"] = sanitized_extra
        return payload

    def options_fingerprint(self) -> SHA256:
        """Compute a deterministic SHA-256 fingerprint of non-secret chat options.

        Returns:
            A ``"sha256:..."`` digest string suitable for cache keys and lineage.
        """
        return json_fingerprint(self.fingerprint_payload())


class EmbeddingModelConfig(BaseModel):
    """Provider-agnostic configuration for constructing a LangChain embedding model.

    Attributes:
        model: Non-blank embedding model identifier or tag.
        dimensions: Optional requested output vector dimensionality in
            ``[1, 16384]``.
        timeout: Optional per-model request timeout in seconds overriding the
            provider-level timeout.
        max_retries: Optional retry count overriding the provider-level default.
        extra_options: Optional escape hatch for provider-specific keyword
            arguments forwarded directly to the underlying LangChain constructor.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: NonBlank
    dimensions: VectorDimension | None = None
    timeout: float | None = Field(default=None, gt=0.0)
    max_retries: int | None = Field(default=None, ge=0)
    extra_options: dict[str, Any] = Field(default_factory=dict)

    def with_extra_options(self, extra_options: Mapping[str, Any]) -> Self:
        """Return a copy with ``extra_options`` merged on top of existing ones.

        Args:
            extra_options: Provider-specific keyword arguments to merge.

        Returns:
            A new :class:`EmbeddingModelConfig` with merged ``extra_options``.
        """
        if not extra_options:
            return self
        merged = {**self.extra_options, **extra_options}
        return self.model_copy(update={"extra_options": merged})

    def fingerprint_payload(self) -> dict[str, Any]:
        """Build a secret-free, transport-free dictionary for option hashing.

        Returns:
            A JSON-serializable dictionary of deterministic embedding options.
        """
        payload: dict[str, Any] = {}
        if self.dimensions is not None:
            payload["dimensions"] = self.dimensions
        sanitized_extra = _sanitize_for_fingerprint(self.extra_options)
        if sanitized_extra:
            payload["extra_options"] = sanitized_extra
        return payload

    def options_fingerprint(self) -> SHA256:
        """Compute a deterministic SHA-256 fingerprint of non-secret embedding options.

        Returns:
            A ``"sha256:..."`` digest string suitable for :class:`IndexerConfig`.
        """
        return json_fingerprint(self.fingerprint_payload())


ConfigT = TypeVar("ConfigT", bound=ProviderConfig)


class LLMProvider(ABC, Generic[ConfigT]):
    """Abstract base class for interchangeable chat and embedding model providers.

    Concrete subclasses bind a provider-specific :class:`ProviderConfig` subtype
    via ``ConfigT`` and implement :meth:`_create_chat_model` and
    :meth:`_create_embedding_model`. Callers program against this base class so
    providers such as Ollama and OpenAI can be swapped without changing
    downstream extraction (JERE) or hybrid indexing (LanceDB) logic.

    Class Attributes:
        provider_name: Canonical lowercase provider identifier (for example,
            ``"ollama"`` or ``"openai"``).
        config_type: Concrete :class:`ProviderConfig` subclass accepted by this
            provider.
        capabilities: Set of :data:`ProviderCapability` flags supported by this
            provider.
        dependency_module: Top-level importable module name of the optional
            provider SDK (or empty string if no optional SDK is required).
        dependency_package: Distribution name reported in missing-dependency
            errors (for example, ``"langchain-ollama"``).
        install_extra: Synirmos extra name reported in missing-dependency errors
            (for example, ``"ollama"``).
    """

    provider_name: ClassVar[str]
    config_type: ClassVar[type[ProviderConfig]] = ProviderConfig
    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset({"chat", "embeddings"})
    dependency_module: ClassVar[str] = ""
    dependency_package: ClassVar[str] = ""
    install_extra: ClassVar[str] = ""

    def __init__(self, config: ConfigT | None = None) -> None:
        """Initialize the provider with validated configuration and no network I/O.

        Args:
            config: Optional provider configuration instance. When ``None``, the
                provider constructs ``self.config_type()`` with default values.

        Raises:
            ProviderConfigurationError: If ``config`` is not an instance of
                ``self.config_type`` or declares a mismatched ``provider`` name.
        """
        if config is None:
            resolved = cast(ConfigT, self.config_type())
        else:
            if not isinstance(config, self.config_type):
                raise ProviderConfigurationError(
                    f"{type(self).__name__} expects {self.config_type.__name__}, "
                    f"got {type(config).__name__}"
                )
            resolved = config
        if resolved.provider != self.provider_name:
            raise ProviderConfigurationError(
                f"{type(self).__name__} handles provider {self.provider_name!r}, "
                f"got {resolved.provider!r}"
            )
        self._config: ConfigT = resolved

    @property
    def name(self) -> str:
        """Return the canonical provider identifier."""
        return self.provider_name

    @property
    def config(self) -> ConfigT:
        """Return the immutable provider configuration."""
        return self._config

    def supports(self, capability: ProviderCapability) -> bool:
        """Check whether this provider declares support for ``capability``.

        Args:
            capability: Capability name to inspect.

        Returns:
            ``True`` if ``capability`` is declared in :attr:`capabilities`.
        """
        return capability in self.capabilities

    @classmethod
    def is_dependency_available(cls) -> bool:
        """Return whether this provider class's optional SDK is installed.

        Uses :func:`importlib.util.find_spec` so availability checks never load
        heavy dependencies, instantiate configuration models, or perform
        network I/O.

        Returns:
            ``True`` when no optional module is required or its spec is found.
        """
        if not cls.dependency_module:
            return True
        return find_spec(cls.dependency_module) is not None

    def is_available(self) -> bool:
        """Return whether this provider instance's optional SDK is installed.

        Returns:
            ``True`` when no optional module is required or its spec is found.
        """
        return self.is_dependency_available()

    def build_chat_model(
        self,
        config: ChatModelConfig | str,
        **extra_options: Any,
    ) -> BaseChatModel:
        """Construct a LangChain chat model without invoking it.

        Args:
            config: Either a validated :class:`ChatModelConfig` or a model name
                string.
            **extra_options: Additional provider-specific keyword arguments
                merged on top of ``config.extra_options``.

        Returns:
            A configured LangChain :class:`~langchain_core.language_models.chat_models.BaseChatModel`.

        Raises:
            ProviderConfigurationError: If this provider does not support chat
                models or ``config`` is invalid.
            ProviderDependencyError: If the provider's optional LangChain
                package is not installed.
        """
        if not self.supports("chat"):
            raise ProviderConfigurationError(f"Provider {self.name!r} does not support chat models")
        chat_config = self._coerce_chat_config(config, extra_options)
        with log_stage("llm.provider", provider=self.name, model=chat_config.model):
            _LOGGER.debug(
                "Building chat model (temperature=%s, timeout=%s, json_mode=%s)",
                chat_config.temperature,
                chat_config.timeout if chat_config.timeout is not None else self._config.timeout,
                chat_config.json_mode,
            )
            return self._create_chat_model(chat_config)

    def build_embedding_model(
        self,
        config: EmbeddingModelConfig | str,
        **extra_options: Any,
    ) -> Embeddings:
        """Construct a LangChain embedding model without invoking it.

        The returned :class:`~langchain_core.embeddings.Embeddings` instance
        structurally implements :class:`~synirmos.embeddings.hybrid.EmbeddingModel`
        and can be supplied directly to LanceDB and hybrid graph indexers.

        Args:
            config: Either a validated :class:`EmbeddingModelConfig` or a model
                name string.
            **extra_options: Additional provider-specific keyword arguments
                merged on top of ``config.extra_options``.

        Returns:
            A configured LangChain :class:`~langchain_core.embeddings.Embeddings`.

        Raises:
            ProviderConfigurationError: If this provider does not support
                embeddings or ``config`` is invalid.
            ProviderDependencyError: If the provider's optional LangChain
                package is not installed.
        """
        if not self.supports("embeddings"):
            raise ProviderConfigurationError(
                f"Provider {self.name!r} does not support embedding models"
            )
        embedding_config = self._coerce_embedding_config(config, extra_options)
        with log_stage("llm.provider", provider=self.name, model=embedding_config.model):
            _LOGGER.debug(
                "Building embedding model (dimensions=%s, timeout=%s)",
                embedding_config.dimensions,
                (
                    embedding_config.timeout
                    if embedding_config.timeout is not None
                    else self._config.timeout
                ),
            )
            return self._create_embedding_model(embedding_config)

    def build_chat_model_from_settings(
        self,
        settings: LLMSettings,
        **extra_options: Any,
    ) -> BaseChatModel:
        """Construct a LangChain chat model from Synirmos :class:`LLMSettings`.

        Args:
            settings: Synirmos LLM settings specifying ``provider``, ``model``,
                and ``temperature``.
            **extra_options: Optional provider-specific keyword overrides.

        Returns:
            A configured LangChain :class:`~langchain_core.language_models.chat_models.BaseChatModel`.

        Raises:
            ProviderConfigurationError: If ``settings.provider`` disagrees with
                this provider's canonical name or the model configuration is
                invalid.
            ProviderDependencyError: If the provider's optional LangChain
                package is not installed.
        """
        if settings.provider and settings.provider != self.name:
            raise ProviderConfigurationError(
                f"Settings target provider {settings.provider!r}, "
                f"but {type(self).__name__} handles {self.name!r}"
            )
        chat_config = ChatModelConfig.from_llm_settings(
            settings,
            extra_options=dict(extra_options),
        )
        return self.build_chat_model(chat_config)

    def list_models(
        self,
        *,
        timeout: float | None = None,
    ) -> tuple[ModelDescriptor, ...]:
        """Explicitly query this provider's model catalog without running inference.

        Args:
            timeout: Optional HTTP request timeout override in seconds.

        Returns:
            A tuple of :class:`ModelDescriptor` records advertised by the
            provider.

        Raises:
            ProviderConfigurationError: If this provider does not declare the
                ``"discovery"`` capability.
        """
        if not self.supports("discovery"):
            raise ProviderConfigurationError(
                f"Provider {self.name!r} does not support model catalog discovery"
            )
        with log_stage("llm.provider.discovery", provider=self.name):
            models = self._list_models(timeout=timeout)
            _LOGGER.info("Discovered %d model(s) from provider %s", len(models), self.name)
            return models

    def _list_models(
        self,
        *,
        timeout: float | None = None,
    ) -> tuple[ModelDescriptor, ...]:
        """Protected discovery hook implemented by providers supporting ``"discovery"``.

        Args:
            timeout: Optional HTTP request timeout override in seconds.

        Returns:
            A tuple of :class:`ModelDescriptor` records.

        Raises:
            ProviderConfigurationError: By default unless overridden.
        """
        del timeout
        raise ProviderConfigurationError(
            f"Provider {self.name!r} does not implement model catalog discovery"
        )

    def resolve_model(
        self,
        model: str,
        *,
        require_capability: str | None = None,
    ) -> ModelDescriptor:
        """Resolve a model name to its provider-agnostic :class:`ModelDescriptor`.

        The default implementation performs no network I/O and treats the
        explicit model identifier as its own revision (appropriate for hosted
        APIs such as OpenAI whose snapshot names identify model versions).
        Providers that expose local catalog digests (such as Ollama) override
        this method to query observed revisions explicitly when called.

        Args:
            model: Non-blank model identifier or tag.
            require_capability: Optional capability name required by the caller
                (for example, ``"embedding"`` or ``"tools"``). Ignored when the
                provider does not advertise per-model capability metadata.

        Returns:
            A frozen :class:`ModelDescriptor` describing the model.

        Raises:
            ProviderConfigurationError: If ``model`` is blank.
        """
        del require_capability
        cleaned = model.strip()
        if not cleaned:
            raise ProviderConfigurationError("model name must not be blank")
        return ModelDescriptor(provider=self.name, name=cleaned, revision=cleaned)

    def chat_options_fingerprint(self, config: ChatModelConfig) -> SHA256:
        """Compute a deterministic fingerprint of effective non-secret chat options.

        Args:
            config: Chat model configuration to fingerprint.

        Returns:
            A ``"sha256:..."`` digest combining provider-level public options
            and model-level chat options.
        """
        return json_fingerprint(self._chat_fingerprint_payload(config))

    def embedding_options_fingerprint(self, config: EmbeddingModelConfig) -> SHA256:
        """Compute a deterministic fingerprint of effective non-secret embedding options.

        Args:
            config: Embedding model configuration to fingerprint.

        Returns:
            A ``"sha256:..."`` digest suitable for
            :attr:`~synirmos.embeddings.hybrid.IndexerConfig.model_options_fingerprint`.
        """
        return json_fingerprint(self._embedding_fingerprint_payload(config))

    def build_indexer_config(
        self,
        config: EmbeddingModelConfig | str,
        *,
        dimension: int | None = None,
        model_revision: str | None = None,
        descriptor: ModelDescriptor | None = None,
        projection: ArtifactSpec,
        vector_search: VectorSearch = "exact",
    ) -> IndexerConfig:
        """Build a serializable :class:`IndexerConfig` bound to this provider.

        The resulting recipe contains no credentials, URLs, or runtime handles
        and can be stored in a sealed LanceDB generation manifest.

        Args:
            config: Embedding model configuration or model name string.
            dimension: Explicit output vector dimension. May be omitted when
                ``config`` is an :class:`EmbeddingModelConfig` with
                ``dimensions`` set; when both are supplied they must agree.
            model_revision: Optional explicit model revision override. Takes
                precedence over ``descriptor.revision`` and ``config.model``.
            descriptor: Optional :class:`ModelDescriptor` previously returned by
                :meth:`resolve_model`. When provided, its normalized ``name``
                and ``revision`` are recorded after verifying provider match.
            projection: Versioned graph-to-index projection artifact spec.
            vector_search: Vector search mode (``"exact"`` or ``"ann"``).

        Returns:
            A validated :class:`~synirmos.embeddings.hybrid.IndexerConfig`.

        Raises:
            ProviderConfigurationError: If dimensions are missing or
                inconsistent, or if ``descriptor`` belongs to another provider.
        """
        embedding_config = self._coerce_embedding_config(config, {})
        if descriptor is not None and descriptor.provider != self.name:
            raise ProviderConfigurationError(
                f"ModelDescriptor belongs to provider {descriptor.provider!r}, "
                f"expected {self.name!r}"
            )
        if dimension is not None and embedding_config.dimensions is not None:
            if dimension != embedding_config.dimensions:
                raise ProviderConfigurationError(
                    f"Explicit dimension ({dimension}) disagrees with "
                    f"EmbeddingModelConfig.dimensions ({embedding_config.dimensions})"
                )
        effective_dimension = dimension if dimension is not None else embedding_config.dimensions
        if effective_dimension is None:
            raise ProviderConfigurationError(
                "An explicit embedding dimension is required via dimension or "
                "EmbeddingModelConfig.dimensions"
            )
        effective_model = descriptor.name if descriptor is not None else embedding_config.model
        effective_revision = (
            model_revision
            if model_revision is not None
            else (descriptor.revision if descriptor is not None else effective_model)
        )
        return IndexerConfig(
            provider=self.name,
            model=effective_model,
            model_revision=effective_revision,
            model_options_fingerprint=self.embedding_options_fingerprint(embedding_config),
            dimension=effective_dimension,
            projection=projection,
            vector_search=vector_search,
        )

    def _chat_fingerprint_payload(self, config: ChatModelConfig) -> dict[str, Any]:
        """Assemble the non-secret dictionary hashed by :meth:`chat_options_fingerprint`.

        Args:
            config: Validated chat model configuration.

        Returns:
            A JSON-serializable mapping of provider and chat options.
        """
        payload = self._config.public_options()
        payload.update(config.fingerprint_payload())
        return payload

    def _embedding_fingerprint_payload(self, config: EmbeddingModelConfig) -> dict[str, Any]:
        """Assemble the non-secret dictionary hashed by :meth:`embedding_options_fingerprint`.

        Args:
            config: Validated embedding model configuration.

        Returns:
            A JSON-serializable mapping of provider and embedding options.
        """
        payload = self._config.public_options()
        payload.update(config.fingerprint_payload())
        return payload

    def _coerce_chat_config(
        self,
        config: ChatModelConfig | str,
        extra_options: Mapping[str, Any],
    ) -> ChatModelConfig:
        """Normalize a string or :class:`ChatModelConfig` plus extra options.

        Args:
            config: Model name string or :class:`ChatModelConfig` instance.
            extra_options: Optional additional provider keyword arguments.

        Returns:
            A validated :class:`ChatModelConfig`.

        Raises:
            ProviderConfigurationError: If ``config`` has an unsupported type or
                fails validation.
        """
        if isinstance(config, str):
            try:
                return ChatModelConfig(model=config, extra_options=dict(extra_options))
            except ValueError as exc:
                raise ProviderConfigurationError(str(exc)) from exc
        if not isinstance(config, ChatModelConfig):
            raise ProviderConfigurationError(
                f"Expected ChatModelConfig or str, got {type(config).__name__}"
            )
        return config.with_extra_options(extra_options)

    def _coerce_embedding_config(
        self,
        config: EmbeddingModelConfig | str,
        extra_options: Mapping[str, Any],
    ) -> EmbeddingModelConfig:
        """Normalize a string or :class:`EmbeddingModelConfig` plus extra options.

        Args:
            config: Model name string or :class:`EmbeddingModelConfig` instance.
            extra_options: Optional additional provider keyword arguments.

        Returns:
            A validated :class:`EmbeddingModelConfig`.

        Raises:
            ProviderConfigurationError: If ``config`` has an unsupported type or
                fails validation.
        """
        if isinstance(config, str):
            try:
                return EmbeddingModelConfig(model=config, extra_options=dict(extra_options))
            except ValueError as exc:
                raise ProviderConfigurationError(str(exc)) from exc
        if not isinstance(config, EmbeddingModelConfig):
            raise ProviderConfigurationError(
                f"Expected EmbeddingModelConfig or str, got {type(config).__name__}"
            )
        return config.with_extra_options(extra_options)

    def _missing_dependency_error(self) -> ProviderDependencyError:
        """Construct the standardized missing-dependency error for this provider.

        Returns:
            A :class:`ProviderDependencyError` with package and extra metadata.
        """
        return ProviderDependencyError(
            provider=self.name,
            package=self.dependency_package or self.dependency_module,
            extra=self.install_extra or self.name,
        )

    @abstractmethod
    def _create_chat_model(self, config: ChatModelConfig) -> BaseChatModel:
        """Instantiate the provider's native LangChain chat model.

        Implementations must import optional provider SDKs lazily and raise
        :class:`ProviderDependencyError` when the SDK is unavailable. They must
        not perform network I/O during construction.

        Args:
            config: Validated chat model configuration.

        Returns:
            A configured LangChain :class:`~langchain_core.language_models.chat_models.BaseChatModel`.
        """

    @abstractmethod
    def _create_embedding_model(self, config: EmbeddingModelConfig) -> Embeddings:
        """Instantiate the provider's native LangChain embedding model.

        Implementations must import optional provider SDKs lazily and raise
        :class:`ProviderDependencyError` when the SDK is unavailable. They must
        not perform network I/O during construction.

        Args:
            config: Validated embedding model configuration.

        Returns:
            A configured LangChain :class:`~langchain_core.embeddings.Embeddings`.
        """

    def __repr__(self) -> str:
        """Return a credential-safe debug representation of this provider."""
        return f"{type(self).__name__}(config={self._config!r})"
