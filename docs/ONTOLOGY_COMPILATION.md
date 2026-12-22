# Closed extraction constraints and native logical compilation

These are distinct trust boundaries, not two interchangeable reasoners.
Release fingerprints/references/aliases are validated before either compiles.
Registry release creation refuses inconsistent dangling vocabularies.

## Extraction schema v2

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
reinterpreted. Rebuild extraction profiles with the fingerprint returned by
`compile_schema(release)`.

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

### Property entailment

Use `OntologyProperty.entailment` for transitivity, symmetry or inverses. For
example, after declaring `onto:follows` as an object property:

```python
from synirmos.processing.ontology import OntologyProperty, PropertyEntailment

precedes = OntologyProperty(
    property_id="onto:precedes",
    name="Precedes",
    entailment=PropertyEntailment(transitive=True, inverse_of="onto:follows"),
)
```

`OntologyDocument` writes the corresponding OWL statements and checks them
against the policy manifest on import. The declarations change native inference,
not what a model is allowed to extract.

### Ordered property chains

`OntologyProperty.chains` accepts `PropertyChainDeclaration(steps=(p, q, ...))`:
an ordered composition of 2..8 declared ontology property IDs whose result is
the declaring property itself (`r(X, Z) :- p(X, Y), q(Y, Z)`). Step order is
significant and repetition is allowed; the declaring property cannot appear in
its own steps (declare `transitive` instead), duplicate declarations are
refused, and `validate_release` requires every step to be a declared object
property of the same release. Chains are entailment, never extraction policy:
they add no proposable predicate and change no domain/range admissibility.

Chains are **manifest-only**. `owl:propertyChainAxiom` needs an RDF list whose
head is a blank node, so the Turtle document never carries or derives chain
declarations (the `owl:hasKey` blank-node precedent); strict import rejects any
chain-axiom triple instead of discarding it, and manifest tampering
(`{"chains": [...]}` edited or removed) fails closed against the manifest
fingerprint. Removing the key from a verified manifest intentionally drops the
chain. Only omission or an empty JSON array declares no chains. Other shapes
(including `null`) fail even if the manifest digest was recomputed.

A release that declares chains compiles through mapping
`implementation_version` `3` (`CHAIN_MAPPING`, which nests the Horn config);
entailment-only releases keep `2` and undeclared releases keep `1`, so every
pre-chain release fingerprint, pin and compilation binding stays byte-identical.
Mapping selection considers the whole active release, independent of property
order. If a draft mixed release was activated with mapping 2, publish a new
verified release rather than rewriting the old binding or bypassing verification.
Chains are native-program entailment only: `retrieval.rules` keeps its
single-step inverse/symmetric/subproperty expansions and never turns a chain
into a retrieval `derived` rule (inference at query time stays the opt-in
reasoning path). Tests:
`tests/test_ontology_document.py::test_property_chain_round_trips_and_executes_natively`
and the chain validation/rejection tests beside it.

The binding is persisted in the ontology v4 bundle (and read back from frozen
historical v3 artifacts for backward-compatible pins), authenticated by its
final activation and re-derived/verified through `GraphOntologyContextProvider`
on the borrowed retrieval reader's same pin/grant. The neutral provider port
does not import native framework types; `CompilationBinding` lives with the pure
ontology values. One complete admitted context is reused by reference retrieval.
See `ONTOLOGY_PERSISTENCE.md` for explicit v1/v2 reconstruction, never silent data
conversion, and `RETRIEVAL.md` for trust/budget/citation boundaries. Tests:
`tests/test_ontology_artifact.py` and `tests/test_ontology_compilation.py`.

## Named Horn implications

Named Horn declarations use `OntologyClass.horn` and `OntologyProperty.horn`.
`equivalent_to` is represented in both Turtle and the manifest. `implied_by`
class groups (intersection or union on the left), `reflexive_on` scopes and
directional restrictions are manifest declarations. In `Restriction`, `only`
classifies existing fillers; `has_value` and `has_self` derive edges; `from_value`
and `from_self` classify subjects. Converse rules require explicit declarations.
Point and range evaluators require each individual introduced by `has_value` to
be an admitted entity at that point or segment. Raw native program evaluation is
for caller-selected facts and does not apply a grant.

**Migration:** publish named declarations in a new release; mapping 5 binds
the named Horn adapter and base mapping. Releases without these declarations
retain their previous binding. `uv run --locked pytest tests/test_named_horn.py`
exercises directional rules, exchange and v3/v4 replay after reopen.

## Validation-only plans

Use `OntologyClass(validation=ClassValidation(...), ...)` and
`OntologyProperty(validation=PropertyValidation(...), ...)`. Both accept
`disjoint_with` referencing active members of the same kind. Object properties
also admit `irreflexive=True` and `functional_conflict=True`. The latter reports
conflicting values; it does not declare an identity signal. Turtle carries
`owl:disjointWith`, `owl:propertyDisjointWith` and `owl:IrreflexiveProperty`.
The verified manifest preserves declaration order, conflict checks and structural
checks. Keep both files together. Review affected constraints before merging classes.

`required`, `cardinalities` (`CountBound`) and `exclusive` (`ExclusiveProperties`)
explicitly close the declaring class for the structural check. Supply only a
finite, authorized set of facts known complete for those classes. A truncated or
partially visible read cannot establish missing values. The native validators
buffer facts; `max_violations` limits the report, not input size. Example:

```python
from gestaltdb.reasoning.validation import validate
from gestaltdb.reasoning.structural import validate_structural

plan = compiled.validation
if plan is not None:
    impossible = plan.unsatisfiable()  # static subclass/disjointness check
    conflicts = validate(facts, plan.consistency, max_violations=100)
    shapes = validate_structural(facts, plan.structural, max_violations=100)
```

`facts` here is a reusable collection of native `TypedFact` values. Reports
are diagnostics, never new facts, automatic review decisions or equality.
Run `uv run --locked pytest tests/test_ontology_validation.py` for the full
offline example, including exact v3/v4 LMDB replay after reopen.

**Migration:** publish a new release for new checks. Mapping version 4 binds
both native suite digests and the base mapping; unchanged releases keep their
old mapping and pins. No migration of stored graph data is required.

## Registry merges

Reviewed registry class merges retain retired source records/aliases but rewrite
active dependent class parents and property domain/range references to the
survivor. Absorbed parent/self references are removed and duplicate alternatives
collapsed; previous immutable releases are unchanged. Slug-ID collisions fail
before merging. New properties cannot refer to inactive classes/parents. Self-
aliases are legal; cross-owner/class-property namespace collisions are not.
