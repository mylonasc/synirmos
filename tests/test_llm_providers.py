"""Unit tests for the OOP LLM provider interface, implementations, and factory."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any, ClassVar, Literal
from unittest.mock import Mock

import httpx
import pytest
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from pydantic import SecretStr, ValidationError

from synirmos.core.contracts import ArtifactSpec, json_fingerprint
from synirmos.core.models import LLMSettings
from synirmos.integrations.llm_providers import (
    ChatModelConfig,
    EmbeddingModelConfig,
    LLMProvider,
    LLMProviderError,
    LLMProviderFactory,
    ModelDescriptor,
    OllamaProvider,
    OllamaProviderConfig,
    OpenAIProvider,
    OpenAIProviderConfig,
    ProviderCapability,
    ProviderConfig,
    ProviderConfigurationError,
    ProviderDependencyError,
    ProviderNotRegisteredError,
    default_factory,
    ollama,
    openai,
)
from synirmos.integrations.llm_providers.ontology_induction import (
    induction_chat_backend,
    induction_chat_backend_from_provider,
)
from synirmos.processing.agentic import AgentModelError, build_chat_model

_PROJECTION = ArtifactSpec(
    implementation="test:projection",
    implementation_version="1",
    config_fingerprint=json_fingerprint({}),
)


class _DummyEmbeddings(Embeddings):
    """Minimal in-memory LangChain Embeddings implementation for unit tests."""

    def __init__(self, dimension: int = 4) -> None:
        self.dimension = dimension

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        del text
        return [1.0] + [0.0] * (self.dimension - 1)


class _CustomProviderConfig(ProviderConfig):
    provider: Literal["custom"] = "custom"
    tag: str = "v1"

    def public_options(self) -> dict[str, Any]:
        return {"tag": self.tag}


class _CustomProvider(LLMProvider[_CustomProviderConfig]):
    provider_name: ClassVar[str] = "custom"
    config_type: ClassVar[type[ProviderConfig]] = _CustomProviderConfig
    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset(
        {"chat", "embeddings", "json_mode"}
    )

    def __init__(self, config: _CustomProviderConfig | None = None) -> None:
        super().__init__(config)
        self.last_chat_config: ChatModelConfig | None = None
        self.last_embedding_config: EmbeddingModelConfig | None = None

    def _create_chat_model(self, config: ChatModelConfig) -> BaseChatModel:
        self.last_chat_config = config
        return GenericFakeChatModel(messages=iter([AIMessage(content='{"ok": true}')]))

    def _create_embedding_model(self, config: EmbeddingModelConfig) -> Embeddings:
        self.last_embedding_config = config
        return _DummyEmbeddings(dimension=config.dimensions or 4)


class _ChatOnlyConfig(ProviderConfig):
    provider: Literal["chat-only"] = "chat-only"


class _ChatOnlyProvider(LLMProvider[_ChatOnlyConfig]):
    provider_name: ClassVar[str] = "chat-only"
    config_type: ClassVar[type[ProviderConfig]] = _ChatOnlyConfig
    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset({"chat"})

    def _create_chat_model(self, config: ChatModelConfig) -> BaseChatModel:
        del config
        return GenericFakeChatModel(messages=iter([AIMessage(content="ok")]))

    def _create_embedding_model(self, config: EmbeddingModelConfig) -> Embeddings:
        raise AssertionError("unreachable")


class _EmbedOnlyConfig(ProviderConfig):
    provider: Literal["embed-only"] = "embed-only"


class _EmbedOnlyProvider(LLMProvider[_EmbedOnlyConfig]):
    provider_name: ClassVar[str] = "embed-only"
    config_type: ClassVar[type[ProviderConfig]] = _EmbedOnlyConfig
    capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset({"embeddings"})

    def _create_chat_model(self, config: ChatModelConfig) -> BaseChatModel:
        raise AssertionError("unreachable")

    def _create_embedding_model(self, config: EmbeddingModelConfig) -> Embeddings:
        return _DummyEmbeddings(dimension=config.dimensions or 4)


# ---------------------------------------------------------------------------
# Backwards-compatible module wrappers & LangChain construction
# ---------------------------------------------------------------------------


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
        with pytest.raises(ProviderDependencyError, match=rf"synirmos\[{name}\]") as caught:
            build("unused")
        assert isinstance(caught.value, ImportError)
        assert caught.value.provider == name
        assert caught.value.extra == name


def test_real_provider_construction_without_a_server():
    openai_api = pytest.importorskip("langchain_openai")
    ollama_api = pytest.importorskip("langchain_ollama")
    assert isinstance(openai.build_chat_model("chat", api_key="unused"), openai_api.ChatOpenAI)
    assert isinstance(
        openai.build_embedding_model("embed", api_key="unused"), openai_api.OpenAIEmbeddings
    )
    assert isinstance(ollama.build_chat_model("chat"), ollama_api.ChatOllama)
    assert isinstance(ollama.build_embedding_model("embed"), ollama_api.OllamaEmbeddings)

    factory = LLMProviderFactory.default()
    oa_provider = factory.create_provider(OpenAIProviderConfig(api_key=SecretStr("unused")))
    ol_provider = factory.create_provider(OllamaProviderConfig(num_gpu=0))
    assert isinstance(oa_provider.build_chat_model("gpt-4.1-mini"), openai_api.ChatOpenAI)
    assert isinstance(
        oa_provider.build_embedding_model(
            EmbeddingModelConfig(model="text-embedding-3-small", dimensions=16)
        ),
        openai_api.OpenAIEmbeddings,
    )
    assert isinstance(ol_provider.build_chat_model("qwen3:8b"), ollama_api.ChatOllama)
    assert isinstance(
        ol_provider.build_embedding_model(
            EmbeddingModelConfig(model="qwen3-embedding:latest", dimensions=16)
        ),
        ollama_api.OllamaEmbeddings,
    )


# ---------------------------------------------------------------------------
# Ollama catalog discovery
# ---------------------------------------------------------------------------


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

    provider = OllamaProvider(OllamaProviderConfig(base_url="http://test:1234/", timeout=4.5))
    assert len(provider.list_installed_models()) == 3
    get.assert_called_with("http://test:1234/api/tags", timeout=4.5)
    descriptor = provider.resolve_model("team/embed", require_capability="embedding")
    assert descriptor == ModelDescriptor(
        provider="ollama",
        name="team/embed:latest",
        revision="a" * 64,
        capabilities=("embedding",),
    )
    with pytest.raises(ProviderConfigurationError, match="must not be blank"):
        provider.resolve_model("   ")


def test_ollama_discovery_does_not_invent_a_revision(monkeypatch):
    request = httpx.Request("GET", "http://test/api/tags")
    get = Mock(return_value=httpx.Response(503, request=request))
    monkeypatch.setattr(ollama.httpx, "get", get)
    with pytest.raises(httpx.HTTPStatusError):
        ollama.list_installed_models()
    get.return_value = httpx.Response(200, json={"models": [{"name": "embed"}]}, request=request)
    with pytest.raises(ValidationError, match="digest"):
        ollama.get_installed_model("embed")


# ---------------------------------------------------------------------------
# Portable config models, secret hygiene, and fingerprinting
# ---------------------------------------------------------------------------


def test_provider_and_model_config_validation_and_fingerprints():
    cfg = ProviderConfig(provider="demo", base_url="https://example.com/v1/")
    assert cfg.base_url == "https://example.com/v1"
    assert cfg.public_options() == {}

    with pytest.raises(ValidationError, match="HTTP"):
        ProviderConfig(provider="demo", base_url="ftp://example.com")

    chat_cfg = ChatModelConfig(
        model="m-1",
        temperature=0.2,
        max_tokens=512,
        top_p=0.9,
        seed=7,
        json_mode=True,
        extra_options={
            "keep_alive": 60,
            "api_key": SecretStr("top-secret"),
            "runtime_obj": object(),
            "custom_list": [1, SecretStr("hidden"), {"nested": "ok", "timeout": 9}],
            "none_flag": None,
        },
    )
    assert chat_cfg.with_extra_options({}) is chat_cfg
    merged = chat_cfg.with_extra_options({"top_k": 40})
    assert merged.extra_options["top_k"] == 40
    assert "top_k" not in chat_cfg.extra_options
    payload = chat_cfg.fingerprint_payload()
    assert payload["temperature"] == 0.2
    assert payload["max_tokens"] == 512
    assert payload["json_mode"] is True
    assert "api_key" not in payload["extra_options"]
    assert "keep_alive" not in payload["extra_options"]
    assert "runtime_obj" not in payload["extra_options"]
    assert payload["extra_options"]["custom_list"] == [1, {"nested": "ok"}]
    assert chat_cfg.options_fingerprint() == json_fingerprint(payload)

    emb_cfg = EmbeddingModelConfig(model="e-1", dimensions=128)
    assert emb_cfg.with_extra_options({}) is emb_cfg
    assert emb_cfg.with_extra_options({"batch": 8}).extra_options["batch"] == 8
    assert emb_cfg.options_fingerprint() == json_fingerprint({"dimensions": 128})


def test_openai_config_keeps_api_key_out_of_repr_and_fingerprints():
    secret_a = "sk-secret-value-alpha-12345"
    secret_b = "sk-secret-value-beta-67890"
    provider_a = OpenAIProvider(OpenAIProviderConfig(api_key=SecretStr(secret_a), timeout=10.0))
    provider_b = OpenAIProvider(OpenAIProviderConfig(api_key=SecretStr(secret_b), timeout=99.0))

    assert secret_a not in repr(provider_a)
    assert secret_a not in repr(provider_a.config)
    assert provider_a.config.public_options() == {}

    chat_cfg = ChatModelConfig(model="gpt-4.1-mini", temperature=0.0, max_tokens=256)
    emb_cfg = EmbeddingModelConfig(model="text-embedding-3-small", dimensions=256)
    assert provider_a.chat_options_fingerprint(chat_cfg) == provider_b.chat_options_fingerprint(
        chat_cfg
    )
    assert provider_a.embedding_options_fingerprint(
        emb_cfg
    ) == provider_b.embedding_options_fingerprint(emb_cfg)


def test_portable_chat_and_embedding_option_translation(monkeypatch):
    chat_ollama, embed_ollama = Mock(), Mock()
    chat_openai, embed_openai = Mock(), Mock()
    monkeypatch.setitem(
        sys.modules,
        "langchain_ollama",
        SimpleNamespace(ChatOllama=chat_ollama, OllamaEmbeddings=embed_ollama),
    )
    monkeypatch.setitem(
        sys.modules,
        "langchain_openai",
        SimpleNamespace(ChatOpenAI=chat_openai, OpenAIEmbeddings=embed_openai),
    )

    chat_cfg = ChatModelConfig(
        model="shared-chat",
        temperature=0.1,
        max_tokens=300,
        top_p=0.85,
        seed=42,
        timeout=25.0,
        json_mode=True,
    )
    embed_cfg = EmbeddingModelConfig(model="shared-embed", dimensions=64, timeout=30.0)

    ol = OllamaProvider(
        OllamaProviderConfig(
            base_url="http://127.0.0.1:11434/",
            num_gpu=0,
            num_ctx=4096,
            keep_alive=0,
            default_headers={"X-App": "synirmos"},
            client_kwargs={"trust_env": False},
        )
    )
    ol.build_chat_model(chat_cfg, client_kwargs={"follow_redirects": False})
    assert chat_ollama.call_args.kwargs == {
        "model": "shared-chat",
        "base_url": "http://127.0.0.1:11434",
        "temperature": 0.1,
        "num_predict": 300,
        "top_p": 0.85,
        "seed": 42,
        "format": "json",
        "num_gpu": 0,
        "num_ctx": 4096,
        "keep_alive": 0,
        "client_kwargs": {
            "trust_env": False,
            "timeout": 25.0,
            "headers": {"X-App": "synirmos"},
            "follow_redirects": False,
        },
    }
    ol.build_embedding_model(embed_cfg)
    assert embed_ollama.call_args.kwargs == {
        "model": "shared-embed",
        "base_url": "http://127.0.0.1:11434",
        "dimensions": 64,
        "num_gpu": 0,
        "num_ctx": 4096,
        "keep_alive": 0,
        "client_kwargs": {
            "trust_env": False,
            "timeout": 30.0,
            "headers": {"X-App": "synirmos"},
        },
    }

    oa = OpenAIProvider(
        OpenAIProviderConfig(
            base_url="https://api.example.test/v1/",
            api_key=SecretStr("sk-test"),
            organization="org-1",
            default_headers={"X-App": "synirmos"},
            max_retries=2,
        )
    )
    oa.build_chat_model(chat_cfg, model_kwargs={"user": "u1"})
    assert chat_openai.call_args.kwargs == {
        "model": "shared-chat",
        "base_url": "https://api.example.test/v1",
        "api_key": "sk-test",
        "organization": "org-1",
        "default_headers": {"X-App": "synirmos"},
        "timeout": 25.0,
        "max_retries": 2,
        "temperature": 0.1,
        "max_tokens": 300,
        "top_p": 0.85,
        "seed": 42,
        "model_kwargs": {"user": "u1", "response_format": {"type": "json_object"}},
    }
    oa.build_embedding_model(embed_cfg)
    assert embed_openai.call_args.kwargs == {
        "model": "shared-embed",
        "base_url": "https://api.example.test/v1",
        "api_key": "sk-test",
        "organization": "org-1",
        "default_headers": {"X-App": "synirmos"},
        "timeout": 30.0,
        "max_retries": 2,
        "dimensions": 64,
    }


# ---------------------------------------------------------------------------
# Base class guards, indexer config, and capability checks
# ---------------------------------------------------------------------------


def test_base_provider_validation_and_capabilities():
    with pytest.raises(TypeError):
        LLMProvider()  # type: ignore[abstract]

    with pytest.raises(ProviderConfigurationError, match="expects OllamaProviderConfig"):
        OllamaProvider(OpenAIProviderConfig())  # type: ignore[arg-type]

    class _MismatchedProvider(LLMProvider[ProviderConfig]):
        provider_name: ClassVar[str] = "expected"
        config_type: ClassVar[type[ProviderConfig]] = ProviderConfig

        def _create_chat_model(self, config: ChatModelConfig) -> BaseChatModel:
            raise AssertionError("unreachable")

        def _create_embedding_model(self, config: EmbeddingModelConfig) -> Embeddings:
            raise AssertionError("unreachable")

    with pytest.raises(ProviderConfigurationError, match="handles provider 'expected'"):
        _MismatchedProvider(ProviderConfig(provider="other"))

    chat_only = _ChatOnlyProvider()
    assert chat_only.is_available() is True
    assert chat_only.supports("chat") is True
    assert chat_only.supports("embeddings") is False
    with pytest.raises(ProviderConfigurationError, match="does not support embedding"):
        chat_only.build_embedding_model("embed")

    embed_only = _EmbedOnlyProvider()
    with pytest.raises(ProviderConfigurationError, match="does not support chat"):
        embed_only.build_chat_model("chat")

    custom = _CustomProvider()
    with pytest.raises(ProviderConfigurationError, match="Expected ChatModelConfig or str"):
        custom.build_chat_model(123)  # type: ignore[arg-type]
    with pytest.raises(ProviderConfigurationError):
        custom.build_chat_model("   ")
    with pytest.raises(ProviderConfigurationError, match="Expected EmbeddingModelConfig or str"):
        custom.build_embedding_model(123)  # type: ignore[arg-type]
    with pytest.raises(ProviderConfigurationError):
        custom.build_embedding_model("   ")
    with pytest.raises(ProviderConfigurationError, match="Settings target provider"):
        custom.build_chat_model_from_settings(LLMSettings(provider="openai", model="gpt-4.1-mini"))

    assert custom.resolve_model("  m-v1  ") == ModelDescriptor(
        provider="custom", name="m-v1", revision="m-v1"
    )
    with pytest.raises(ProviderConfigurationError, match="must not be blank"):
        custom.resolve_model("   ")
    with pytest.raises(ProviderConfigurationError, match="does not support model catalog"):
        custom.list_models()


def test_polymorphic_list_models_for_ollama_and_openai(monkeypatch):
    # Ollama list_models returns ModelDescriptor entries from /api/tags.
    ol_response = httpx.Response(
        200,
        json={"models": [{"name": "qwen3:8b", "digest": "a" * 64, "capabilities": ["tools"]}]},
        request=httpx.Request("GET", "http://127.0.0.1:11434/api/tags"),
    )
    monkeypatch.setattr(ollama.httpx, "get", Mock(return_value=ol_response))
    ol_provider = OllamaProvider()
    assert ol_provider.list_models() == (
        ModelDescriptor(
            provider="ollama", name="qwen3:8b", revision="a" * 64, capabilities=("tools",)
        ),
    )

    # OpenAI / Strata list_models sends Bearer auth + org header and parses standard & variant shapes.
    seen: list[dict[str, Any]] = []

    class _FakeClient:
        def __init__(self, *, timeout, trust_env, follow_redirects) -> None:
            seen.append(
                {
                    "timeout": timeout,
                    "trust_env": trust_env,
                    "follow_redirects": follow_redirects,
                }
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get(self, url, *, headers=None):
            seen[-1]["url"] = url
            seen[-1]["headers"] = dict(headers or {})
            return next(responses)

    responses = iter(
        [
            httpx.Response(
                200,
                json={"object": "list", "data": [{"id": "strata-chat"}, {"id": "gpt-4.1-mini"}]},
                request=httpx.Request("GET", "http://127.0.0.1:8080/v1/models"),
            ),
            httpx.Response(
                200,
                json={"models": [{"name": "proxy-b"}, "proxy-a"]},
                request=httpx.Request("GET", "https://api.openai.com/v1/models"),
            ),
            httpx.Response(
                200,
                json=[{"id": "bare-model"}],
                request=httpx.Request("GET", "http://localhost:9000/v1/models"),
            ),
            httpx.Response(
                200,
                json={"unexpected": True},
                request=httpx.Request("GET", "https://api.openai.com/v1/models"),
            ),
            httpx.Response(
                200,
                content=b"not-json",
                request=httpx.Request("GET", "https://api.openai.com/v1/models"),
            ),
        ]
    )
    monkeypatch.setattr(openai.httpx, "Client", _FakeClient)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")

    strata = OpenAIProvider(
        OpenAIProviderConfig(
            base_url="http://127.0.0.1:8080/v1",
            api_key=SecretStr("sk-strata"),
            organization="org-local",
            timeout=12.0,
        )
    )
    assert strata.list_models() == (
        ModelDescriptor(provider="openai", name="gpt-4.1-mini", revision="gpt-4.1-mini"),
        ModelDescriptor(provider="openai", name="strata-chat", revision="strata-chat"),
    )
    assert seen[0]["url"] == "http://127.0.0.1:8080/v1/models"
    assert seen[0]["headers"]["Authorization"] == "Bearer sk-strata"
    assert seen[0]["headers"]["OpenAI-Organization"] == "org-local"
    assert seen[0]["trust_env"] is False

    hosted = OpenAIProvider()
    assert [m.name for m in hosted.list_models()] == ["proxy-a", "proxy-b"]
    assert seen[1]["url"] == "https://api.openai.com/v1/models"
    assert seen[1]["headers"]["Authorization"] == "Bearer sk-from-env"
    assert seen[1]["trust_env"] is True

    bare = OpenAIProvider(OpenAIProviderConfig(base_url="http://localhost:9000/v1"))
    assert [m.name for m in bare.list_models()] == ["bare-model"]

    with pytest.raises(LLMProviderError, match="no 'data' list"):
        hosted.list_models()
    with pytest.raises(LLMProviderError, match="Invalid JSON"):
        hosted.list_models()


def test_build_indexer_config_validates_dimensions_and_descriptor():
    provider = _CustomProvider(_CustomProviderConfig(tag="v2"))
    embed_cfg = EmbeddingModelConfig(model="custom-embed", dimensions=16)

    recipe = provider.build_indexer_config(embed_cfg, projection=_PROJECTION)
    assert recipe.provider == "custom"
    assert recipe.model == "custom-embed"
    assert recipe.model_revision == "custom-embed"
    assert recipe.dimension == 16
    assert recipe.model_options_fingerprint == provider.embedding_options_fingerprint(embed_cfg)

    descriptor = ModelDescriptor(provider="custom", name="custom-embed:v2", revision="rev-42")
    pinned = provider.build_indexer_config(
        embed_cfg,
        dimension=16,
        descriptor=descriptor,
        projection=_PROJECTION,
        vector_search="ann",
    )
    assert pinned.model == "custom-embed:v2"
    assert pinned.model_revision == "rev-42"
    assert pinned.vector_search == "ann"

    with pytest.raises(ProviderConfigurationError, match="disagrees"):
        provider.build_indexer_config(embed_cfg, dimension=32, projection=_PROJECTION)
    with pytest.raises(ProviderConfigurationError, match="explicit embedding dimension"):
        provider.build_indexer_config("custom-embed", projection=_PROJECTION)
    with pytest.raises(ProviderConfigurationError, match="belongs to provider"):
        provider.build_indexer_config(
            embed_cfg,
            descriptor=ModelDescriptor(provider="ollama", name="x", revision="y"),
            projection=_PROJECTION,
        )


# ---------------------------------------------------------------------------
# LLMProviderFactory tests
# ---------------------------------------------------------------------------


def test_factory_registration_and_isolation():
    factory = LLMProviderFactory.default()
    assert factory.registered_providers() == ("ollama", "openai")
    assert factory.is_registered("OLLAMA") is True
    assert factory.is_registered("") is False
    assert factory.config_type_for("ollama") is OllamaProviderConfig
    assert factory.config_type_for("openai") is OpenAIProviderConfig

    factory.register(_CustomProvider)
    assert factory.registered_providers() == ("custom", "ollama", "openai")
    # Default global factory must remain untouched.
    assert "custom" not in default_factory.registered_providers()
    assert "custom" in factory.available_providers()

    with pytest.raises(ProviderConfigurationError, match="already registered"):
        factory.register(_CustomProvider)
    factory.register(_CustomProvider, replace=True)

    factory.unregister("custom")
    assert not factory.is_registered("custom")
    with pytest.raises(ProviderNotRegisteredError) as caught:
        factory.unregister("custom")
    assert caught.value.provider == "custom"
    assert caught.value.registered == ("ollama", "openai")

    with pytest.raises(ProviderConfigurationError, match="concrete subclass"):
        factory.register(LLMProvider)  # type: ignore[arg-type]
    with pytest.raises(ProviderConfigurationError, match="concrete subclass"):
        factory.register("not-a-class")  # type: ignore[arg-type]

    class _BadConfigProvider(LLMProvider[ProviderConfig]):
        provider_name: ClassVar[str] = "bad"
        config_type: ClassVar[Any] = dict

        def _create_chat_model(self, config: ChatModelConfig) -> BaseChatModel:
            raise AssertionError("unreachable")

        def _create_embedding_model(self, config: EmbeddingModelConfig) -> Embeddings:
            raise AssertionError("unreachable")

    with pytest.raises(ProviderConfigurationError, match="ProviderConfig subclass"):
        factory.register(_BadConfigProvider)


def test_factory_config_parsing_and_model_creation():
    factory = LLMProviderFactory.default()
    factory.register(_CustomProvider)

    # 1. Typed ProviderConfig (with and without overrides)
    p1 = factory.create_provider(_CustomProviderConfig(tag="alpha"))
    assert isinstance(p1, _CustomProvider) and p1.config.tag == "alpha"
    p2 = factory.create_provider(_CustomProviderConfig(tag="alpha"), tag="beta")
    assert isinstance(p2, _CustomProvider) and p2.config.tag == "beta"

    # 2. Dict/Mapping (e.g. loaded from TOML/JSON)
    p3 = factory.create_provider({"provider": "CUSTOM", "tag": "from-dict"})
    assert isinstance(p3, _CustomProvider) and p3.config.tag == "from-dict"

    # 3. Provider name string + overrides
    p4 = factory.create_provider("custom", tag="from-str")
    assert isinstance(p4, _CustomProvider) and p4.config.tag == "from-str"

    # 4. Convenience chat and embedding construction
    chat = factory.create_chat_model("custom", ChatModelConfig(model="c1", temperature=0.3))
    assert isinstance(chat, BaseChatModel)
    embedder = factory.create_embedding_model(
        "custom",
        EmbeddingModelConfig(model="e1", dimensions=8),
        provider_options={"tag": "emb"},
    )
    assert len(embedder.embed_query("hello")) == 8

    # 5. Settings-based creation through both factory and processing.agentic.build_chat_model
    settings = LLMSettings(provider="custom", model="c2", temperature=0.4)
    built = build_chat_model(settings, factory=factory, provider_config={"provider": "custom"})
    assert isinstance(built, BaseChatModel)

    # Error paths
    with pytest.raises(ProviderNotRegisteredError):
        factory.create_provider("unknown")
    with pytest.raises(ProviderConfigurationError, match="non-blank 'provider'"):
        factory.parse_config({})
    with pytest.raises(ProviderConfigurationError, match="Invalid configuration"):
        factory.parse_config({"provider": "custom", "unknown_field": 1})
    with pytest.raises(ProviderConfigurationError, match="requires _CustomProviderConfig"):
        factory.parse_config(ProviderConfig(provider="custom"))
    with pytest.raises(ProviderConfigurationError, match="ProviderConfig, Mapping, or str"):
        factory.parse_config(42)  # type: ignore[arg-type]
    with pytest.raises(ProviderConfigurationError, match="disagrees|targets"):
        factory.create_chat_model_from_settings(
            LLMSettings(provider="ollama", model="m"),
            provider_config=_CustomProviderConfig(),
        )
    with pytest.raises(AgentModelError, match="targets"):
        build_chat_model(
            LLMSettings(provider="ollama", model="m"),
            factory=factory,
            provider_config=_CustomProviderConfig(),
        )


def test_agentic_build_chat_model_wraps_unexpected_backend_error():
    class _BrokenProvider(_CustomProvider):
        provider_name: ClassVar[str] = "broken"

        class _BrokenConfig(ProviderConfig):
            provider: Literal["broken"] = "broken"

        config_type: ClassVar[type[ProviderConfig]] = _BrokenConfig

        def _create_chat_model(self, config: ChatModelConfig) -> BaseChatModel:
            raise RuntimeError("boom")

    factory = LLMProviderFactory((_BrokenProvider,))
    with pytest.raises(AgentModelError, match="Could not construct broken chat model"):
        build_chat_model(LLMSettings(provider="broken", model="m"), factory=factory)


def test_ontology_induction_backend_from_provider():
    provider = _CustomProvider()
    backend = induction_chat_backend_from_provider(provider, "induce-v1")
    assert provider.last_chat_config is not None
    assert provider.last_chat_config.json_mode is True
    assert backend("propose", 1024) == b'{"ok": true}'

    direct_model = GenericFakeChatModel(
        messages=iter([AIMessage(content=[{"type": "text", "text": '{"a": 1}'}])])
    )
    assert induction_chat_backend(direct_model)("req", 1024) == b'{"a": 1}'
    assert isinstance(LLMProviderError(), RuntimeError)
