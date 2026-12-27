"""Neutral extraction seam: compiled schema to proposer profile and generic runs.

A compiled ontology release becomes an :class:`ExtractionSchema` via
``processing.ontology.compiler.compile_schema``. This module is the rest of
the seam on the neutral side, without importing agents, models, storage, or
ontology state:

- :func:`allowlist_for_schema` derives the exact flat proposer allow-list
  (classes and predicates, verbatim). Domain/range alternatives stay
  downstream in :func:`validate_proposal`; the proposer treats both lists as
  sets and must never fold predicates or invent identifiers.
- :func:`profile_for_schema` binds that schema fingerprint plus the ontology
  release into an :class:`ExtractionProfile`, so every operation carries its
  ontology version and cache identity changes with the vocabulary.
- :func:`propose_and_validate` runs any :class:`Extractor` port implementer
  (deterministic fakes in ``extraction/fakes.py``, the local
  ``GlinerExtractor`` in ``extraction/gliner.py``, or the LangChain
  ``JereExtractor`` in ``processing/agentic/jere_extractor.py``)
  through the same trust boundary: operation/run lineage checks, schema
  admissibility with explicit gaps, and byte verification that fails closed.
  Nothing is published here.
"""

from __future__ import annotations

from time import perf_counter

from ..core.contracts import ArtifactSpec, json_fingerprint
from ..core.extraction import (
    ExtractionCandidates,
    ExtractionLimits,
    ExtractionOperation,
    ExtractionProfile,
)
from ..core.logging import get_logger, log_stage
from ..core.models import CoverageGap
from ..core.ports.extraction import Extractor
from .schema import ExtractionSchema
from .validation import validate_proposal

_LOGGER = get_logger(__name__)


