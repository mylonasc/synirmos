"""Explicit, snapshot-bound LanceDB recipes and provider-agnostic embedding adapters."""

from __future__ import annotations

from importlib.util import find_spec
from typing import Any, Literal

from pydantic import Field, model_validator

from synirmos.core.budgets import BudgetLedger
from synirmos.core.contracts import json_fingerprint
from synirmos.core.logging import get_logger, log_stage
from synirmos.core.models import Budgets
from synirmos.embeddings.hash import hash_embedding
from synirmos.embeddings.hybrid import EmbeddingModel, IndexerConfig
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.integrations.llm_providers import (
    EmbeddingModelConfig,
    LLMProvider,
    LLMProviderFactory,
    ModelDescriptor,
    OllamaProviderConfig,
)
from synirmos.retrieval.graph_hybrid import DEFAULT_PROJECTION, GraphHybridIndexer
from synirmos.retrieval.indexed import IndexedRetrievalError, retrieve_indexed
from synirmos.storage.errors import GraphError
from synirmos.storage.hybrid import HybridVectorGraphStore
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider

from . import models
from .models import ChatTag, Options, ProviderId, Settings, select_model
from .workspace import Missing, Workbench

_LOGGER = get_logger("kg_onto_studio_full.indexed")


class BuildRecipe(Options):
    """Explicit index-build request binding a snapshot to an embedding recipe."""

    vector_search: Literal["exact", "ann"] = "exact"
    provider: Literal["hash", "ollama", "openai"] = "hash"
    provider_id: ProviderId | None = None
    dimension: int | None = Field(default=None, ge=8, le=4096)
    model: ChatTag = ""
    port: int | None = Field(default=None, ge=1024, le=65535)
    consent: bool = False

    @model_validator(mode="after")
    def check_provider(self):
        if self.provider == "hash":
            if self.model or self.provider_id:
                raise ValueError("The offline hash fixture does not take a provider or model tag")
            return self
        if not self.consent:
            raise ValueError("Confirm sharing the snapshot text with the embedding provider")
        if self.provider == "ollama" and not self.provider_id and not self.model:
            raise ValueError("Choose an embedding model and confirm sharing the snapshot text")
        if self.provider == "openai" and not self.provider_id:
            raise ValueError("Select a configured OpenAI-compatible provider from Model settings")
        return self


class OfflineEmbeddings:
    """Deterministic hash embeddings for offline smoke testing (not semantic)."""

    def __init__(self, dimension: int) -> None:
        self.dimension = dimension

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return list(hash_embedding(text, dimension=self.dimension))


class ProviderEmbeddings:
    """Lazy, digest-aware wrapper around a Synirmos :class:`LLMProvider` embedder."""

    def __init__(
        self,
        w: Workbench,
        recipe: dict[str, Any],
        *,
        provider: LLMProvider[Any] | None = None,
        resolved: bool = False,
    ) -> None:
        self._w = w
        self._recipe = recipe
        self._provider = provider
        self._resolved = resolved
        self._backend: EmbeddingModel | None = None

    def _ensure_backend(self) -> EmbeddingModel:
        if self._backend is not None:
            return self._backend
        kind = self._recipe["provider"]
        models.require_adapter(kind)
        if kind == "ollama" and not self._resolved and self._recipe.get("digest"):
            base_url = self._recipe.get("base_url") or (
                f"http://127.0.0.1:{self._recipe.get('port', 11434)}"
            )
            selected = select_model(
                Settings(),
                self._recipe["model"],
                capability="embedding",
                base_url=base_url,
            )
            if selected.digest != self._recipe["digest"]:
                raise ValueError("Embedding model digest changed; build a new generation")
        provider = self._provider or _provider_for_recipe(self._w, self._recipe)
        embed_config = EmbeddingModelConfig(
            model=self._recipe["model"],
            dimensions=None if self._recipe.get("native_dimension") else self._recipe["dimension"],
        )
        self._backend = provider.build_embedding_model(embed_config)
        return self._backend

    def _embed(self, texts: list[str]) -> list[list[float]]:
        backend = self._ensure_backend()
        provider_label = self._recipe.get("provider_name") or self._recipe["provider"]
        try:
            return backend.embed_documents(texts)
        except ValueError:
            raise
        except Exception as exc:
            detail = _safe_error_detail(exc)
            raise ValueError(
                f"Embedding request to {provider_label} failed ({detail}); check the server, "
                "credentials, model, and dimension"
            ) from exc

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text])[0]


def _safe_error_detail(exc: Exception) -> str:
    """Return a concise, secret-free diagnostic summary of a provider error."""
    import re

    raw = f"{type(exc).__name__}: {exc}".strip()
    redacted = re.sub(r"(Bearer\s+\S+|sk-[A-Za-z0-9_\-]+)", "***", raw)
    return redacted[:220]


