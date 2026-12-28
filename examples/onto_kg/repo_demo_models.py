"""Explicit OpenAI-compatible providers for the demo; credentials never enter manifests."""

import os
from dataclasses import dataclass
from typing import Any


@dataclass
class RepoEmbeddings:
    client: Any
    model: str
    base_url: str
    dimensions: int | None
    provider = "openai-compatible"

    def embed_documents(self, texts: list[str], /) -> list[list[float]]:
        return self.client.embed_documents(texts)

    def embed_query(self, text: str, /) -> list[float]:
        return self.client.embed_query(text)


def openai_embeddings(model: str, dimensions: int | None = None) -> RepoEmbeddings:
    try:
        from langchain_openai import OpenAIEmbeddings
    except ImportError as exc:
        raise ValueError("Install Synirmos with --extra openai for provider embeddings") from exc
    base = os.getenv("REPO_EMBEDDING_BASE_URL") or os.getenv("OPENAI_BASE_URL")
    options: dict[str, Any] = {
        "model": model,
        "request_timeout": 30,
        "max_retries": 1,
        "chunk_size": 128,
        "check_embedding_ctx_length": False,
    }
    if base:
        options["base_url"] = base
    if key := os.getenv("REPO_EMBEDDING_API_KEY"):
        options["api_key"] = key
    if dimensions is not None:
        options["dimensions"] = dimensions
    return RepoEmbeddings(
        OpenAIEmbeddings(**options), model, base or "https://api.openai.com/v1", dimensions
    )


def openai_chat(model: str, *, timeout: int = 35):
    try:
        from langchain_openai import ChatOpenAI
    except ImportError as exc:
        raise ValueError("Install Synirmos with --extra openai to run agentic QA") from exc
    options: dict[str, Any] = {"model": model, "timeout": timeout, "max_retries": 1}
    if base := os.getenv("REPO_CHAT_BASE_URL") or os.getenv("OPENAI_BASE_URL"):
        options["base_url"] = base
    if key := os.getenv("REPO_CHAT_API_KEY"):
        options["api_key"] = key
    return ChatOpenAI(**options)
