"""Modular local workspace package: KnowledgeBase coordinator and report models."""

from .kb import KnowledgeBase
from .models import (
    IngestManyReport,
    IngestReport,
    LocalDocument,
    Observation,
    StructureReport,
    WithdrawalReport,
)
from .progress import (
    ProgressCallback,
    ProgressOperation,
    ProgressPhase,
    ProgressUpdate,
)

__all__ = [
    "IngestManyReport",
    "IngestReport",
    "KnowledgeBase",
    "LocalDocument",
    "Observation",
    "ProgressCallback",
    "ProgressOperation",
    "ProgressPhase",
    "ProgressUpdate",
    "StructureReport",
    "WithdrawalReport",
]