def _probe_native_dimension(w: Workbench, recipe: dict[str, Any]) -> int:
    """Probe the configured embedding model once to observe its native vector dimension."""
    provider = _provider_for_recipe(w, recipe)
    embedder = provider.build_embedding_model(EmbeddingModelConfig(model=recipe["model"]))
    provider_label = recipe.get("provider_name") or recipe["provider"]
    try:
        vector = embedder.embed_query("synirmos dimension probe")
    except Exception as exc:
        detail = _safe_error_detail(exc)
        raise ValueError(
            f"Could not detect embedding dimension from {provider_label} ({detail}); "
            "check the server, credentials, and embedding model"
        ) from exc
    dim = len(vector)
    if not 8 <= dim <= 4096:
        raise ValueError(
            f"Embedding model {recipe['model']!r} returned unsupported dimension {dim} "
            "(supported range: 8..4096)"
        )
    _LOGGER.info(
        "Detected native embedding dimension %d for %s (%s)",
        dim,
        recipe["model"],
        provider_label,
    )
    return dim


def available() -> bool:
    """Return whether LanceDB (the ``indexed`` extra) is installed."""
    return find_spec("lancedb") is not None


def _provider_for_recipe(w: Workbench, recipe: dict[str, Any]) -> LLMProvider[Any]:
    """Build a Synirmos :class:`LLMProvider` for a saved index recipe."""
    provider_id = recipe.get("provider_id")
    if provider_id:
        profile = models.get_provider(w, provider_id)
        if profile.kind != recipe["provider"]:
            raise ValueError(
                f"Configured provider {profile.name!r} changed type; build a new index generation"
            )
        return models.build_llm_provider(w, profile)

    if recipe["provider"] != "ollama":
        raise ValueError("Saved OpenAI index generation requires its configured provider profile")
    models.require_adapter("ollama")
    port = recipe.get("port", 11434)
    return LLMProviderFactory.default().create_provider(
        OllamaProviderConfig(
            base_url=f"http://127.0.0.1:{port}",
            num_gpu=0,
            keep_alive=0,
            timeout=90.0,
            client_kwargs={"timeout": 90, "trust_env": False, "follow_redirects": False},
        )
    )


def _owner(
    w: Workbench, recipe: dict[str, Any], *, resolved: bool = False
) -> HybridVectorGraphStore:
    if not available():
        raise ValueError("Indexed search requires the indexed extra: uv sync --extra indexed")
    kind = recipe["provider"]
    if kind == "hash":
        config = IndexerConfig(
            provider="offline-fixture",
            model="hash",
            model_revision="1",
            model_options_fingerprint=json_fingerprint({}),
            dimension=recipe["dimension"],
            projection=DEFAULT_PROJECTION,
            vector_search=recipe["vector_search"],
        )
        indexer = GraphHybridIndexer(
            config,
            LanceDBHybridIndex,
            OfflineEmbeddings(recipe["dimension"]),
            include_equivalence=True,
        )
        return HybridVectorGraphStore(w.store, w.root / "index", indexer)

    if kind == "ollama" and not recipe.get("provider_id"):
        # Preserve the exact IndexerConfig fingerprint for legacy port-based Ollama generations.
        config = IndexerConfig(
            provider="ollama",
            model=recipe["model"],
            model_revision=recipe["digest"],
            model_options_fingerprint=json_fingerprint(
                {"port": recipe.get("port", 11434), "device": "cpu"}
            ),
            dimension=recipe["dimension"],
            projection=DEFAULT_PROJECTION,
            vector_search=recipe["vector_search"],
        )
        embedder = ProviderEmbeddings(w, recipe, resolved=resolved)
        indexer = GraphHybridIndexer(config, LanceDBHybridIndex, embedder, include_equivalence=True)
        return HybridVectorGraphStore(w.store, w.root / "index", indexer)

    provider = _provider_for_recipe(w, recipe)
    embed_config = EmbeddingModelConfig(
        model=recipe["model"],
        dimensions=None if recipe.get("native_dimension") else recipe["dimension"],
    )
    revision = recipe.get("digest") or recipe.get("revision") or recipe["model"]
    descriptor = ModelDescriptor(
        provider=provider.name,
        name=recipe["model"],
        revision=revision,
    )
    built_indexer = LanceDBHybridIndex.create_indexer(
        provider,
        embed_config,
        dimension=recipe["dimension"],
        descriptor=descriptor,
        projection=DEFAULT_PROJECTION,
        vector_search=recipe["vector_search"],
    )
    # Keep lazy digest verification and user-friendly error translation on query/build calls.
    indexer = GraphHybridIndexer(
        built_indexer.config,
        LanceDBHybridIndex,
        ProviderEmbeddings(w, recipe, provider=provider, resolved=resolved),
        include_equivalence=True,
    )
    return HybridVectorGraphStore(w.store, w.root / "index", indexer)


