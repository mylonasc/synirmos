"""Lazy factories for the optional LangChain OpenAI provider."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain_openai import ChatOpenAI, OpenAIEmbeddings

_MISSING = "langchain-openai is not installed; install synirmos[openai]"


def build_chat_model(model: str, **options: Any) -> "ChatOpenAI":
    """Forward chat configuration to LangChain without invoking the model."""
    try:
        from langchain_openai import ChatOpenAI
    except ImportError as exc:
        raise ImportError(_MISSING) from exc
    return ChatOpenAI(model=model, **options)


def build_embedding_model(model: str, **options: Any) -> "OpenAIEmbeddings":
    """Forward embedding configuration to LangChain without embedding text."""
    try:
        from langchain_openai import OpenAIEmbeddings
    except ImportError as exc:
        raise ImportError(_MISSING) from exc
    return OpenAIEmbeddings(model=model, **options)
