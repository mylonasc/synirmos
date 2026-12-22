"""Optional scoped index generation, with fixture embeddings and no network."""

from importlib.util import find_spec

from synirmos.core.budgets import BudgetLedger
from synirmos.core.contracts import json_fingerprint
from synirmos.core.models import Budgets
from synirmos.embeddings.hash import hash_embedding
from synirmos.embeddings.hybrid import IndexerConfig
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.retrieval.graph_hybrid import DEFAULT_PROJECTION, GraphHybridIndexer
from synirmos.retrieval.indexed import IndexedRetrievalError, retrieve_indexed
from synirmos.storage.errors import GraphError
from synirmos.storage.hybrid import HybridVectorGraphStore
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider


class OfflineEmbeddings:
    def embed_documents(self, texts):
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text):
        return list(hash_embedding(text))


def available() -> bool:
    return find_spec("lancedb") is not None


def _owner(w) -> HybridVectorGraphStore:
    if not available():
        raise ValueError("Indexed search requires the indexed extra: uv sync --extra indexed")
    recipe = IndexerConfig(
        provider="offline-fixture",
        model="hash",
        model_revision="1",
        model_options_fingerprint=json_fingerprint({}),
        dimension=32,
        projection=DEFAULT_PROJECTION,
    )
    indexer = GraphHybridIndexer(recipe, LanceDBHybridIndex, OfflineEmbeddings())
    return HybridVectorGraphStore(w.store, w.root / "index", indexer)


def build(w, pin):
    owner = _owner(w)
    with w.replay(pin) as (session, _):
        generation = owner.build(session.scope, BudgetLedger(Budgets()))
    return w.put("index", pin, {"pin": pin, "generation": generation.generation_id})


def search(w, session, release, *, pin, query, mode, include_inferred):
    owner = _owner(w)
    generation = w.get("index", pin)["generation"]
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
            )
    except IndexedRetrievalError as exc:
        raise GraphError(str(exc)) from exc
    return {"generation": generation, **result}
