"""Conservative canonical resolution, entity linking, and reviewed merges."""

from .linking import (
    BaseEntityLinker,
    CompositeEntityLinker,
    ExactNameEntityLinker,
    FuzzyNameEntityLinker,
    LLMDisambiguatingEntityLinker,
    apply_link_proposals,
    canonical_representatives,
)
from .map import ResolutionMap, normalize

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
