"""Lazy factories for the optional LangChain Ollama provider."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain_ollama import ChatOllama, OllamaEmbeddings

_MISSING = "langchain-ollama is not installed; install synirmos[ollama]"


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
