"""Offline #4/#7 walkthrough. Run with ``uv run --extra rag python -m examples.onto_kg.indexed_retrieval``."""

from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos.core.budgets import BudgetLedger
from synirmos.core.contracts import json_fingerprint
from synirmos.core.models import Budgets
from synirmos.embeddings.hash import hash_embedding
from synirmos.embeddings.hybrid import IndexerConfig
from synirmos.facade import Synirmos
from synirmos.integrations.lancedb import LanceDBHybridIndex
from synirmos.retrieval.graph_hybrid import DEFAULT_PROJECTION, GraphHybridIndexer
from synirmos.retrieval.indexed import retrieve_indexed
from synirmos.storage.hybrid import HybridVectorGraphStore
from synirmos.storage.mappings.ontology import GraphOntologyContextProvider
from synirmos.storage.ontology import ontology_bundle_profile

from .simplified_lifecycle import seed


class FixtureEmbeddings:
    def embed_documents(self, texts):
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text):
        return list(hash_embedding(text))


def main() -> dict:
    from synirmos.facade import open_graph_store

    with TemporaryDirectory(prefix="synirmos-indexed-") as directory:
        root = Path(directory)
        graph_path = root / "graph"
        published, access, point = seed(graph_path)
        with (
            Synirmos.open(graph_path) as kg,
            kg.session(ontology=published, access=access, known_at=point) as session,
        ):
            scope = session.scope

        recipe = IndexerConfig(
            provider="fixture",
            model="hash",
            model_revision="1",
            model_options_fingerprint=json_fingerprint({}),
            dimension=32,
            projection=DEFAULT_PROJECTION,
        )
        indexer = GraphHybridIndexer(recipe, LanceDBHybridIndex, FixtureEmbeddings())
        ledger = BudgetLedger(Budgets())
        with open_graph_store(
            graph_path, profile=ontology_bundle_profile(), run_id="demo", reopen=True
        ) as graph:
            owner = HybridVectorGraphStore(graph, root / "index", indexer)
            generation = owner.build(scope, ledger)
            with owner.open_candidates(scope, generation.generation_id, ledger=ledger) as view:
                (hit,) = view.search("artifact", kind="chunk", mode="lexical")
                result = retrieve_indexed(
                    "artifact",
                    candidates=view,
                    ontology=GraphOntologyContextProvider(),
                    mode="lexical",
                )
            assert result["status"] == "complete" and result["chunk_ids"] == [hit.record_id]
            assert result["citations"][0]["quote"] == "Ada holds the artifact."
            return result


if __name__ == "__main__":
    outcome = main()
    print(outcome["chunk_ids"][0])
    print(outcome["citations"][0]["quote"])