def build(w: Workbench, pin: str, data: BuildRecipe) -> dict[str, Any]:
    """Build or verify a pinned LanceDB index generation using a provider-agnostic recipe."""
    recipe: dict[str, Any] = data.model_dump(exclude={"consent"}, exclude_none=True)
    with (
        log_stage("studio.index.build", pin=pin, provider=data.provider),
        w.replay(pin) as (session, _),
    ):
        if not available():
            raise ValueError("Indexed search requires the indexed extra: uv sync --extra indexed")
        if data.provider == "hash":
            recipe.pop("port", None)
            recipe.pop("provider_id", None)
            recipe["dimension"] = data.dimension or 32
        elif data.provider_id:
            profile = models.get_provider(w, data.provider_id)
            if not profile.supports_embeddings:
                raise ValueError(
                    f"Provider {profile.name!r} is not enabled for embeddings in Model settings"
                )
            if profile.kind != data.provider:
                raise ValueError(
                    f"Provider {profile.name!r} is type {profile.kind!r}, not {data.provider!r}"
                )
            models.require_adapter(profile.kind)
            model_name = data.model or profile.embedding_model
            if not model_name:
                raise ValueError(
                    f"Choose an embedding model for {profile.name!r} before building the index"
                )
            recipe.update(
                provider=profile.kind,
                provider_id=profile.id,
                provider_name=profile.name,
                base_url=profile.base_url,
                model=model_name,
            )
            recipe.pop("port", None)
            if profile.kind == "ollama":
                selected = select_model(
                    Settings(),
                    model_name,
                    capability="embedding",
                    base_url=profile.base_url,
                )
                recipe.update(model=selected.name, digest=selected.digest, revision=selected.digest)
            else:
                recipe.update(revision=model_name)
            if data.dimension is None:
                recipe["native_dimension"] = True
                recipe["dimension"] = _probe_native_dimension(w, recipe)
        else:
            # Legacy loopback Ollama recipe without a named provider profile.
            models.require_adapter("ollama")
            port = data.port or 11434
            selected = select_model(Settings(ollama_port=port), data.model, capability="embedding")
            recipe.update(port=port, model=selected.name, digest=selected.digest)
            if data.dimension is None:
                recipe["native_dimension"] = True
                recipe["dimension"] = _probe_native_dimension(w, recipe)

        _LOGGER.info(
            "Building index for pin=%s provider=%s dim=%d vector_search=%s",
            pin,
            data.provider,
            recipe["dimension"],
            data.vector_search,
        )
        # Generation rows are bounded like every other catalog kind (Refs #119).
        # Rebuilding the same pin+recipe upserts an existing row, so it needs no
        # new capacity; anything else must fit before the expensive build starts.
        if not any(
            row.get("pin") == pin and row.get("recipe") == recipe for row in w.rows("index")
        ):
            w.require_capacity("index")
        owner = _owner(w, recipe, resolved=True)
        generation = owner.build(session.scope, BudgetLedger(Budgets()))
    identifier = generation.generation_id
    return w.put(
        "index", f"{pin}:{identifier}", {"pin": pin, "generation": identifier, "recipe": recipe}
    )


def search(
    w: Workbench,
    session,
    release,
    *,
    pin: str,
    query: str,
    mode,
    include_inferred: bool,
    generation: str | None,
    consent: bool,
    **bounds,
) -> dict[str, Any]:
    """Run scoped LanceDB lexical, vector, or hybrid retrieval at an exact saved pin."""
    row = next(
        (
            row
            for row in w.rows("index")
            if row["pin"] == pin and (not generation or row["generation"] == generation)
        ),
        None,
    )
    if row is None:
        raise Missing("Choose an index generation built for this exact saved snapshot")
    generation = row["generation"]
    recipe = row.get("recipe") or BuildRecipe().model_dump(exclude={"consent"}, exclude_none=True)
    if recipe["provider"] != "hash" and mode != "lexical" and not consent:
        target = recipe.get("provider_name") or f"the {recipe['provider']} embedding server"
        raise ValueError(f"Confirm sharing this search query with {target}")
    owner = _owner(w, recipe)
    with log_stage("studio.retrieve", pin=pin, mode=mode):
        try:
            with owner.open_candidates(
                session.scope, generation, ledger=BudgetLedger(Budgets())
            ) as view:
                result = retrieve_indexed(
                    query,
                    candidates=view,
                    mode=mode,
                    include_inferred=include_inferred,
                    include_equivalence=True,
                    ontology=GraphOntologyContextProvider(expected_release=release.release),
                    **bounds,
                )
        except IndexedRetrievalError as exc:
            raise GraphError(str(exc)) from exc
        return {"generation": generation, "recipe": recipe, **result}
