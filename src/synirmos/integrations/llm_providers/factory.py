"""Configurable higher-level factory for interchangeable LLM providers.

:class:`LLMProviderFactory` maps provider identifiers (such as ``"ollama"`` and
``"openai"``) to concrete :class:`~synirmos.integrations.llm_providers.base.LLMProvider`
implementations, validates typed or mapping-based provider configurations, and
constructs interchangeable LangChain chat and embedding models.

Applications can use :data:`default_factory` directly, obtain an isolated
pre-populated instance via :meth:`LLMProviderFactory.default`, or instantiate
an empty factory and register custom :class:`LLMProvider` subclasses.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterable, Mapping
from typing import Annotated, Any, Final, Self, overload

from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import Field, ValidationError

from ...core.models import LLMSettings
from .base import (
    ChatModelConfig,
    EmbeddingModelConfig,
    LLMProvider,
    ProviderConfig,
    ProviderConfigurationError,
    ProviderNotRegisteredError,
)
from .ollama import OllamaProvider, OllamaProviderConfig
from .openai import OpenAIProvider, OpenAIProviderConfig

__all__ = [
    "AnyProviderConfig",
    "LLMProviderFactory",
    "default_factory",
]

AnyProviderConfig = Annotated[
    OllamaProviderConfig | OpenAIProviderConfig,
    Field(discriminator="provider"),
]


def _normalize_name(name: str) -> str:
    """Normalize and validate a provider registry key.

    Args:
        name: Raw provider identifier string.

    Returns:
        Stripped lowercase provider identifier.

    Raises:
        ProviderConfigurationError: If ``name`` is not a non-blank string.
    """
    if not isinstance(name, str) or not name.strip():
        raise ProviderConfigurationError("Provider name must be a non-blank string")
    return name.strip().lower()


class LLMProviderFactory:
    """Registry-backed factory for configuring and instantiating LLM providers.

    The factory decouples downstream components (such as JERE extraction and
    LanceDB hybrid indexing) from concrete provider classes. Callers supply a
    typed :class:`ProviderConfig`, a plain configuration mapping (for example,
    parsed from TOML/JSON), or a provider name string, and receive an
    :class:`LLMProvider` or LangChain model without provider-specific branching.
    """

    def __init__(self, providers: Iterable[type[LLMProvider[Any]]] = ()) -> None:
        """Initialize the factory with an optional initial set of provider classes.

        Args:
            providers: Iterable of concrete :class:`LLMProvider` subclasses to
                register immediately.
        """
        self._registry: dict[str, type[LLMProvider[Any]]] = {}
        for provider_cls in providers:
            self.register(provider_cls)

    @classmethod
    def default(cls) -> Self:
        """Return a fresh factory pre-registered with built-in Synirmos providers.

        Currently registers :class:`OllamaProvider` (``"ollama"``) and
        :class:`OpenAIProvider` (``"openai"``). Each call returns a distinct
        factory instance so callers can register custom providers without
        mutating shared global state.

        Returns:
            A new :class:`LLMProviderFactory` containing built-in providers.
        """
        return cls((OllamaProvider, OpenAIProvider))

    def register(
        self,
        provider_cls: type[LLMProvider[Any]],
        *,
        name: str | None = None,
        replace: bool = False,
    ) -> None:
        """Register a concrete :class:`LLMProvider` subclass in this factory.

        Args:
            provider_cls: Concrete subclass of :class:`LLMProvider`.
            name: Optional registration key override. Defaults to
                ``provider_cls.provider_name``.
            replace: When ``True``, allows overwriting an existing registration
                under the same name. Defaults to ``False``.

        Raises:
            ProviderConfigurationError: If ``provider_cls`` is not a concrete
                :class:`LLMProvider` subclass, declares an invalid
                ``config_type``, or collides with an existing registration when
                ``replace`` is ``False``.
        """
        if (
            not isinstance(provider_cls, type)
            or not issubclass(provider_cls, LLMProvider)
            or inspect.isabstract(provider_cls)
        ):
            raise ProviderConfigurationError(
                "Registered provider must be a concrete subclass of LLMProvider"
            )
        config_type = getattr(provider_cls, "config_type", None)
        if not isinstance(config_type, type) or not issubclass(config_type, ProviderConfig):
            raise ProviderConfigurationError(
                f"{provider_cls.__name__}.config_type must be a ProviderConfig subclass"
            )
        raw_name = name if name is not None else getattr(provider_cls, "provider_name", "")
        key = _normalize_name(raw_name)
        if key in self._registry and not replace:
            raise ProviderConfigurationError(
                f"Provider {key!r} is already registered; pass replace=True to override"
            )
        self._registry[key] = provider_cls

    def unregister(self, name: str) -> None:
        """Remove a provider registration from this factory.

        Args:
            name: Registered provider identifier to remove.

        Raises:
            ProviderNotRegisteredError: If ``name`` is not registered.
        """
        key = _normalize_name(name)
        if key not in self._registry:
            raise ProviderNotRegisteredError(key, self.registered_providers())
        del self._registry[key]

    def is_registered(self, name: str) -> bool:
        """Check whether a provider identifier is registered in this factory.

        Args:
            name: Provider identifier to check.

        Returns:
            ``True`` if ``name`` is registered, ``False`` otherwise.
        """
        if not isinstance(name, str) or not name.strip():
            return False
        return name.strip().lower() in self._registry

    def registered_providers(self) -> tuple[str, ...]:
        """Return a sorted tuple of all registered provider identifiers."""
        return tuple(sorted(self._registry))

    def available_providers(self) -> tuple[str, ...]:
        """Return registered providers whose optional SDK dependencies are installed.

        Availability is checked via ``importlib.util.find_spec`` without
        importing heavy provider SDKs or touching the network.

        Returns:
            A sorted tuple of available provider identifiers.
        """
        return tuple(
            key for key in sorted(self._registry) if self._registry[key].is_dependency_available()
        )

    def get_provider_class(self, name: str) -> type[LLMProvider[Any]]:
        """Look up the registered :class:`LLMProvider` subclass for ``name``.

        Args:
            name: Provider identifier (case-insensitive).

        Returns:
            The registered concrete :class:`LLMProvider` subclass.

        Raises:
            ProviderNotRegisteredError: If ``name`` is not registered.
        """
        key = _normalize_name(name)
        provider_cls = self._registry.get(key)
        if provider_cls is None:
            raise ProviderNotRegisteredError(key, self.registered_providers())
        return provider_cls

    def config_type_for(self, name: str) -> type[ProviderConfig]:
        """Return the :class:`ProviderConfig` subclass expected by ``name``.

        Args:
            name: Registered provider identifier.

        Returns:
            The :class:`ProviderConfig` subclass declared on the provider.

        Raises:
            ProviderNotRegisteredError: If ``name`` is not registered.
        """
        return self.get_provider_class(name).config_type

    def parse_config(
        self,
        config: ProviderConfig | Mapping[str, Any] | str,
        **overrides: Any,
    ) -> ProviderConfig:
        """Normalize and validate a provider configuration input.

        Args:
            config: One of:
                - A concrete :class:`ProviderConfig` instance.
                - A mapping containing a ``"provider"`` key and provider fields
                  (for example, loaded from TOML/JSON).
                - A provider name string (with optional ``**overrides``).
            **overrides: Additional configuration fields merged on top of
                ``config`` and re-validated against the provider's
                ``config_type``.

        Returns:
            A validated instance of the target provider's ``config_type``.

        Raises:
            ProviderNotRegisteredError: If the requested provider is unknown.
            ProviderConfigurationError: If ``config`` is malformed, has the
                wrong :class:`ProviderConfig` subtype, or fails validation.
        """
        if isinstance(config, ProviderConfig):
            provider_cls = self.get_provider_class(config.provider)
            if not isinstance(config, provider_cls.config_type):
                raise ProviderConfigurationError(
                    f"Provider {config.provider!r} requires "
                    f"{provider_cls.config_type.__name__}, got {type(config).__name__}"
                )
            if not overrides:
                return config
            raw = {field: getattr(config, field) for field in type(config).model_fields}
            raw.update(overrides)
            return self._validate_config(provider_cls.config_type, raw)

        if isinstance(config, str):
            provider_name = _normalize_name(config)
            provider_cls = self.get_provider_class(provider_name)
            payload: dict[str, Any] = {"provider": provider_name, **overrides}
            return self._validate_config(provider_cls.config_type, payload)

        if isinstance(config, Mapping):
            raw_provider = config.get("provider")
            if not isinstance(raw_provider, str) or not raw_provider.strip():
                raise ProviderConfigurationError(
                    "Provider configuration mapping must include a non-blank 'provider' key"
                )
            provider_name = _normalize_name(raw_provider)
            provider_cls = self.get_provider_class(provider_name)
            payload = {**dict(config), **overrides, "provider": provider_name}
            return self._validate_config(provider_cls.config_type, payload)

        raise ProviderConfigurationError(
            "Provider configuration must be a ProviderConfig, Mapping, or str, "
            f"got {type(config).__name__}"
        )

    @staticmethod
    def _validate_config(
        config_type: type[ProviderConfig],
        payload: Mapping[str, Any],
    ) -> ProviderConfig:
        """Validate ``payload`` against ``config_type``, translating Pydantic errors.

        Args:
            config_type: Target :class:`ProviderConfig` subclass.
            payload: Raw configuration dictionary.

        Returns:
            A validated ``config_type`` instance.

        Raises:
            ProviderConfigurationError: If validation fails.
        """
        try:
            return config_type.model_validate(payload)
        except ValidationError as exc:
            raise ProviderConfigurationError(
                f"Invalid configuration for {config_type.__name__}: {exc}"
            ) from exc

    @overload
    def create_provider(
        self,
        config: OllamaProviderConfig,
        **overrides: Any,
    ) -> OllamaProvider: ...

    @overload
    def create_provider(
        self,
        config: OpenAIProviderConfig,
        **overrides: Any,
    ) -> OpenAIProvider: ...

    @overload
    def create_provider(
        self,
        config: ProviderConfig | Mapping[str, Any] | str,
        **overrides: Any,
    ) -> LLMProvider[Any]: ...

    def create_provider(
        self,
        config: ProviderConfig | Mapping[str, Any] | str,
        **overrides: Any,
    ) -> LLMProvider[Any]:
        """Instantiate a configured :class:`LLMProvider` without network I/O.

        Args:
            config: Typed :class:`ProviderConfig`, configuration mapping, or
                registered provider name string.
            **overrides: Optional configuration field overrides applied before
                instantiation.

        Returns:
            A concrete :class:`LLMProvider` instance matching the requested
            provider configuration.

        Raises:
            ProviderNotRegisteredError: If the requested provider is unknown.
            ProviderConfigurationError: If configuration validation fails.
        """
        typed_config = self.parse_config(config, **overrides)
        provider_cls = self.get_provider_class(typed_config.provider)
        return provider_cls(typed_config)

    def create_chat_model(
        self,
        provider: ProviderConfig | Mapping[str, Any] | str,
        model: ChatModelConfig | str,
        *,
        provider_options: Mapping[str, Any] | None = None,
        **model_options: Any,
    ) -> BaseChatModel:
        """Resolve a provider and build a LangChain chat model in one call.

        Args:
            provider: Typed :class:`ProviderConfig`, configuration mapping, or
                registered provider name string.
            model: Validated :class:`ChatModelConfig` or model identifier
                string.
            provider_options: Optional keyword overrides applied when creating
                the provider configuration.
            **model_options: Optional provider-specific keyword arguments merged
                into ``model.extra_options``.

        Returns:
            A configured LangChain :class:`~langchain_core.language_models.chat_models.BaseChatModel`.

        Raises:
            ProviderNotRegisteredError: If the provider is not registered.
            ProviderConfigurationError: If provider or model config is invalid.
            ProviderDependencyError: If the provider's optional SDK is missing.
        """
        instance = self.create_provider(
            provider, **(dict(provider_options) if provider_options else {})
        )
        return instance.build_chat_model(model, **model_options)

    def create_chat_model_from_settings(
        self,
        settings: LLMSettings,
        *,
        provider_config: ProviderConfig | Mapping[str, Any] | None = None,
        **model_options: Any,
    ) -> BaseChatModel:
        """Construct a LangChain chat model from Synirmos :class:`LLMSettings`.

        Args:
            settings: Runtime LLM settings specifying ``provider``, ``model``,
                and ``temperature``.
            provider_config: Optional explicit provider configuration (for
                example, ``OllamaProviderConfig(base_url=...)`` or
                ``OpenAIProviderConfig(api_key=...)``). When omitted, the
                registered provider's default configuration is used.
            **model_options: Optional provider-specific keyword arguments merged
                into the chat model configuration.

        Returns:
            A configured LangChain :class:`~langchain_core.language_models.chat_models.BaseChatModel`.

        Raises:
            ProviderNotRegisteredError: If ``settings.provider`` is unknown.
            ProviderConfigurationError: If ``provider_config`` disagrees with
                ``settings.provider`` or configuration is invalid.
            ProviderDependencyError: If the provider's optional SDK is missing.
        """
        if provider_config is None:
            provider = self.create_provider(settings.provider)
        else:
            parsed = self.parse_config(provider_config)
            if settings.provider and parsed.provider != _normalize_name(settings.provider):
                raise ProviderConfigurationError(
                    f"provider_config targets {parsed.provider!r}, "
                    f"but LLMSettings targets {settings.provider!r}"
                )
            provider = self.create_provider(parsed)
        return provider.build_chat_model_from_settings(settings, **model_options)

    def create_embedding_model(
        self,
        provider: ProviderConfig | Mapping[str, Any] | str,
        model: EmbeddingModelConfig | str,
        *,
        provider_options: Mapping[str, Any] | None = None,
        **model_options: Any,
    ) -> Embeddings:
        """Resolve a provider and build a LangChain embedding model in one call.

        Args:
            provider: Typed :class:`ProviderConfig`, configuration mapping, or
                registered provider name string.
            model: Validated :class:`EmbeddingModelConfig` or model identifier
                string.
            provider_options: Optional keyword overrides applied when creating
                the provider configuration.
            **model_options: Optional provider-specific keyword arguments merged
                into ``model.extra_options``.

        Returns:
            A configured LangChain :class:`~langchain_core.embeddings.Embeddings`
            that satisfies :class:`~synirmos.embeddings.hybrid.EmbeddingModel`.

        Raises:
            ProviderNotRegisteredError: If the provider is not registered.
            ProviderConfigurationError: If provider or model config is invalid.
            ProviderDependencyError: If the provider's optional SDK is missing.
        """
        instance = self.create_provider(
            provider, **(dict(provider_options) if provider_options else {})
        )
        return instance.build_embedding_model(model, **model_options)


default_factory: Final[LLMProviderFactory] = LLMProviderFactory.default()
