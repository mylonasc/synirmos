import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from synirmos.core.models import LLMSettings
from synirmos.integrations.llm_providers import ollama, openai
from synirmos.processing.enrichment import EnrichmentConsentError, build_chat_model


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
    with pytest.raises(EnrichmentConsentError):
        build_chat_model(settings)
    assert chat.call_count == 1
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
