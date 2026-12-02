"""LangChain-backed extractor, importable from the neutral extraction seam.

This module exists so every ``Extractor`` port implementer — the local
``GlinerExtractor`` (``gliner.py``), the deterministic fakes
(``fakes.py``), and the agentic one here — can be imported from the
``synirmos.extraction`` package. It only *points* at the definition,
which stays in ``processing.agentic.jere_extractor`` next to the
LangChain plumbing it is built on (tool loop, prompts, parsing
contexts, attempt journal).

The import is lazy (PEP 562): merely importing this module — or the
parent ``synirmos.extraction`` package, whose ``__init__`` imports
nothing — never loads ``langchain``. The heavy dependency is pulled in
only when ``JereExtractor`` itself is first accessed, so offline,
model-free, and dependency-minimal environments keep working as long as
they do not touch the agent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..processing.agentic.jere_extractor import JereExtractor

__all__ = ["JereExtractor"]


def __getattr__(name: str) -> Any:
    if name == "JereExtractor":
        from ..processing.agentic.jere_extractor import JereExtractor

        return JereExtractor
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
