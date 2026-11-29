"""Share the runtime ledger across indexing and query embedding calls."""

from dataclasses import dataclass

from ..core.budgets import BudgetLedger
from .hybrid import EmbeddingModel


@dataclass(frozen=True)
class BudgetedEmbeddings:
    model: EmbeddingModel
    ledger: BudgetLedger

    def _reserve(self, texts: list[str]) -> None:
        sizes = [len(text.encode("utf-8")) for text in texts]
        self.ledger.reserve_embedding(
            text_bytes=sum(sizes), input_estimate=sum(max(1, (size + 3) // 4) for size in sizes)
        )

    def embed_documents(self, texts: list[str], /) -> list[list[float]]:
        if not texts:
            return []
        self._reserve(texts)
        return self.model.embed_documents(texts)

    def embed_query(self, text: str, /) -> list[float]:
        self._reserve([text])
        return self.model.embed_query(text)
