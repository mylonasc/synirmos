"""Storage failures independent of source adapters and concrete drivers."""


class GraphError(RuntimeError):
    """Base class for sink failures that keep the database handle safe."""


class GraphClosedError(GraphError):
    def __init__(self, operation: str) -> None:
        super().__init__(f"Graph store is closed; cannot {operation}")
        self.operation = operation


class IndexNotReadyError(GraphError):
    """Required indexes are missing/stale; an explicit writer barrier is needed."""


class ReadIntegrityError(GraphError):
    """Retained native history or its neutral audit cannot be authenticated."""


class WritePolicyError(GraphError):
    """The remaining hosted writer policy does not admit this write."""
