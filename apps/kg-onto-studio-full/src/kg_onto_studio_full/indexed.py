"""Explicit, snapshot-bound LanceDB recipes and local embedding adapters."""

from importlib.util import find_spec
from typing import Literal

import httpx
from pydantic import Field, model_validator

from synirmos.core.budgets import BudgetLedger
from synirmos.core.contracts import json_fingerprint
from synirmos.core.models import Budgets
from synirmos.embeddings.hash import hash_embedding
from synirmos.embeddings.hybrid import IndexerConfig
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.integrations.llm_providers import ollama
from synirmos.retrieval.graph_hybrid import DEFAULT_PROJECTION, GraphHybridIndexer
from synirmos.retrieval.indexed import IndexedRetrievalError, retrieve_indexed
from synirmos.storage.errors import GraphError
from synirmos.storage.hybrid import HybridVectorGraphStore
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider

from .models import ChatTag, Options, Settings, select_model
from .workspace import Missing


class BuildRecipe(Options):
    vector_search: Literal["exact", "ann"] = "exact"
    provider: Literal["hash", "ollama"] = "hash"
    dimension: int = Field(32, ge=8, le=4096)
    model: ChatTag = ""
    port: int = Field(11434, ge=1024, le=65535)
    consent: bool = False

    @model_validator(mode="after")
    def check_provider(self):
        if self.provider == "ollama" and (not self.model or not self.consent):
            raise ValueError("Choose an embedding model and confirm sharing the snapshot text")
        if self.provider == "hash" and self.model:
            raise ValueError("The offline hash fixture does not take a model tag")
        return self


class OfflineEmbeddings:
    def __init__(self, dimension):
        self.dimension = dimension

    def embed_documents(self, texts):
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text):
        return list(hash_embedding(text, dimension=self.dimension))


class LocalEmbeddings:
    def __init__(self, recipe, *, resolved=False):
        self.recipe = recipe
        self.resolved = resolved
        self.backend = None

    def _embed(self, texts):
        if not find_spec("langchain_ollama"):
            raise ValueError("Local embeddings require the ollama extra: uv sync --extra ollama")
        config = Settings(ollama_port=self.recipe["port"])
        if self.backend is None:
            if not self.resolved:
                model = select_model(config, self.recipe["model"], capability="embedding")
                if model.digest != self.recipe["digest"]:
                    raise ValueError("Embedding model digest changed; build a new generation")
            self.backend = ollama.build_embedding_model(
                self.recipe["model"],
                base_url=config.ollama_url,
                dimensions=self.recipe["dimension"],
                num_gpu=0,
                keep_alive=0,
                client_kwargs={"timeout": 90, "trust_env": False, "follow_redirects": False},
            )
        from ollama import ResponseError

        try:
            return self.backend.embed_documents(texts)
        except (ResponseError, httpx.HTTPError, ConnectionError, ValueError) as exc:
            raise ValueError(
                "Local Ollama embedding failed; check the model and dimension"
            ) from exc

    def embed_documents(self, texts):
        return self._embed(texts)

    def embed_query(self, text):
        return self._embed([text])[0]


def available() -> bool:
    return find_spec("lancedb") is not None


def _owner(w, recipe, *, resolved=False) -> HybridVectorGraphStore:
    if not available():
        raise ValueError("Indexed search requires the indexed extra: uv sync --extra indexed")
    local = recipe["provider"] == "ollama"
    config = IndexerConfig(
        provider="ollama" if local else "offline-fixture",
        model=recipe["model"] if local else "hash",
        model_revision=recipe["digest"] if local else "1",
        model_options_fingerprint=json_fingerprint(
            {"port": recipe["port"], "device": "cpu"} if local else {}
        ),
        dimension=recipe["dimension"],
        projection=DEFAULT_PROJECTION,
        vector_search=recipe["vector_search"],
    )
    embedder = (
        LocalEmbeddings(recipe, resolved=resolved)
        if local
        else OfflineEmbeddings(recipe["dimension"])
    )
    indexer = GraphHybridIndexer(config, LanceDBHybridIndex, embedder)
    return HybridVectorGraphStore(w.store, w.root / "index", indexer)


def build(w, pin, data: BuildRecipe):
    recipe = data.model_dump(exclude={"consent"})
    with w.replay(pin) as (session, _):
        if not available():
            raise ValueError("Indexed search requires the indexed extra: uv sync --extra indexed")
        if data.provider == "ollama":
            if not find_spec("langchain_ollama"):
                raise ValueError(
                    "Local embeddings require the ollama extra: uv sync --extra ollama"
                )
            selected = select_model(
                Settings(ollama_port=data.port), data.model, capability="embedding"
            )
            recipe.update(model=selected.name, digest=selected.digest)
        else:
            recipe.pop("port")
        owner = _owner(w, recipe, resolved=True)
        generation = owner.build(session.scope, BudgetLedger(Budgets()))
    identifier = generation.generation_id
    return w.put(
        "index", f"{pin}:{identifier}", {"pin": pin, "generation": identifier, "recipe": recipe}
    )


def search(
    w, session, release, *, pin, query, mode, include_inferred, generation, consent, **bounds
):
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
    recipe = row.get("recipe") or BuildRecipe().model_dump(exclude={"consent"})
    if recipe["provider"] == "ollama" and mode != "lexical" and not consent:
        raise ValueError("Confirm sharing this search query with the local embedding server")
    owner = _owner(w, recipe)
    try:
        with owner.open_candidates(
            session.scope, generation, ledger=BudgetLedger(Budgets())
        ) as view:
            result = retrieve_indexed(
                query,
                candidates=view,
                mode=mode,
                include_inferred=include_inferred,
                ontology=GraphOntologyContextProvider(expected_release=release.release),
                **bounds,
            )
    except IndexedRetrievalError as exc:
        raise GraphError(str(exc)) from exc
    return {"generation": generation, "recipe": recipe, **result}
