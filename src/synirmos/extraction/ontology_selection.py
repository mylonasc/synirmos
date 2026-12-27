"""Per-passage OntologySelector seam and optional 2-pass sliced local extraction.

Decouples the working vocabulary exposed to fast local extractors (GLiNER,
GLiNER-Relex, or callables) from the full authoritative ``ExtractionSchema``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.extraction import ExtractionCandidates, ExtractionOperation
from ..core.ports.extraction import Extractor
from ..embeddings.hybrid import SearchMode
from ..processing.ontology.hybrid_index import OntologyHybridIndex, OntologySearchHit
from ..processing.ontology.tbox import TBoxIndex
from ..processing.ontology.vocabulary import FULL_ONTOLOGY_SELECTOR_SPEC, OntologySlice

if TYPE_CHECKING:
    from ..retrieval.unified_search import KnowledgeSearchService

OntologyLike = Any

_CURIE_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_]{1,12}:[0-9]{4,10}\b")
_WORD_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{1,}")
_MAX_QUERY_CHARS = 1500
_METADATA_SEED_KEYS = ("heading", "title", "section", "topic", "glossary_terms", "tags")


@runtime_checkable
class OntologySelector(Protocol):
    """Select a bounded, self-consistent :class:`OntologySlice` for one passage."""

    @property
    def selector_spec(self) -> ArtifactSpec: ...

    def select(
        self,
        passage_text: str,
        ontology: OntologyLike,
        *,
        metadata: Mapping[str, Any] | None = None,
        prior_class_ids: Sequence[str] = (),
    ) -> OntologySlice: ...


class FullOntologySelector:
    """Default zero-overhead selector exposing the full authoritative ontology."""

    @property
    def selector_spec(self) -> ArtifactSpec:
        return FULL_ONTOLOGY_SELECTOR_SPEC

    def select(
        self,
        passage_text: str,
        ontology: OntologyLike,
        *,
        metadata: Mapping[str, Any] | None = None,
        prior_class_ids: Sequence[str] = (),
    ) -> OntologySlice:
        del passage_text, metadata, prior_class_ids
        return ontology.full_slice()


def _extract_deterministic_seeds(
    passage_text: str,
    tbox: TBoxIndex,
    *,
    metadata: Mapping[str, Any] | None = None,
    prior_class_ids: Sequence[str] = (),
    phrase_lookup: Mapping[str, tuple[str, ...]] | None = None,
    max_ngram: int = 4,
) -> list[str]:
    """Extract exact CURIEs, metadata hints, prior entity classes, and glossary phrase hits."""
    seeds: list[str] = []
    seen: set[str] = set()

    def _add(raw_id: str) -> None:
        cid = raw_id
        if cid not in tbox.active_classes:
            cid = tbox.external_id_to_class_id.get(raw_id) or tbox.external_id_to_class_id.get(
                raw_id.casefold()
            )
        if cid is None or cid not in tbox.active_classes:
            cid = tbox.native_label_to_id.get(raw_id)
        if cid is not None and cid in tbox.active_classes and cid not in seen:
            seen.add(cid)
            seeds.append(cid)

    # 1. Explicit CURIEs in passage text (e.g. PO:0009032)
    for curie in _CURIE_RE.findall(passage_text):
        _add(curie)

    # 2. Prior entity classes already present in context
    for raw_cid in prior_class_ids:
        _add(raw_cid)

    # 3. Structural metadata hints (heading, section, title, glossary_terms)
    meta_texts: list[str] = []
    if metadata:
        for key in _METADATA_SEED_KEYS:
            val = metadata.get(key)
            if isinstance(val, str) and val.strip():
                meta_texts.append(val.strip())
                for curie in _CURIE_RE.findall(val):
                    _add(curie)
            elif isinstance(val, (list, tuple, set)):
                for item in val:
                    if isinstance(item, str) and item.strip():
                        meta_texts.append(item.strip())
                        _add(item.strip())

    # 4. Exact n-gram phrase match against canonical names & EXACT synonyms
    if phrase_lookup:
        combined = " ".join([passage_text[:_MAX_QUERY_CHARS], *meta_texts])
        words = [w.casefold() for w in _WORD_RE.findall(combined)]
        total = len(words)
        for n in range(min(max_ngram, total), 0, -1):
            for i in range(total - n + 1):
                phrase = " ".join(words[i : i + n])
                matched = phrase_lookup.get(phrase)
                if matched:
                    for cid in matched:
                        _add(cid)
    return seeds


def _build_phrase_lookup(tbox: TBoxIndex) -> dict[str, tuple[str, ...]]:
    """Build deterministic lowercase name + EXACT synonym phrase lookup for glossary seeding."""
    buckets: dict[str, list[str]] = {}

    def _put(text: str, cid: str) -> None:
        words = [w.casefold() for w in _WORD_RE.findall(text)]
        if not words or len(words) > 4:
            return
        phrase = " ".join(words)
        if len(phrase) < 3:
            return
        lst = buckets.setdefault(phrase, [])
        if cid not in lst:
            lst.append(cid)

    for cid, cls in sorted(tbox.active_classes.items()):
        _put(cls.name, cid)
        for alias in cls.aliases:
            _put(alias, cid)
        for syn in cls.scoped_synonyms:
            if syn.scope == "EXACT":
                _put(syn.text, cid)
    return {k: tuple(v) for k, v in buckets.items()}


class HybridOntologySelector:
    """Selects a per-passage :class:`OntologySlice` using deterministic seeds + hybrid TBox search."""

    def __init__(
        self,
        search_source: KnowledgeSearchService | OntologyHybridIndex,
        *,
        max_classes: int = 20,
        max_predicates: int = 8,
        top_k: int = 12,
        hops: int = 1,
        mode: SearchMode = "hybrid",
        branch: str | None = None,
        subset: str | None = None,
        namespace: str | None = None,
        include_ancestors: bool = True,
        include_children: bool = False,
        include_descriptions: bool = True,
        glossary_exact_match: bool = True,
    ) -> None:
        if type(max_classes) is not int or max_classes < 1:
            raise ValueError("max_classes must be a positive integer")
        if type(max_predicates) is not int or max_predicates < 0:
            raise ValueError("max_predicates must be a non-negative integer")
        if type(top_k) is not int or top_k < 1:
            raise ValueError("top_k must be a positive integer")
        if type(hops) is not int or hops < 0:
            raise ValueError("hops must be a non-negative integer")
        if mode not in ("lexical", "vector", "hybrid"):
            raise ValueError(f"Unsupported search mode: {mode!r}")

        self._search_source = search_source
        self.max_classes = max_classes
        self.max_predicates = max_predicates
        self.top_k = top_k
        self.hops = hops
        self.mode: SearchMode = mode
        self.branch = branch
        self.subset = subset
        self.namespace = namespace
        self.include_ancestors = include_ancestors
        self.include_children = include_children
        self.include_descriptions = include_descriptions
        self.glossary_exact_match = glossary_exact_match
        self._phrase_cache: tuple[str, dict[str, tuple[str, ...]]] | None = None

    def _tbox_index(self) -> OntologyHybridIndex:
        if isinstance(self._search_source, OntologyHybridIndex):
            return self._search_source
        return self._search_source._require_ontology_index()

    def _phrase_lookup_for(self, ontology: OntologyLike) -> dict[str, tuple[str, ...]]:
        if self._phrase_cache is not None and self._phrase_cache[0] == ontology.fingerprint:
            return self._phrase_cache[1]
        lookup = _build_phrase_lookup(ontology.tbox)
        self._phrase_cache = (ontology.fingerprint, lookup)
        return lookup

    @property
    def selector_spec(self) -> ArtifactSpec:
        gen_id: str | None = None
        try:
            gen_id = self._tbox_index().generation_id
        except Exception:
            gen_id = None
        return ArtifactSpec(
            implementation="synirmos.extraction.ontology_selection:HybridOntologySelector",
            implementation_version="1",
            config_fingerprint=json_fingerprint(
                {
                    "max_classes": self.max_classes,
                    "max_predicates": self.max_predicates,
                    "top_k": self.top_k,
                    "hops": self.hops,
                    "mode": self.mode,
                    "branch": self.branch,
                    "subset": self.subset,
                    "namespace": self.namespace,
                    "include_ancestors": self.include_ancestors,
                    "include_children": self.include_children,
                    "include_descriptions": self.include_descriptions,
                    "glossary_exact_match": self.glossary_exact_match,
                    "ontology_index_generation": gen_id,
                }
            ),
        )

    def _build_query(self, passage_text: str, metadata: Mapping[str, Any] | None) -> str:
        parts: list[str] = []
        if metadata:
            for key in ("heading", "title", "section", "topic"):
                val = metadata.get(key)
                if isinstance(val, str) and val.strip():
                    parts.append(val.strip())
        if passage_text.strip():
            parts.append(passage_text.strip()[:_MAX_QUERY_CHARS])
        return " ".join(parts).strip()

    def select(
        self,
        passage_text: str,
        ontology: OntologyLike,
        *,
        metadata: Mapping[str, Any] | None = None,
        prior_class_ids: Sequence[str] = (),
    ) -> OntologySlice:
        tbox_index = self._tbox_index()
        if tbox_index.ontology.fingerprint != ontology.fingerprint:
            raise ValueError(
                "HybridOntologySelector index ontology fingerprint differs from active ontology"
            )

        phrase_lookup = self._phrase_lookup_for(ontology) if self.glossary_exact_match else None
        det_seeds = _extract_deterministic_seeds(
            passage_text,
            ontology.tbox,
            metadata=metadata,
            prior_class_ids=prior_class_ids,
            phrase_lookup=phrase_lookup,
        )

        query = self._build_query(passage_text, metadata)
        hits: tuple[OntologySearchHit, ...] = ()
        if query:
            hits = tbox_index.search(
                query,
                top_k=self.top_k,
                mode=self.mode,
                kind="ontology_class",
                branch=self.branch,
                subset=self.subset,
                namespace=self.namespace,
            )

        # Prioritize deterministic exact seeds (glossary / CURIE / prior context),
        # followed by hybrid search hits, then deterministic TBox closure.
        combined_seeds: list[OntologySearchHit | str] = list(det_seeds)
        combined_seeds.extend(hits)
        return tbox_index.expand_to_slice(
            combined_seeds,
            max_classes=self.max_classes,
            max_predicates=self.max_predicates,
            hops=self.hops,
            include_ancestors=self.include_ancestors,
            include_children=self.include_children,
            selector_spec=self.selector_spec,
        )


def select_upper_branch_classes(
    ontology: OntologyLike, *, max_classes: int = 16
) -> tuple[str, ...]:
    """Select broad upper-level branch classes (roots + depth-1 children) for Pass 1 spotting."""
    tbox = ontology.tbox
    roots = sorted(
        cid
        for cid, cls in tbox.active_classes.items()
        if not any(p in tbox.active_classes for p in cls.parent_ids)
    )
    selected: list[str] = []
    seen: set[str] = set()
    for root in roots:
        if len(selected) >= max_classes:
            break
        if root not in seen:
            seen.add(root)
            selected.append(root)
        # Prefer broad children with largest subclass subtrees
        children = sorted(
            tbox.children_by_parent.get(root, ()),
            key=lambda c: (-len(tbox.subclasses_of(c)), c),
        )
        for child in children:
            if len(selected) >= max_classes:
                break
            if child not in seen:
                seen.add(child)
                selected.append(child)
    return tuple(selected)


@dataclass
class TwoPassReport:
    """Diagnostics for one bounded 2-pass sliced local extraction run."""

    pass1_classes: int = 0
    pass1_spans: tuple[str, ...] = ()
    pass2_classes: int = 0
    pass2_predicates: int = 0
    slice_fingerprint: str | None = None


class TwoPassSlicedExtractor(Extractor):
    """Bounded 2-pass local extractor: broad branch spotting -> fine-grained leaf refinement.

    Reuses the underlying extractor's weights via ``.with_vocabulary()`` across
    both passes (zero checkpoint reloads).
    """

    def __init__(
        self,
        base_extractor: Extractor,
        ontology: OntologyLike,
        selector: HybridOntologySelector,
        *,
        broad_class_ids: Iterable[str] | None = None,
        broad_max_classes: int = 12,
        span_top_k: int = 3,
    ) -> None:
        if not callable(getattr(base_extractor, "with_vocabulary", None)):
            raise TypeError(
                "TwoPassSlicedExtractor requires an extractor supporting .with_vocabulary()"
            )
        self._base = base_extractor
        self._ontology = ontology
        self._selector = selector
        self._broad_ids = (
            tuple(broad_class_ids)
            if broad_class_ids is not None
            else select_upper_branch_classes(ontology, max_classes=broad_max_classes)
        )
        self._span_top_k = span_top_k
        self._broad_slice = ontology.slice(
            class_ids=self._broad_ids,
            predicate_ids=(),
            include_ancestors=False,
        )
        self.last_report: TwoPassReport = TwoPassReport()
        self._active_slice: OntologySlice | None = None

    @property
    def vocabulary_fingerprint(self) -> str | None:
        if self._active_slice is not None:
            return self._active_slice.slice_fingerprint
        return self._selector.selector_spec.fingerprint

    def with_vocabulary(self, vocabulary_slice: OntologySlice) -> TwoPassSlicedExtractor:
        clone = TwoPassSlicedExtractor(
            self._base,
            self._ontology,
            self._selector,
            broad_class_ids=self._broad_ids,
            span_top_k=self._span_top_k,
        )
        clone._active_slice = vocabulary_slice
        return clone

    def propose(self, operation: ExtractionOperation, *, run_id: str) -> ExtractionCandidates:
        text = operation.subject.text
        # Pass 1: Spot candidate entity mentions with broad upper-level vocabulary
        pass1_extractor = self._base.with_vocabulary(self._broad_slice)  # type: ignore[attr-defined]
        pass1_op = operation.model_copy(
            update={
                "profile": operation.profile.model_copy(
                    update={"vocabulary_fingerprint": self._broad_slice.slice_fingerprint}
                )
            }
        )
        pass1_candidates = pass1_extractor.propose(pass1_op, run_id=run_id)
        spotted_spans = tuple(
            dict.fromkeys(e.name.strip() for e in pass1_candidates.entities if e.name.strip())
        )

        # Pass 2: Refine spotted spans via hybrid TBox search into fine-grained leaf classes
        tbox_index = self._selector._tbox_index()
        refined_seeds: list[OntologySearchHit | str] = []
        for span_text in spotted_spans[:12]:
            hits = tbox_index.search(
                span_text,
                top_k=self._span_top_k,
                mode=self._selector.mode,
                kind="ontology_class",
                branch=self._selector.branch,
                subset=self._selector.subset,
                namespace=self._selector.namespace,
            )
            refined_seeds.extend(hits)

        passage_slice = self._selector.select(text, self._ontology)
        for cls in passage_slice.vocabulary.classes:
            refined_seeds.append(cls.class_id)
        if self._active_slice is not None:
            for cls in self._active_slice.vocabulary.classes:
                refined_seeds.append(cls.class_id)

        refined_slice = tbox_index.expand_to_slice(
            refined_seeds,
            max_classes=self._selector.max_classes,
            max_predicates=self._selector.max_predicates,
            hops=self._selector.hops,
            include_ancestors=self._selector.include_ancestors,
            include_children=self._selector.include_children,
            selector_spec=self._selector.selector_spec,
        )
        self.last_report = TwoPassReport(
            pass1_classes=len(self._broad_slice.vocabulary.classes),
            pass1_spans=spotted_spans,
            pass2_classes=len(refined_slice.vocabulary.classes),
            pass2_predicates=len(refined_slice.vocabulary.properties),
            slice_fingerprint=refined_slice.slice_fingerprint,
        )
        pass2_extractor = self._base.with_vocabulary(refined_slice)  # type: ignore[attr-defined]
        pass2_op = operation.model_copy(
            update={
                "profile": operation.profile.model_copy(
                    update={"vocabulary_fingerprint": refined_slice.slice_fingerprint}
                )
            }
        )
        pass2_candidates = pass2_extractor.propose(pass2_op, run_id=run_id)
        return pass2_candidates.model_copy(update={"operation": operation})
