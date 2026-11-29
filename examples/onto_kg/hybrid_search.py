"""Run local LanceDB search and reopen using offline fixture embeddings."""

from pathlib import Path
from tempfile import TemporaryDirectory

from synirmos.core.contracts import json_fingerprint
from synirmos.embeddings.hybrid import HybridIndex, IndexIdentity, IndexItem
from synirmos.integrations.lancedb import LanceDBHybridIndex


class FixtureEmbeddings:
    """Toy vector space for this walkthrough, not a semantic model."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0] if "river" in text.casefold() else [0.0, 1.0]


def main() -> None:
    items = [
        IndexItem(item_id="entity:one", kind="entity", text="Marsh orchid near the river"),
        IndexItem(
            item_id="relation:one",
            kind="relation",
            text="Marsh orchid grows near the river",
            metadata={"habitat": {"tags": ["riparian"]}, "evidence_ids": ["fixture:span:one"]},
        ),
        IndexItem(
            item_id="relation:two",
            kind="relation",
            text="Alpine orchid grows on a slope",
            metadata={"habitat": {"tags": ["alpine"]}},
        ),
    ]
    identity = IndexIdentity(
        scope_fingerprint=json_fingerprint("fictional approved snapshot A"),
        projection_fingerprint=json_fingerprint([item.model_dump(mode="json") for item in items]),
        embedding_fingerprint=json_fingerprint("walkthrough-vectors-v1"),
        dimension=2,
    )
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "generation"
        LanceDBHybridIndex.build(path, identity, items, FixtureEmbeddings())
        index: HybridIndex = LanceDBHybridIndex.open(path, identity, FixtureEmbeddings())
        hits = index.search(
            "orchid river",
            kind="relation",
            metadata_filter=lambda metadata: "riparian" in metadata["habitat"]["tags"],
        )
        assert [hit.item.item_id for hit in hits] == ["relation:one"]
        for hit in hits:
            print(
                f"{hit.item.item_id}: {hit.item.text} (ranks {hit.lexical_rank}, {hit.vector_rank})"
            )


if __name__ == "__main__":
    main()
