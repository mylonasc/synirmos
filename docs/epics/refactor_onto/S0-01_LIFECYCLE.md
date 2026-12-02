# S0-01 — Pre-refactor ontology and knowledge lifecycle workflows

**Status:** complete (documentation of current behavior). **Task:** S0-01.
**Code baseline:** `31941ed`; GestaltDB 0.17.0.

This is a historical baseline, not the current public API. Use the [migration
guide](MIGRATION.md) for current entry points. Technical contracts live in
[`ONTOLOGY_COMPILATION.md`](../../ONTOLOGY_COMPILATION.md),
[`ONTOLOGY_PERSISTENCE.md`](../../ONTOLOGY_PERSISTENCE.md),
[`GRAPH_CONTEXT_CONTRACTS.md`](../../GRAPH_CONTEXT_CONTRACTS.md) and
[`RETRIEVAL.md`](../../RETRIEVAL.md).

## A. Ontology authoring → release

```text
OntologyRegistry (mutable)
  register_class / register_property
  add_class_alias / add_property_alias
  set_contextualizing
  deprecate_class / deprecate_property
  merge_classes
        |
        v
  release(version, at, created_by, supersedes)
        |
        v
  OntologyRelease (immutable, fingerprinted)
```

- IDs are `onto:snake_name`, derived by `class_id_for`/`property_id_for`.
- Registration rejects duplicate IDs/names and unknown or inactive parents,
  domains and ranges; collisions fail instead of merging.
- Aliases attach without rewriting history; deprecation supersedes rather than
  deletes; merges retire absorbed classes, preserve their names as aliases and
  rewrite dependent domains/ranges/parents.
- `release()` freezes only **active** classes/properties and computes the
  semantic fingerprint; `validate_release` runs before return.
- Artifact I/O: `write_release_artifact`/`read_release_artifact` (JSON or TOML);
  reads verify the fingerprint and fail closed.

**Public entry points:** `synirmos.processing.ontology` exports
`OntologyClass`, `OntologyProperty`, `OntologyRegistry`, `OntologyRelease`,
`OntologyStatus`, `class_id_for`, `property_id_for`, `seed_document_ontology`.
Compilation lives in `processing.ontology.compiler`/`native`; artifact I/O in
`processing.ontology.artifacts`.

## B. Release → projections

```text
OntologyRelease
   |-- compile_schema ----------> ExtractionSchema (closed vocabulary)
   |-- NativeOntologyCompiler --> CompiledRelease
                                   |-- ExtractionSchema
                                   |-- GestaltDB CompiledOntology
                                   |-- CompilationBinding
```

- `compile_schema` validates the release, keeps active-only vocabulary, expands
  subclass alternatives, intersects inherited constraints and preserves empty
  sets as "no class".
- `NativeOntologyCompiler` emits `SubClassOf`/`SubPropertyOf` and singleton
  `Domain`/`Range`; multiple alternatives become
  `extraction_only_constraints` instead of native axioms.
- `CompilationBinding` binds release fingerprint, full artifact fingerprint,
  extraction-schema fingerprint, native profile/revision, mapping identity and
  extraction-only constraints.

**Public entry points:** `compile_schema`, `NativeOntologyCompiler`,
`CompiledRelease`, `CompilationBinding`.

## C. Release → publication → exact load

```text
OntologyMapper.project(release)
  1. OntologyArtifact (release + member manifest + compilation)
  2. OntologyClass/OntologyProperty member nodes
  3. SUBCLASS_OF / SUBPROPERTY_OF edges
  4. OntologyRelease activation marker (artifact id/fingerprint)
        |
        v
  bounded neutral writer (iter_write_batches)
        |
        v
  store.prepare_reads()

load_active_release(store, scope)
  -> open pinned GestaltScopedReader
  -> require COMPLETE scoped selection
  -> select approved activation (or explicit snapshot.ontology_release)
  -> verify artifact fingerprint, release fingerprint, every member fingerprint
  -> return OntologyRelease
```

- Publication may span several native transactions. Activation is last, so an
  interrupted prefix is never active.
- Fixed source/version retry keys reject divergent reuse before members.
- `load_active_release` raises on truncation, ambiguity, missing approval or
  member mutation; it never falls back to an older/mixed release.
- `GraphOntologyContextProvider.select` wraps the same read in
  `ApprovedOntologyContext`, binding the exact context, release, compilation and
  activation.

**Public entry points:** `OntologyMapper`, `load_active_release`,
`GraphOntologyContextProvider`, `ApprovedOntologyContext`,
`OntologyContextProvider`, `ontology_profile`, `WritePolicy`.

## D. Knowledge capture → cited retrieval (shared substrate)

```text
explicit source capture
  -> immutable bytes + neutral revision IDs
  -> deterministic parse/chunk with source spans
  -> lexical graph + optional embeddings
  -> extractor.propose (unapproved candidates)
  -> schema/byte validation + staging/review
  -> resolution + publication (supports, evidence, polarity, version identity)
  -> scoped pinned retrieval with citations
```

- The same neutral writer/reader/scope/evidence contracts serve documents and
  repository text; repository analysis is a projection, not a prerequisite.
- Ontology policy is selected through the trusted host's
  `OntologyContextProvider` under the borrowed reader's exact pin/scope.
- Retrieval admits one complete context, performs scoped lexical selection and
  contextualizing-predicate traversal, and returns actual quotes/spans/native
  versions.

**Entry points:** `runtime/orchestration.py`, `context/providers.py`,
`retrieval/retriever.py`, `core/context.py`, `core/graph.py`,
`storage/readers.py`. See the decoupling epic for the shared execution status.

## E. Boundaries an application must not cross

- Do not deserialize `WritePolicy`, `ScopeGrant`, `ApprovedOntologyContext` or
  approval from model output; the trusted host supplies them.
- Do not treat a native entailment as an approved extraction or observation.
- Do not publish a release through ad-hoc writes; use the mapper + activation
  protocol.
- Do not bypass a pin/scope by reading current data when a historical read is
  truncated or incomplete.
- Do not assume commit time equals source observation time or information
  horizon.

## Open questions

1. Should the publish/load seam be a single high-level API instead of
   mapper + writer + factory composition? (Stage 3/6.)
2. Which of these entry points are public commitments versus internal details?
   See INV-01.
