"""Interchangeable LLM provider interfaces, implementations, and factory.

This package exposes Synirmos's object-oriented provider abstraction:

- :class:`LLMProvider` — abstract base class implemented by concrete providers.
- :class:`OllamaProvider` and :class:`OpenAIProvider` — interchangeable
  LangChain-backed implementations for local Ollama and OpenAI-compatible APIs.
- :class:`LLMProviderFactory` and :data:`default_factory` — configurable
  higher-level factory for registering providers, validating typed or
  mapping-based configurations, and constructing chat/embedding models.
- :class:`ProviderConfig`, :class:`OllamaProviderConfig`,
  :class:`OpenAIProviderConfig`, :class:`ChatModelConfig`,
  :class:`EmbeddingModelConfig`, and :class:`ModelDescriptor` — immutable,
  strictly typed configuration and metadata models.
"""

from __future__ import annotations

from . import ollama, openai
from .base import (
    ChatModelConfig,
    ConfigT,
    EmbeddingModelConfig,
    LLMProvider,
    LLMProviderError,
    ModelDescriptor,
    ProviderCapability,
    ProviderConfig,
    ProviderConfigurationError,
    ProviderDependencyError,
    ProviderNotRegisteredError,
)
from .factory import AnyProviderConfig, LLMProviderFactory, default_factory
from .ollama import InstalledModel, OllamaProvider, OllamaProviderConfig
from .openai import OpenAIProvider, OpenAIProviderConfig

__all__ = [
    "AnyProviderConfig",
    "ChatModelConfig",
    "ConfigT",
    "EmbeddingModelConfig",
    "InstalledModel",
    "LLMProvider",
    "LLMProviderError",
    "LLMProviderFactory",
    "ModelDescriptor",
    "OllamaProvider",
    "OllamaProviderConfig",
    "OpenAIProvider",
    "OpenAIProviderConfig",
    "ProviderCapability",
    "ProviderConfig",
    "ProviderConfigurationError",
    "ProviderDependencyError",
    "ProviderNotRegisteredError",
    "default_factory",
    "ollama",
    "openai",
]
