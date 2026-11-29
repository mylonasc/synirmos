# Closed extraction constraints and native logical compilation

These are distinct trust boundaries, not two interchangeable reasoners.
Release fingerprints/references/aliases are validated before either compiles.
Registry release creation itself now refuses inconsistent dangling vocabularies.

## Extraction schema v2 (breaking)

`compile_schema(release)` produces a deeply immutable `ExtractionSchema`.
Domain/range maps are canonical JSON-backed finite sets; changing a caller's
original nested lists or a serialized copy cannot mutate the compiled policy.
Every subject/object class must belong to the closed vocabulary, even when a
predicate has no restriction. A missing map entry is unconstrained; an explicit
empty set permits **no** class (important for disjoint inherited constraints).

Subclass alternatives are expanded over active registry classes. Property
ancestry contributes intersected restrictions: alternatives within one domain
or range are disjunctive, independent inherited constraints are conjunctive.
The registry and compiled schema use the same finite admissibility helper.
Inactive/dangling parents fail rather than silently broaden acceptance.

This is application proposal admissibility, not native entailment. v1 schemas
must be explicitly recompiled; their old empty-map semantics are not silently
reinterpreted. Profile/schema fingerprints change. The superseded dictionary-
returning `OntologyRegistry.compile_schema()` is removed; in-tree consumers use
the same validated `compile_schema(release)` function as extraction.

## Native selected subset

`NativeOntologyCompiler(cache_size=64).compile(release)` returns a frozen
`CompiledRelease` containing that schema, GestaltDB's actual `CompiledOntology`
and a serializable `CompilationBinding`:

- exact application release vocabulary fingerprint and full artifact fingerprint
  (including creator/time/supersession),
- extraction-schema fingerprint, native revision/profile and mapping identity,
- explicit `extraction_only_constraints` for alternative domain/range lists.

The adapter emits native subclass/subproperty axioms and **singleton** native
domains/ranges. Multiple registry alternatives are not converted to several
native axioms, which would incorrectly infer all types. Such constraints remain
explicitly extraction-only. No selected semantics is silently pretended native.
Unsupported metamodel constructs cannot enter this mapper through extra fields.

GestaltDB's bounded `CompiledSchemaCache` reuses immutable logical plans. A
metadata-only application change can reuse the same logical revision while its
full application binding differs. Compilation has no database, acquisition,
model calls, evaluation or global rule activation. Tests execute real native
Datalog rules with source-axiom origins for the admitted logical subset; this
does not approve extracted facts, equality merges or autonomous publication.

The binding is now persisted in the ontology v3 artifact, authenticated by its
final activation and re-derived/verified through `GraphOntologyContextProvider`
on the borrowed retrieval reader's same pin/grant. The neutral provider port
does not import native framework types; `CompilationBinding` lives with the pure
ontology values. One complete admitted context is reused by reference retrieval.
See `ONTOLOGY_PERSISTENCE.md` for explicit v1/v2 reconstruction, never silent data
conversion, and `RETRIEVAL.md` for trust/budget/citation boundaries. The complete
validated reviewed/publication/runtime vertical is still required acceptance.

## Registry merges

Reviewed registry class merges retain retired source records/aliases but rewrite
active dependent class parents and property domain/range references to the
survivor. Absorbed parent/self references are removed and duplicate alternatives
collapsed; previous immutable releases are unchanged. Slug-ID collisions fail
before merging. New properties cannot refer to inactive classes/parents. Self-
aliases are legal; cross-owner/class-property namespace collisions are not.
