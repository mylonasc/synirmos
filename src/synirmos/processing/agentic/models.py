"""Model construction owned by ``processing.agentic``.

Provider factories live under :mod:`synirmos.integrations.llm_providers`; this
module owns settings-to-model translation shared by LangChain-backed
analyzers. Construction is explicit and does not invoke the model, so no
request leaves the process until the caller uses the returned chat model.
The model may live anywhere — in-process, sidecar, or remote service.
Access control, privacy, and transport policy belong to the deploying
layer, not to this factory.
"""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel

from ...core.models import LLMSettings
from ...integrations.llm_providers import ollama, openai
from .common import AgentModelError

__all__ = ["build_chat_model"]


def build_chat_model(settings: LLMSettings) -> BaseChatModel:
    """Choose a provider and build its chat model without invoking it."""

    provider = {"openai": openai, "ollama": ollama}.get(settings.provider)
    if provider is None:
        raise AgentModelError(
            f"Unsupported provider {settings.provider!r}; inject a BaseChatModel directly instead"
        )
    options = {"max_retries": 0} if provider is openai else {}
    try:
        return provider.build_chat_model(
            settings.model, temperature=settings.temperature, **options
        )
    except ImportError as exc:
        raise AgentModelError(str(exc)) from exc
    except Exception as exc:
        raise AgentModelError(f"Could not construct {settings.provider} chat model") from exc
