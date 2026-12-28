"""Conservative canonical resolution, entity linking, and reviewed merges."""

from typing import TYPE_CHECKING

from ..core.linking import normalize
from .linking import (
    BaseEntityLinker,
    CompositeEntityLinker,
    ExactNameEntityLinker,
    FuzzyNameEntityLinker,
    LLMDisambiguatingEntityLinker,
    apply_link_proposals,
    canonical_representatives,
)

if TYPE_CHECKING:
    from .map import ResolutionMap

__all__ = [
    "BaseEntityLinker",
    "CompositeEntityLinker",
    "ExactNameEntityLinker",
    "FuzzyNameEntityLinker",
    "LLMDisambiguatingEntityLinker",
    "ResolutionMap",
    "apply_link_proposals",
    "canonical_representatives",
    "normalize",
]


def __getattr__(name: str):
    if name == "ResolutionMap":
        from .map import ResolutionMap

        return ResolutionMap
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
