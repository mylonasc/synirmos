"""Model construction owned by ``processing.agentic``.

Interchangeable provider implementations and the higher-level
:class:`~synirmos.integrations.llm_providers.factory.LLMProviderFactory` live
under :mod:`synirmos.integrations.llm_providers`. This module owns the
settings-to-model translation shared by LangChain-backed analyzers so
:func:`build_chat_model` remains the single shared entry point for
:class:`~synirmos.core.models.LLMSettings`.

Construction is explicit and never invokes the model, so no request leaves the
process until the caller uses the returned chat model. Access control, privacy,
and transport policy belong to the deploying layer, not to this factory.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from ...core.models import LLMSettings
from ...integrations.llm_providers import (
    LLMProviderError,
    LLMProviderFactory,
    ProviderConfig,
    ProviderNotRegisteredError,
    default_factory,
)
from .common import AgentModelError

__all__ = ["build_chat_model"]


def build_chat_model(
    settings: LLMSettings,
    *,
    factory: LLMProviderFactory | None = None,
    provider_config: ProviderConfig | Mapping[str, Any] | None = None,
    **model_options: Any,
) -> BaseChatModel:
    """Resolve a provider via :class:`LLMProviderFactory` and build its chat model.

    Args:
        settings: Synirmos LLM settings specifying ``provider``, ``model``, and
            ``temperature``.
        factory: Optional :class:`LLMProviderFactory` instance. Defaults to
            :data:`~synirmos.integrations.llm_providers.default_factory`.
        provider_config: Optional typed :class:`ProviderConfig` or mapping
            supplying provider-specific transport/credential settings (for
            example, ``OllamaProviderConfig(base_url=...)`` or
            ``OpenAIProviderConfig(api_key=...)``).
        **model_options: Optional provider-specific keyword overrides forwarded
            into the chat model configuration.

    Returns:
        A configured LangChain :class:`~langchain_core.language_models.chat_models.BaseChatModel`
        ready for injection into :class:`~synirmos.processing.agentic.jere_extractor.JereExtractor`
        or :class:`~synirmos.processing.enrichment.Enricher`.

    Raises:
        AgentModelError: If the provider is unregistered, its optional SDK is
            missing, the configuration is invalid, or backend construction fails.
    """
    active_factory = default_factory if factory is None else factory
    try:
        return active_factory.create_chat_model_from_settings(
            settings,
            provider_config=provider_config,
            **model_options,
        )
    except ProviderNotRegisteredError as exc:
        raise AgentModelError(
            f"Unsupported provider {settings.provider!r}; inject a BaseChatModel directly instead"
        ) from exc
    except (LLMProviderError, ImportError) as exc:
        raise AgentModelError(str(exc)) from exc
    except Exception as exc:
        raise AgentModelError(f"Could not construct {settings.provider} chat model") from exc
