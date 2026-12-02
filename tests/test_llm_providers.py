import sys
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from pydantic import ValidationError

from synirmos.core.models import LLMSettings
from synirmos.integrations.llm_providers import ollama, openai
from synirmos.processing.agentic import build_chat_model


@pytest.mark.parametrize(
    ("provider", "package", "chat_name", "embedding_name", "retry_options"),
    [
        (openai, "langchain_openai", "ChatOpenAI", "OpenAIEmbeddings", {"max_retries": 0}),
        (ollama, "langchain_ollama", "ChatOllama", "OllamaEmbeddings", {}),
    ],
)
def test_wrappers_forward_configuration(
    monkeypatch, provider, package, chat_name, embedding_name, retry_options
):
    chat, embed = Mock(), Mock()
    monkeypatch.setitem(
        sys.modules, package, SimpleNamespace(**{chat_name: chat, embedding_name: embed})
    )
    assert provider.build_chat_model("chat", base_url="http://localhost") is chat.return_value
    chat.assert_called_once_with(model="chat", base_url="http://localhost")
    assert (
        provider.build_embedding_model("embed", base_url="http://localhost") is embed.return_value
    )
    embed.assert_called_once_with(model="embed", base_url="http://localhost")

    settings = LLMSettings(provider=provider.__name__.split(".")[-1], model="chat")
    # The factory itself is consent-free: access control lives with the
    # caller (the Enricher still enforces its own consent gate).
    assert build_chat_model(settings) is chat.return_value
    enabled = settings.model_copy(update={"enabled": True, "privacy_consent": True})
    assert build_chat_model(enabled) is chat.return_value
    assert chat.call_args.kwargs == {"model": "chat", "temperature": 0.0, **retry_options}


@pytest.mark.parametrize("provider", [openai, ollama])
def test_optional_dependencies_report_install_hint(monkeypatch, provider):
    name = provider.__name__.split(".")[-1]
    monkeypatch.setitem(sys.modules, f"langchain_{name}", None)
    for build in (provider.build_chat_model, provider.build_embedding_model):
        with pytest.raises(ImportError, match=rf"synirmos\[{name}\]"):
            build("unused")


def test_real_provider_construction_without_a_server():
    openai_api = pytest.importorskip("langchain_openai")
    ollama_api = pytest.importorskip("langchain_ollama")
    assert isinstance(openai.build_chat_model("chat", api_key="unused"), openai_api.ChatOpenAI)
    assert isinstance(
        openai.build_embedding_model("embed", api_key="unused"), openai_api.OpenAIEmbeddings
    )
    assert isinstance(ollama.build_chat_model("chat"), ollama_api.ChatOllama)
    assert isinstance(ollama.build_embedding_model("embed"), ollama_api.OllamaEmbeddings)


def test_ollama_discovers_installed_model_revisions(monkeypatch):
    models = [
        {"name": "team/embed:latest", "digest": "a" * 64, "capabilities": ["embedding"]},
        {"name": "chat:v1", "digest": "b" * 64, "capabilities": ["completion"]},
        {"name": "legacy:latest", "digest": "c" * 64},
    ]
    response = httpx.Response(
        200, json={"models": models}, request=httpx.Request("GET", "http://test")
    )
    get = Mock(return_value=response)
    monkeypatch.setattr(ollama.httpx, "get", get)
    assert len(ollama.list_installed_models()) == 3
    entry = ollama.get_installed_model(
        "team/embed", base_url="http://test:1234/", timeout=3, require_capability="embedding"
    )
    get.assert_called_with("http://test:1234/api/tags", timeout=3)
    assert entry.name == "team/embed:latest" and entry.digest == "a" * 64
    assert entry.capabilities == ("embedding",)
    assert ollama.get_installed_model("legacy", require_capability="embedding").capabilities is None
    with pytest.raises(ValueError, match="does not advertise 'embedding'"):
        ollama.get_installed_model("chat:v1", require_capability="embedding")
    with pytest.raises(ValueError, match="not installed"):
        ollama.get_installed_model("missing")


def test_ollama_discovery_does_not_invent_a_revision(monkeypatch):
    request = httpx.Request("GET", "http://test/api/tags")
    get = Mock(return_value=httpx.Response(503, request=request))
    monkeypatch.setattr(ollama.httpx, "get", get)
    with pytest.raises(httpx.HTTPStatusError):
        ollama.list_installed_models()
    get.return_value = httpx.Response(200, json={"models": [{"name": "embed"}]}, request=request)
    with pytest.raises(ValidationError, match="digest"):
        ollama.get_installed_model("embed")