def allowlist_for_schema(schema: ExtractionSchema) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Derive the exact flat proposer allow-list for a compiled schema.

    This is the vocabulary half of the neutral extraction seam: it hands a
    candidate proposer the closed set of class and predicate identifiers it
    is permitted to emit, as verbatim copies of
    ``ExtractionSchema.allowed_classes`` and
    ``ExtractionSchema.allowed_predicates`` (``src/synirmos/extraction/schema.py``).
    The proposer must treat both lists as exact sets — no folding one
    predicate into another, no inventing identifiers outside the lists.

    Domain/range maps are deliberately excluded from the return value even
    though the schema carries them. Multiple allowed domain/range classes are
    *alternatives* (any one of them may apply), not conjunctive native
    axioms, so enforcing them at proposal time would over-constrain the
    proposer. Admissibility against those maps stays downstream in
    ``validate_proposal`` (``src/synirmos/extraction/validation.py``), which
    drops violating candidates and records an explicit gap per exclusion.

    Args:
        schema: Compiled ontology view produced upstream by
            ``compile_schema`` (``src/synirmos/processing/ontology/compiler.py``)
            from an ``OntologyRelease``. Only its allow-list fields are read;
            the returned tuples are copies, so mutating them cannot affect
            the schema.

    Returns:
        ``(classes, predicates)`` as plain tuples, in schema order. Feed
        them directly to a proposer's closed vocabulary — e.g.
        ``ProposerVocabulary`` (``src/synirmos/processing/agentic/vocabulary.py``),
        which performs membership-only checks against exactly these lists.

    Upstream/downstream:
        Upstream is the ontology release and ``compile_schema``; changing the
        release's allowed classes or predicates changes ``schema.fingerprint``,
        which ``profile_for_schema`` binds into the operation's profile so
        cached proposals are invalidated. Downstream, ``propose_and_validate``
        runs the proposer and ``validate_proposal`` re-checks every emitted
        ``class_id``/``predicate_id`` with ``schema.check_class`` /
        ``schema.check_predicate`` — the allow-list guides the proposer, but
        validation is what enforces it.
    """

    return (tuple(schema.allowed_classes), tuple(schema.allowed_predicates))


def profile_for_schema(
    schema: ExtractionSchema,
    *,
    ontology_release: str,
    task: ArtifactSpec,
    model: ArtifactSpec,
    prompt: ArtifactSpec,
    tools: ArtifactSpec,
    limits: ExtractionLimits | None = None,
    vocabulary_fingerprint: str | None = None,
) -> ExtractionProfile:
    """Bind a compiled schema and ontology release into an extraction profile.

    This is the identity half of the neutral extraction seam: it packages
    *which ontology version* and *which agent configuration* an extraction run
    belongs to, so that every ``ExtractionOperation``
    (``src/synirmos/core/extraction.py``) carries its full provenance and
    cache identity. Two runs against different ontology releases or different
    model/prompt/tool configurations get different profiles and therefore
    never share cached proposals.

    Args:
        schema: Compiled ontology view from ``compile_schema``
            (``src/synirmos/processing/ontology/compiler.py``). Only
            ``schema.fingerprint`` is stored in the profile; the schema
            itself travels separately alongside ``propose_and_validate`` so
            validation can re-check it.
        ontology_release: Nonblank identifier of the exact ontology release
            the schema was compiled from (e.g. a release tag or version
            string). Blank values raise ``ValueError`` because an operation
            without a pinned release cannot be traced back to its
            vocabulary.
        task: ``ArtifactSpec`` (``src/synirmos/core/contracts.py``)
            identifying the extraction task implementation and version —
            the "what is being asked" half of the agent configuration.
        model: ``ArtifactSpec`` identifying the model/provider build behind
            the proposer (e.g. which ``Extractor`` port implementer and
            model ID will consume this profile).
        prompt: ``ArtifactSpec`` identifying the prompt version, so prompt
            wording changes invalidate previously cached proposals.
        tools: ``ArtifactSpec`` identifying the tool-spec build available
            to the proposer.
        limits: Optional ``ExtractionLimits``
            (``src/synirmos/core/extraction.py``) bounding the run
            (context/observation/proposal caps). When omitted, a default
            ``ExtractionLimits()`` is used; these are library
            configuration, not a TOML surface.

    Returns:
        An ``ExtractionProfile`` carrying ``schema_fingerprint``,
        ``ontology_release``, the four artifact specs, and the limits.
        Attach it to an ``ExtractionOperation`` together with an
        ``ExtractionSubject`` (the captured text span plus visibility) and
        pass the operation to ``propose_and_validate``.

    Upstream/downstream:
        Upstream is the ontology release pipeline (compile → schema → this
        profile → operation). Downstream, ``validate_proposal``
        (``src/synirmos/extraction/validation.py``) rejects candidates
        whose ``operation.profile.schema_fingerprint`` does not match the
        schema they are validated against, forcing callers to rebuild the
        operation instead of silently mixing vocabularies. The JERE
        provider's own cache key additionally incorporates these profile
        fields (see ``processing/agentic/jere_extractor.py``), so a
        release or configuration change is a cache miss, never a stale hit.
    """

    if not isinstance(ontology_release, str) or not ontology_release.strip():
        raise ValueError("profile_for_schema requires a nonblank ontology_release")
    return ExtractionProfile(
        task=task,
        model=model,
        prompt=prompt,
        tools=tools,
        schema_fingerprint=schema.fingerprint,
        ontology_release=ontology_release,
        vocabulary_fingerprint=vocabulary_fingerprint,
        limits=limits if limits is not None else ExtractionLimits(),
    )


def _derived_extractor_specs(
    extractor: Extractor,
) -> tuple[ArtifactSpec, ArtifactSpec, ArtifactSpec, ArtifactSpec]:
    cls = type(extractor)
    impl = f"{cls.__module__}:{cls.__qualname__}"
    version = str(getattr(extractor, "version", "1"))
    default_task = ArtifactSpec(
        implementation=impl,
        implementation_version=version,
        config_fingerprint=json_fingerprint({"implementation": impl, "version": version}),
    )

    def role(attr: str, fallback: ArtifactSpec) -> ArtifactSpec:
        value = getattr(extractor, attr, None)
        return value if isinstance(value, ArtifactSpec) else fallback

    def unused(name: str) -> ArtifactSpec:
        return ArtifactSpec(
            implementation=f"{impl}/no-{name}",
            implementation_version="0",
            config_fingerprint=json_fingerprint({}),
        )

    return (
        role("task_spec", default_task),
        role("model_spec", unused("model")),
        role("prompt_spec", unused("prompt")),
        role("tools_spec", unused("tools")),
    )


def profile_for_extractor(
    extractor: Extractor,
    schema: ExtractionSchema,
    *,
    ontology_release: str,
    limits: ExtractionLimits | None = None,
    task: ArtifactSpec | None = None,
    model: ArtifactSpec | None = None,
    prompt: ArtifactSpec | None = None,
    tools: ArtifactSpec | None = None,
    vocabulary_fingerprint: str | None = None,
) -> ExtractionProfile:
    """Derive an ``ExtractionProfile`` from the actual extractor component.

    Reads ``task_spec``, ``model_spec``, ``prompt_spec``, and ``tools_spec``
    when the extractor exposes them, and truthfully marks unused roles as
    ``no-model`` / ``no-prompt`` / ``no-tools`` rather than inventing dummy
    model or prompt specifications for deterministic or parser-driven extractors.
    """

    if not isinstance(extractor, Extractor):
        raise TypeError("extractor must implement the neutral Extractor port")
    derived_task, derived_model, derived_prompt, derived_tools = _derived_extractor_specs(extractor)
    derived_vocab = (
        vocabulary_fingerprint
        if vocabulary_fingerprint is not None
        else getattr(extractor, "vocabulary_fingerprint", None)
    )
    return profile_for_schema(
        schema,
        ontology_release=ontology_release,
        task=task or derived_task,
        model=model or derived_model,
        prompt=prompt or derived_prompt,
        tools=tools or derived_tools,
        limits=limits,
        vocabulary_fingerprint=derived_vocab,
    )


def propose_and_validate(
    operation: ExtractionOperation,
    extractor: Extractor,
    schema: ExtractionSchema,
    original: bytes,
    *,
    run_id: str,
    source: str = "extraction",
) -> tuple[ExtractionCandidates, tuple[CoverageGap, ...]]:
    """Run any ``Extractor`` port implementer through the validation boundary.

    This is the single trust boundary between *proposing* candidates and
    *admitting* them for downstream use. It works in two phases — lineage
    guards around the proposer's output, then schema/byte validation — and
    it performs no writes of any kind: no staging, no resolution, no graph
    publication. Admitted candidates still require review, canonical
    resolution, and approval downstream (``src/synirmos/staging/store.py``
    for staging, ``src/synirmos/runtime/publication.py`` for publication).

    Phase 1 — lineage guards (fail fast, before validation):

    - ``run_id`` must be nonblank and ``extractor`` must implement the
      neutral ``Extractor`` port (``src/synirmos/core/ports/extraction.py``:
      a one-method protocol, ``propose(operation, *, run_id)``), otherwise
      ``ValueError``/``TypeError`` is raised without invoking anything.
    - The proposer is invoked as ``extractor.propose(operation,
      run_id=run_id)``. Any of the port implementers may be used
      interchangeably here: deterministic fakes
      (``src/synirmos/extraction/fakes.py``), the model-free local
      ``GlinerExtractor`` (``src/synirmos/extraction/gliner.py``), or the
      LangChain ``JereExtractor``
      (``src/synirmos/processing/agentic/jere_extractor.py``).
    - The returned value must be ``ExtractionCandidates`` bound to this
      exact ``operation.operation_id`` and this exact ``run_id``; a
      proposer that answers for a different operation or run raises
      instead of leaking foreign candidates into this run's lineage.

    Phase 2 — admission (delegated to ``validate_proposal`` in
    ``src/synirmos/extraction/validation.py``):

    - The operation profile's ``schema_fingerprint`` must match ``schema``,
      so a stale operation can never be validated against a newer
      vocabulary.
    - Every entity ``class_id`` and relation ``predicate_id`` is checked
      against the schema allow-list (see ``allowlist_for_schema``); schema
      violations exclude the offending candidate plus its dependent
      relations, each exclusion recorded as an explicit ``CoverageGap``.
    - Every evidence span is byte-verified against ``original``; byte
      mismatches fail closed by raising ``ContentMismatchError``
      (``src/synirmos/core/documents.py``) rather than degrading into a
      silent gap.

    Args:
        operation: The extraction run to execute, carrying its
            ``ExtractionProfile`` (built by ``profile_for_schema``) and its
            ``ExtractionSubject`` (captured revision, source span, text,
            and visibility from ``src/synirmos/core/extraction.py``).
        extractor: Any ``Extractor`` port implementer that will propose
            candidates with caller-local keys, closed-vocabulary
            classes/predicates, polarity, and byte-verified evidence
            spans. It mints no canonical IDs and performs no domain/range
            inference.
        schema: The same compiled ``ExtractionSchema`` the operation's
            profile was built from; fingerprint mismatches raise.
        original: The immutable captured source bytes the subject text was
            extracted from. Evidence spans are verified against these
            bytes, so pass the exact capture — not re-fetched, re-decoded,
            or otherwise reconstructed content.
        run_id: Nonblank identifier for this proposal attempt. It threads
            through the candidates, the proposer's own cache/provenance
            (e.g. the JERE provider's run lineage), and any persisted
            staging record, keeping retried attempts distinguishable.
        source: Label recorded on any emitted ``CoverageGap`` identifying
            which pipeline stage produced the gap (default
            ``"extraction"``).

    Returns:
        ``(candidates, gaps)`` where ``candidates`` keep the same
        operation/run lineage with only admissible, byte-supported
        proposals, and ``gaps`` is a tuple of ``CoverageGap``
        (``src/synirmos/core/models.py``) — one per schema exclusion.
        An empty ``gaps`` tuple means everything proposed was admitted;
        abstention surfaces as empty candidates, not as an error.

    Raises:
        ValueError: Blank ``run_id``; candidates bound to a different
            operation or run; or operation/schema fingerprint mismatch.
        TypeError: ``extractor`` does not implement the ``Extractor``
            port, or ``propose`` returned something other than
            ``ExtractionCandidates``.
        ContentMismatchError: Any evidence span does not match ``original``
            — untrusted bytes fail the whole call, never a single gap.

    Upstream/downstream:
        Upstream: ontology release → ``compile_schema`` → schema →
        ``profile_for_schema`` → operation (profile + subject) → this
        function with any port implementer. Downstream: the returned
        candidates are eligible for persistent staging, explicit review,
        canonical resolution, and idempotent publication — each a separate
        decision owned outside this module. Executable end-to-end examples
        of this seam are ``examples/onto_kg/notebooks/07_jere_to_kg.ipynb``
        (JERE provider), ``08_gliner_extractor.ipynb`` (local extractor),
        and ``00_quickstart.ipynb``; conformance is pinned by
        ``tests/test_extraction_seam.py`` and
        ``tests/test_jere_publication.py``.
    """

    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("propose_and_validate requires a nonblank run_id")
    if not isinstance(extractor, Extractor):
        raise TypeError("extractor must implement the neutral Extractor port")
    started = perf_counter()
    with log_stage("extraction", run_id=run_id, extractor=type(extractor).__name__):
        candidates = extractor.propose(operation, run_id=run_id)
        if not isinstance(candidates, ExtractionCandidates):
            raise TypeError("extractor must return ExtractionCandidates")
        if candidates.operation.operation_id != operation.operation_id:
            raise ValueError("extractor returned candidates for a different operation")
        if candidates.run_id != run_id:
            raise ValueError("extractor returned candidates for a different run_id")
        with log_stage("extraction.validation"):
            admitted, gaps = validate_proposal(candidates, schema, original, source=source)
            _LOGGER.info(
                "Validated proposal in %.1fms: proposed=%d/%d admitted=%d/%d gaps=%d",
                (perf_counter() - started) * 1000.0,
                len(candidates.entities),
                len(candidates.relations),
                len(admitted.entities),
                len(admitted.relations),
                len(gaps),
            )
            return admitted, gaps
