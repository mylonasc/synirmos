"""Backend-neutral contracts for a derived, single-scope retrieval index."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, JsonValue

from ..core.contracts import SHA256, ContractModel, NonBlank

ItemKind = Literal["entity", "relation", "chunk"]
SearchMode = Literal["lexical", "vector", "hybrid"]
VectorSearch = Literal["exact", "ann"]
MetadataFilter = Callable[[Mapping[str, JsonValue]], bool]


class IndexIdentity(ContractModel):
    """Bind a generation to a pinned scope, projection, and embedding configuration."""

    scope_fingerprint: SHA256
    projection_fingerprint: SHA256
    embedding_fingerprint: SHA256
    dimension: Annotated[int, Field(strict=True, gt=0, le=16384)]
    vector_search: VectorSearch = "exact"


class IndexItem(ContractModel):
    """Search projection; metadata is JSON and is not authorization or evidence."""

    item_id: NonBlank
    kind: ItemKind
    text: NonBlank
    embedding_text: NonBlank | None = None
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class EmbeddingModel(Protocol):
    """Narrow structural port implemented by LangChain Embeddings and test models."""

    def embed_documents(self, texts: list[str], /) -> list[list[float]]: ...

    def embed_query(self, text: str, /) -> list[float]: ...


@dataclass(frozen=True)
class SearchHit:
    item: IndexItem
    score: float
    lexical_rank: int | None = None
    vector_rank: int | None = None


class HybridIndex(ABC):
    """Build/reopen immutable searchable generations; no graph or model SDK types."""

    @classmethod
    @abstractmethod
    def build(
        cls,
        path: Path,
        identity: IndexIdentity,
        items: Sequence[IndexItem],
        embedder: EmbeddingModel,
    ) -> Self:
        """Index an already-authorized, pinned corpus at an unused local path."""

    @classmethod
    @abstractmethod
    def open(cls, path: Path, identity: IndexIdentity, embedder: EmbeddingModel) -> Self:
        """Reopen only the expected generation, without embedding documents again."""

    @abstractmethod
    def search(
        self,
        text: str,
        *,
        top_k: int = 10,
        mode: SearchMode = "hybrid",
        kind: ItemKind | None = None,
        metadata_filter: MetadataFilter | None = None,
        candidate_k: int | None = None,
    ) -> tuple[SearchHit, ...]:
        """Return ranked candidates under the snapshot and optional kind prefilter."""
