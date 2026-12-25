"""Probing-ground tests for provider-agnostic LanceDB embeddings and JERE extraction.

These tests verify the architectural decoupling goal directly:
    1. Swapping the LanceDB embedding backend between ``OllamaProvider``,
       ``OpenAIProvider``, and a custom registered ``LLMProvider`` through the
       same provider-agnostic ``LanceDBHybridIndex.create_indexer`` seam.
    2. Swapping the JERE extraction LLM between ``OllamaProvider``,
       ``OpenAIProvider``, and a custom registered ``LLMProvider`` through the
       same provider-agnostic ``JereExtractor.from_provider`` seam, including
       real tool calls, byte-verified evidence spans, closed-schema validation,
       and isolated cache/provenance lineage.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any, ClassVar, Literal

import pytest
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import SecretStr

from synirmos.core.budgets import BudgetLedger
from synirmos.core.context import ExposureSet
from synirmos.core.contracts import SourceKey, json_fingerprint
from synirmos.core.documents import TextDocument
from synirmos.core.extraction import ExtractionOperation, ExtractionProfile
from synirmos.core.graph import (
    ApprovalStatus,
    ScopeGrant,
    ScopeRequest,
    SnapshotPin,
    Visibility,
)
from synirmos.core.models import Budgets, LLMSettings
from synirmos.core.temporal import ReadPoint, RevisionTiming, ValidInterval
from synirmos.embeddings.hash import hash_embedding
from synirmos.extraction.agentic import JereExtractor
from synirmos.extraction.fakes import FakeChatMessage, FakeToolCall, scripted_chat_model
from synirmos.extraction.profiles import propose_and_validate
from synirmos.extraction.schema import ExtractionSchema
from synirmos.extraction.subjects import subject_for_span
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.integrations.llm_providers import (
    ChatModelConfig,
    EmbeddingModelConfig,
    LLMProvider,
    LLMProviderFactory,
    ModelDescriptor,
    OllamaProviderConfig,
    OpenAIProviderConfig,
    ProviderCapability,
    ProviderConfig,
    ProviderConfigurationError,
)
from synirmos.parsing.text import TextParser
from synirmos.processing.agentic import AgentCache, JereLimits, ProposerVocabulary
from synirmos.sources.text_document import capture_text
from synirmos.storage.hybrid import HybridVectorGraphStore
from tests.test_retrieval_policy import curated_graph
from tests.test_retrieval_policy import store as store_fixture

graph_store = store_fixture

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
DIGEST = "b" * 64
SUBJECT_TEXT = "Ada Vale works at the Polar Observatory in Oslo."
SCHEMA = ExtractionSchema(
    allowed_classes=("onto:Person", "onto:Organization"),
    allowed_predicates=("onto:worksAt",),
    domains={"onto:worksAt": ("onto:Person",)},
    ranges={"onto:worksAt": ("onto:Organization",)},
)
PROPOSAL_PAYLOAD = {
    "entities": [
        {
            "key": "ada",
            "name": "Ada Vale",
            "class_id": "onto:Person",
            "evidence_quotes": ["Ada Vale"],
        },
        {
            "key": "obs",
            "name": "Polar Observatory",
            "class_id": "onto:Organization",
            "evidence_quotes": ["Polar Observatory"],
        },
    ],
    "relations": [
        {
            "source": "ada",
            "target": "obs",
            "predicate_id": "onto:worksAt",
            "evidence_quotes": ["Ada Vale works at the Polar Observatory"],
        }
    ],
}


def _deterministic_vector(text: str, dimension: int) -> list[float]:
    raw = list(hash_embedding(text, dimension=dimension))
    norm = math.hypot(*raw)
    return [value / norm for value in raw]


def _operation_for_text(
    extractor: JereExtractor,
) -> tuple[ExtractionOperation, bytes]:
    """Build a valid neutral ExtractionOperation bound to ``extractor``."""
    timing = RevisionTiming(valid=ValidInterval(start=NOW), observed_at=NOW, info_horizon=NOW)
    visibility = Visibility(
        collection_ids=("col:probing",),
        source_instance="doc:probing",
        approval=ApprovalStatus.APPROVED,
        timing=timing,
    )
    captured = capture_text(
        SUBJECT_TEXT,
        document=TextDocument(
            key=SourceKey(source_instance="doc:probing", native_key="jere-probing"),
            title="JERE probing note",
        ),
        timing=timing,
        native_revision="rev-jere-1",
    )
    parsed = TextParser().parse(captured.revision, captured.data)
    subject = subject_for_span(captured.revision, parsed.sections[0].span, SUBJECT_TEXT, visibility)
    point = ReadPoint(valid_time=NOW, info_horizon=NOW)
    pin = SnapshotPin(
        database_id="test:db",
        snapshot_id="s:1",
        provenance_fingerprint=json_fingerprint("p"),
        graph_profile_fingerprint=json_fingerprint("g"),
        point=point,
        ontology_release="onto:probing-v1",
    )
    scope = ScopeGrant(
        principal_id="probing-user",
        authorization_fingerprint=json_fingerprint("probing-auth"),
        snapshot=pin,
        collection_ids=("col:probing",),
        source_instances=("doc:probing",),
    ).restrict(ScopeRequest(point=point))
    profile = ExtractionProfile(
        task=extractor.task_spec,
        model=extractor.model_spec,
        prompt=extractor.prompt_spec,
        tools=extractor.tools_spec,
        ontology_release="onto:probing-v1",
        schema_fingerprint=SCHEMA.fingerprint,
    )
    operation = ExtractionOperation(
        subject=subject,
        exposure=ExposureSet(scope=scope),
        profile=profile,
    )
    return operation, captured.data


# ---------------------------------------------------------------------------
# In-process HTTP fixtures speaking real Ollama and OpenAI wire formats
# ---------------------------------------------------------------------------


def _start_ollama_server() -> tuple[ThreadingHTTPServer, Thread, dict[str, list[dict[str, Any]]]]:
    calls: dict[str, list[dict[str, Any]]] = {"tags": [], "embed": [], "chat": []}

    class OllamaHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            del format, args

        def _reply(self, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path != "/api/tags":
                self.send_error(404)
                return
            calls["tags"].append({"path": self.path})
            self._reply(
                {
                    "models": [
                        {
                            "name": "embed-local:latest",
                            "digest": DIGEST,
                            "capabilities": ["embedding"],
                        },
                        {
                            "name": "chat-local:latest",
                            "digest": DIGEST,
                            "capabilities": ["completion", "tools"],
                        },
                    ]
                }
            )

        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/embed":
                calls["embed"].append(request)
                dim = int(request.get("dimensions", 8))
                texts = request["input"]
                if isinstance(texts, str):
                    texts = [texts]
                self._reply(
                    {
                        "model": request["model"],
                        "embeddings": [_deterministic_vector(text, dim) for text in texts],
                    }
                )
                return
            if self.path == "/api/chat":
                calls["chat"].append(request)
                has_tool_reply = any(
                    msg.get("role") == "tool" for msg in request.get("messages", [])
                )
                if not has_tool_reply:
                    message: dict[str, Any] = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "search_subject_text",
                                    "arguments": {"query": "Ada Vale"},
                                }
                            }
                        ],
                    }
                else:
                    message = {
                        "role": "assistant",
                        "content": json.dumps(PROPOSAL_PAYLOAD),
                    }
                self._reply(
                    {
                        "model": request["model"],
                        "message": message,
                        "done": True,
                        "done_reason": "stop",
                    }
                )
                return
            self.send_error(404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), OllamaHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, calls


def _start_openai_server() -> tuple[ThreadingHTTPServer, Thread, dict[str, list[dict[str, Any]]]]:
    calls: dict[str, list[dict[str, Any]]] = {"embeddings": [], "chat": []}

    class OpenAIHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            del format, args

        def _reply(self, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.endswith("/embeddings"):
                calls["embeddings"].append(request)
                dim = int(request.get("dimensions", 8))
                raw_input = request["input"]
                inputs = [raw_input] if isinstance(raw_input, str) else list(raw_input)
                data = [
                    {
                        "object": "embedding",
                        "index": index,
                        "embedding": _deterministic_vector(str(item), dim),
                    }
                    for index, item in enumerate(inputs)
                ]
                self._reply(
                    {
                        "object": "list",
                        "data": data,
                        "model": request["model"],
                        "usage": {"prompt_tokens": len(inputs), "total_tokens": len(inputs)},
                    }
                )
                return
            if self.path.endswith("/chat/completions"):
                calls["chat"].append(request)
                has_tool_reply = any(
                    msg.get("role") == "tool" for msg in request.get("messages", [])
                )
                if not has_tool_reply:
                    message: dict[str, Any] = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_search_1",
                                "type": "function",
                                "function": {
                                    "name": "search_subject_text",
                                    "arguments": json.dumps({"query": "Ada Vale"}),
                                },
                            }
                        ],
                    }
                    finish_reason = "tool_calls"
                else:
                    message = {
                        "role": "assistant",
                        "content": json.dumps(PROPOSAL_PAYLOAD),
                    }
                    finish_reason = "stop"
                self._reply(
                    {
                        "id": f"chatcmpl-{len(calls['chat'])}",
                        "object": "chat.completion",
                        "created": 1700000000,
                        "model": request["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": message,
                                "finish_reason": finish_reason,
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 12,
                            "completion_tokens": 12,
                            "total_tokens": 24,
                        },
                    }
                )
                return
            self.send_error(404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), OpenAIHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, calls


# ---------------------------------------------------------------------------
# Probing Ground 1: Provider-agnostic LanceDB embedding swap
# ---------------------------------------------------------------------------


def test_lancedb_swaps_ollama_and_openai_providers_interchangeably(graph_store, tmp_path):
    pytest.importorskip("lancedb")
    pytest.importorskip("langchain_ollama")
    pytest.importorskip("langchain_openai")

    _, _, scope = curated_graph(graph_store)
    ollama_server, ollama_thread, ollama_calls = _start_ollama_server()
    openai_server, openai_thread, openai_calls = _start_openai_server()
    api_secret = "sk-probing-ground-never-persisted"

    def run_provider_agnostic_index_and_search(
        provider: LLMProvider[Any],
        embedding_config: EmbeddingModelConfig,
        *,
        resolve_revision: bool,
    ):
        indexer = LanceDBHybridIndex.create_indexer(
            provider,
            embedding_config,
            resolve_revision=resolve_revision,
        )
        store = HybridVectorGraphStore(graph_store, tmp_path / "lancedb", indexer)
        ledger = BudgetLedger(Budgets())
        generation = store.build(scope, ledger)
        hits = store.search(
            scope,
            generation.generation_id,
            "ada\nonto:works_for\nacme",
            mode="hybrid",
            kind="relation",
            top_k=1,
            ledger=ledger,
        )
        return generation, hits

    try:
        factory = LLMProviderFactory.default()
        ollama_provider = factory.create_provider(
            OllamaProviderConfig(
                base_url=f"http://127.0.0.1:{ollama_server.server_port}",
                num_gpu=0,
                keep_alive=0,
                timeout=30.0,
            )
        )
        openai_provider = factory.create_provider(
            OpenAIProviderConfig(
                base_url=f"http://127.0.0.1:{openai_server.server_port}/v1",
                api_key=SecretStr(api_secret),
                timeout=30.0,
                check_embedding_ctx_length=False,
            )
        )

        ol_gen, ol_hits = run_provider_agnostic_index_and_search(
            ollama_provider,
            EmbeddingModelConfig(model="embed-local", dimensions=8),
            resolve_revision=True,
        )
        oa_gen, oa_hits = run_provider_agnostic_index_and_search(
            openai_provider,
            EmbeddingModelConfig(model="text-embedding-3-small", dimensions=8),
            resolve_revision=False,
        )

        # Both providers succeed through the exact same LanceDB call path.
        assert ol_gen.identity.configuration is not None
        assert oa_gen.identity.configuration is not None
        assert ol_gen.identity.configuration.provider == "ollama"
        assert ol_gen.identity.configuration.model == "embed-local:latest"
        assert ol_gen.identity.configuration.model_revision == DIGEST
        assert oa_gen.identity.configuration.provider == "openai"
        assert oa_gen.identity.configuration.model == "text-embedding-3-small"
        assert oa_gen.identity.configuration.model_revision == "text-embedding-3-small"
        assert ol_gen.generation_id != oa_gen.generation_id

        assert len(ol_hits) == 1 and ol_hits[0].record.relationship_id == "works"
        assert len(oa_hits) == 1 and oa_hits[0].record.relationship_id == "works"
        assert len(ollama_calls["tags"]) == 1
        assert len(ollama_calls["embed"]) == 2  # 1 document batch + 1 query
        assert len(openai_calls["embeddings"]) == 2  # 1 document batch + 1 query

        # Sealed manifests on disk never contain credentials.
        for manifest in (tmp_path / "lancedb").rglob("generation.json"):
            assert api_secret not in manifest.read_text(encoding="utf-8")
    finally:
        ollama_server.shutdown()
        ollama_thread.join()
        openai_server.shutdown()
        openai_thread.join()


def test_lancedb_supports_custom_registered_provider_and_validates_inputs(graph_store, tmp_path):
    pytest.importorskip("lancedb")

    class _HashEmbeddings(Embeddings):
        def __init__(self, dimension: int) -> None:
            self._dimension = dimension

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [_deterministic_vector(text, self._dimension) for text in texts]

        def embed_query(self, text: str) -> list[float]:
            return _deterministic_vector(text, self._dimension)

    class _HashConfig(ProviderConfig):
        provider: Literal["hash-local"] = "hash-local"

    class _HashProvider(LLMProvider[_HashConfig]):
        provider_name: ClassVar[str] = "hash-local"
        config_type: ClassVar[type[ProviderConfig]] = _HashConfig
        capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset({"embeddings"})

        def _create_chat_model(self, config: ChatModelConfig) -> BaseChatModel:
            raise AssertionError("unreachable")

        def _create_embedding_model(self, config: EmbeddingModelConfig) -> Embeddings:
            return _HashEmbeddings(config.dimensions or 8)

    factory = LLMProviderFactory.default()
    factory.register(_HashProvider)
    provider = factory.create_provider({"provider": "hash-local"})

    _, _, scope = curated_graph(graph_store)
    indexer = LanceDBHybridIndex.create_indexer(
        provider,
        "hash-v1",
        dimension=8,
        model_revision="1",
    )
    store = HybridVectorGraphStore(graph_store, tmp_path / "lancedb-custom", indexer)
    ledger = BudgetLedger(Budgets())
    gen = store.build(scope, ledger)
    hits = store.search(
        scope,
        gen.generation_id,
        "ada\nonto:works_for\nacme",
        kind="relation",
        top_k=1,
        ledger=ledger,
    )
    assert len(hits) == 1 and hits[0].record.relationship_id == "works"

    with pytest.raises(ProviderConfigurationError, match="not both"):
        LanceDBHybridIndex.create_indexer(
            provider,
            EmbeddingModelConfig(model="hash-v1", dimensions=8),
            descriptor=ModelDescriptor(provider="hash-local", name="hash-v1", revision="1"),
            resolve_revision=True,
        )
    with pytest.raises(ProviderConfigurationError, match="Expected EmbeddingModelConfig or str"):
        LanceDBHybridIndex.create_indexer(provider, 123, dimension=8)  # type: ignore[arg-type]
    with pytest.raises(ProviderConfigurationError):
        LanceDBHybridIndex.create_indexer(provider, "   ", dimension=8)
    with pytest.raises(ProviderConfigurationError, match="belongs to provider"):
        LanceDBHybridIndex.create_indexer(
            provider,
            EmbeddingModelConfig(model="hash-v1", dimensions=8),
            descriptor=ModelDescriptor(provider="openai", name="m", revision="1"),
        )


# ---------------------------------------------------------------------------
# Probing Ground 2: Provider-agnostic JERE extraction swap
# ---------------------------------------------------------------------------


def test_jere_swaps_ollama_and_openai_providers_interchangeably(tmp_path):
    pytest.importorskip("langchain_ollama")
    pytest.importorskip("langchain_openai")

    ollama_server, ollama_thread, ollama_calls = _start_ollama_server()
    openai_server, openai_thread, openai_calls = _start_openai_server()
    shared_cache = AgentCache(tmp_path / "jere-cache.json")
    vocabulary = ProposerVocabulary(
        allowed_classes=SCHEMA.allowed_classes,
        allowed_predicates=SCHEMA.allowed_predicates,
    )

    def run_provider_agnostic_jere(
        provider: LLMProvider[Any],
        chat_config: ChatModelConfig,
        *,
        resolve_revision: bool,
    ):
        extractor = JereExtractor.from_provider(
            provider,
            chat_config,
            cache=shared_cache,
            vocabulary=vocabulary,
            limits=JereLimits(max_tool_steps=3, enable_subject_tools=True),
            schema_fingerprint=SCHEMA.fingerprint,
            resolve_revision=resolve_revision,
        )
        operation, original = _operation_for_text(extractor)
        candidates, gaps = propose_and_validate(
            operation, extractor, SCHEMA, original, run_id=f"run-{provider.name}"
        )
        return extractor, operation, original, candidates, gaps

    try:
        factory = LLMProviderFactory.default()
        ollama_provider = factory.create_provider(
            OllamaProviderConfig(
                base_url=f"http://127.0.0.1:{ollama_server.server_port}",
                num_gpu=0,
                keep_alive=0,
                timeout=30.0,
            )
        )
        openai_provider = factory.create_provider(
            OpenAIProviderConfig(
                base_url=f"http://127.0.0.1:{openai_server.server_port}/v1",
                api_key=SecretStr("sk-jere-probing"),
                timeout=30.0,
            )
        )

        ol_ext, ol_op, ol_bytes, ol_cand, ol_gaps = run_provider_agnostic_jere(
            ollama_provider,
            ChatModelConfig(model="chat-local", temperature=0.0, max_tokens=512),
            resolve_revision=True,
        )
        oa_ext, oa_op, oa_bytes, oa_cand, oa_gaps = run_provider_agnostic_jere(
            openai_provider,
            ChatModelConfig(model="gpt-4.1-mini", temperature=0.0, max_tokens=512),
            resolve_revision=False,
        )

        # Both providers execute tool-calling JERE and pass strict byte/schema validation.
        assert not ol_gaps and not oa_gaps
        assert len(ol_cand.entities) == 2 and len(ol_cand.relations) == 1
        assert len(oa_cand.entities) == 2 and len(oa_cand.relations) == 1
        assert ol_ext.report.tool_steps == 1 and oa_ext.report.tool_steps == 1
        assert ol_ext.model_id == f"ollama:chat-local:latest@{DIGEST}"
        assert oa_ext.model_id == "openai:gpt-4.1-mini"
        assert ol_ext.model_spec.config_fingerprint != oa_ext.model_spec.config_fingerprint
        assert len(ollama_calls["chat"]) == 2  # tool call + final answer
        assert len(openai_calls["chat"]) == 2  # tool call + final answer

        # Re-running against the same shared cache serves cached proposals without HTTP calls.
        cached_ol, _ = propose_and_validate(
            ol_op, ol_ext, SCHEMA, ol_bytes, run_id="run-ollama-repeat"
        )
        cached_oa, _ = propose_and_validate(
            oa_op, oa_ext, SCHEMA, oa_bytes, run_id="run-openai-repeat"
        )
        assert ol_ext.report.cached is True and oa_ext.report.cached is True
        assert len(cached_ol.relations) == 1 and len(cached_oa.relations) == 1
        assert len(ollama_calls["chat"]) == 2
        assert len(openai_calls["chat"]) == 2
    finally:
        ollama_server.shutdown()
        ollama_thread.join()
        openai_server.shutdown()
        openai_thread.join()


def test_jere_from_provider_custom_provider_and_validation(tmp_path):
    class _ScriptedConfig(ProviderConfig):
        provider: Literal["scripted-custom"] = "scripted-custom"

    class _ScriptedProvider(LLMProvider[_ScriptedConfig]):
        provider_name: ClassVar[str] = "scripted-custom"
        config_type: ClassVar[type[ProviderConfig]] = _ScriptedConfig
        capabilities: ClassVar[frozenset[ProviderCapability]] = frozenset({"chat", "tools"})

        def _create_chat_model(self, config: ChatModelConfig) -> BaseChatModel:
            del config
            return scripted_chat_model(
                (
                    FakeChatMessage(
                        tool_calls=(
                            FakeToolCall(name="search_subject_text", args={"query": "Ada Vale"}),
                        )
                    ),
                    FakeChatMessage(content=json.dumps(PROPOSAL_PAYLOAD)),
                )
            )

        def _create_embedding_model(self, config: EmbeddingModelConfig) -> Embeddings:
            raise AssertionError("unreachable")

    factory = LLMProviderFactory.default()
    factory.register(_ScriptedProvider)
    provider = factory.create_provider("scripted-custom")
    cache = AgentCache(tmp_path / "scripted-cache.json")
    vocabulary = ProposerVocabulary(
        allowed_classes=SCHEMA.allowed_classes,
        allowed_predicates=SCHEMA.allowed_predicates,
    )

    # Construct via string model name + explicit settings
    extractor = JereExtractor.from_provider(
        provider,
        "scripted-v1",
        settings=LLMSettings(provider="scripted-custom", model="scripted-v1", max_attempts=1),
        cache=cache,
        vocabulary=vocabulary,
        limits=JereLimits(enable_subject_tools=True),
        schema_fingerprint=SCHEMA.fingerprint,
        model_revision="rev-1",
    )
    operation, original = _operation_for_text(extractor)
    candidates, gaps = propose_and_validate(
        operation, extractor, SCHEMA, original, run_id="run-scripted"
    )
    assert not gaps
    assert len(candidates.entities) == 2 and len(candidates.relations) == 1
    assert extractor.model_id.endswith("@rev-1")

    # Construct via settings only
    from_settings = JereExtractor.from_provider(
        provider,
        settings=LLMSettings(provider="scripted-custom", model="scripted-v1", max_attempts=1),
        cache=cache,
        vocabulary=vocabulary,
    )
    assert from_settings.model_id.startswith("scripted-custom:")

    # Error handling
    with pytest.raises(ValueError, match="at least one of model_config or settings"):
        JereExtractor.from_provider(provider, cache=cache, vocabulary=vocabulary)
    with pytest.raises(ValueError, match="targets provider 'openai'"):
        JereExtractor.from_provider(
            provider,
            settings=LLMSettings(provider="openai", model="gpt-4.1-mini"),
            cache=cache,
            vocabulary=vocabulary,
        )
    with pytest.raises(ProviderConfigurationError, match="Expected ChatModelConfig or str"):
        JereExtractor.from_provider(
            provider,
            123,  # type: ignore[arg-type]
            cache=cache,
            vocabulary=vocabulary,
        )
    with pytest.raises(ProviderConfigurationError):
        JereExtractor.from_provider(provider, "   ", cache=cache, vocabulary=vocabulary)
