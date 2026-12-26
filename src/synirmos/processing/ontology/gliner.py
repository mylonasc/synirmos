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

from typing import Any

from ...extraction.gliner import GlinerExtractor
from ...extraction.gliner_relex import GlinerRelexExtractor
from .compiler import compile_schema
from .models import OntologyRelease
from .vocabulary import Vocabulary, natural_phrase_label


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
    vocabulary = Vocabulary.from_release(release, schema)
    projected = vocabulary.extractor_options(projected=project_labels)
    projected.update(options)
    return extractor(schema, **projected)


__all__ = [
    "gliner_for_release",
    "natural_phrase_label",
    "relex_for_release",
]
