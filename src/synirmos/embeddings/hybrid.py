"""Backend-neutral contracts for a derived, single-scope retrieval index."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, JsonValue, model_validator

from ..core.contracts import SHA256, ArtifactSpec, ContractModel, NonBlank, json_fingerprint

ItemKind = Literal["entity", "relation", "chunk"]
SearchMode = Literal["lexical", "vector", "hybrid"]
VectorSearch = Literal["exact", "ann"]
MetadataFilter = Callable[[Mapping[str, JsonValue]], bool]
VectorDimension = Annotated[int, Field(strict=True, gt=0, le=16384)]


class IndexerConfig(ContractModel):
    """Serializable recipe; no credentials, runtime handles, or callables."""

    provider: NonBlank
    model: NonBlank
    model_revision: NonBlank
    model_options_fingerprint: SHA256
    dimension: VectorDimension
    projection: ArtifactSpec
    metric: Literal["cosine"] = "cosine"
    vector_search: VectorSearch = "exact"

    @property
    def embedding_fingerprint(self) -> str:
        return json_fingerprint(
            self.model_dump(mode="json", exclude={"projection", "vector_search"})
        )


class IndexIdentity(ContractModel):
    """Bind a generation to a pinned scope, projection, and embedding configuration."""

    scope_fingerprint: SHA256
    projection_fingerprint: SHA256
    embedding_fingerprint: SHA256
    dimension: VectorDimension
    vector_search: VectorSearch = "exact"
    configuration: IndexerConfig | None = None

    @model_validator(mode="after")
    def recipe_matches_identity(self) -> Self:
        config = self.configuration
        if config is not None and (
            self.dimension != config.dimension
            or self.vector_search != config.vector_search
            or self.embedding_fingerprint != config.embedding_fingerprint
        ):
            raise ValueError("index identity disagrees with its embedding recipe")
        return self

    @property
    def generation_id(self) -> str:
        return json_fingerprint(self.model_dump(mode="json"))


class VectorReference(ContractModel):
    """A generation-qualified pointer to a sidecar item, not an access grant."""

    generation_id: SHA256
    item_id: NonBlank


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
    def lookup(self, item_id: str) -> IndexItem | None:
        """Fetch an item by ID from this already-authorized generation."""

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
