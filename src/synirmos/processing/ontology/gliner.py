"""Project an ontology release onto the GLiNER extraction adapters.

The release's class/property *names* and *definitions* are what condition the
open-vocabulary span models: names become the model-facing labels and
definitions become label descriptions (only entity descriptions reach the
gliner v1 relex backend; it has no relation-description conditioning).

**Label shape matters (measured, 2026-12, Drammar + Baskerville probe).** The
GLiNER-family checkpoints are trained on natural-word and natural-phrase
labels (``person``, ``works for``). CamelCase compounds (``holdsAsset``,
``controlsInstrument``) are out-of-distribution: relation scores collapse to
0.2-0.7 and often fall entirely under any reasonable gate, so the extractor
reports ``relations_seen=0`` with every pipeline drop counter at zero — the
model, not the pipeline, found nothing (#119). ``natural_phrase_label`` below
therefore splits camelCase names into spaced lowercase phrases before the
labels reach the model. This is a *model-facing view only*: ontology IDs and
release names stay canonical, the projection is collision-resolved
deterministically, and the extractor task fingerprint already includes the
label maps, so cached profiles/candidates invalidate honestly when the
projection changes (Refs #149).
"""

from __future__ import annotations

import re
from typing import Any

from ...extraction.gliner import GlinerExtractor
from ...extraction.gliner_relex import GlinerRelexExtractor
from .compiler import compile_schema
from .models import OntologyRelease

#: lower->Upper (``holdsAsset``) and acronym->word (``XMLParser``) boundaries.
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def natural_phrase_label(name: str) -> str:
    """Project an ontology member name to a natural-phrase model label.

    Deterministic and lossless for round-tripping back through the
    extractor's casefolded reverse map: underscores become spaces, ASCII
    camelCase boundaries are split, and words containing lowercase letters
    are lowercased (``holdsAsset`` -> ``holds asset``, ``ConflictedAlly`` ->
    ``conflicted ally``, ``works_for`` -> ``works for``, ``Person`` ->
    ``person``). All-caps acronym runs are kept verbatim (``CCH`` stays
    ``CCH``). Collision resolution happens in ``_projected_names`` before
    any label reaches an extractor.
    """

    spaced = _CAMEL_BOUNDARY.sub(" ", name.replace("_", " "))
    words = [word for word in spaced.split() if word]
    words = [word if word.isupper() else word.lower() for word in words]
    return " ".join(words)


def _projected_names(names: dict[str, str]) -> dict[str, str]:
    """Apply :func:`natural_phrase_label` with deterministic collision fallback.

    IDs are processed in sorted order; an ID whose projected label would
    collide with an earlier one keeps its raw name instead (a release with
    both ``holdsAsset`` and ``holds_asset`` never silently merges their
    model behaviour). Genuine collisions on the raw names stay a hard error
    in the extractor's own collision-checked round trip.
    """

    projected: dict[str, str] = {}
    taken: set[str] = set()
    for entity_id in sorted(names):
        raw = names[entity_id]
        phrase = natural_phrase_label(raw)
        if phrase.casefold() not in taken:
            projected[entity_id] = phrase
            taken.add(phrase.casefold())
        else:
            projected[entity_id] = raw
            taken.add(raw.strip().casefold())
    return projected


def gliner_for_release(
    release: OntologyRelease, *, project_labels: bool = True, **options: Any
) -> GlinerExtractor:
    """Build a GLiNER2.5 adapter conditioned on the release vocabulary.

    ``project_labels=True`` (default) feeds the model natural-phrase label
    views of the release names (see the module docstring and Refs #149);
    pass ``False`` to send raw release names verbatim. Explicit
    ``class_labels``/``predicate_labels`` overrides in ``options`` are not
    combined with the projection — pass them only when you own the labels.
    """

    return _for_release(GlinerExtractor, release, project_labels, options)


def relex_for_release(
    release: OntologyRelease, *, project_labels: bool = True, **options: Any
) -> GlinerRelexExtractor:
    """Build a GLiNER-relex adapter conditioned on the release vocabulary.

    Same label semantics as :func:`gliner_for_release`; the projection
    matters even more here because relex scores *relation* labels, which
    collapse to near-zero for camelCase compounds (#119).
    """

    return _for_release(GlinerRelexExtractor, release, project_labels, options)


def _for_release(extractor, release, project_labels: bool, options: dict[str, Any]):
    schema = compile_schema(release)
    classes = set(schema.allowed_classes)
    predicates = set(schema.allowed_predicates)
    class_names = {item.class_id: item.name for item in release.classes if item.class_id in classes}
    predicate_names = {
        item.property_id: item.name for item in release.properties if item.property_id in predicates
    }
    if project_labels:
        class_names = _projected_names(class_names)
        predicate_names = _projected_names(predicate_names)
    return extractor(
        schema,
        class_labels=class_names,
        predicate_labels=predicate_names,
        label_descriptions={
            item.class_id: item.definition
            for item in release.classes
            if item.class_id in classes and item.definition.strip()
        },
        predicate_descriptions={
            item.property_id: item.definition
            for item in release.properties
            if item.property_id in predicates and item.definition.strip()
        },
        **options,
    )


__all__ = [
    "gliner_for_release",
    "natural_phrase_label",
    "relex_for_release",
]
