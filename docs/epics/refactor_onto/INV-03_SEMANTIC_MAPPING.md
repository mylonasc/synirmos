# INV-03 — Semantic mapping and unsupported-feature policy

**Status:** complete. **Task:** S0-04 / INV-03. **Related:** INV-02, INV-06,
`docs/ONTOLOGY_COMPILATION.md`.

This specification fixes the boundary between **RDF/OWL semantics** (delegated
to GestaltDB's `gestalt-core-v1` fragment) and **Synirmos application policy**
(retained, closed-world). It exists so Stage 2 cannot accidentally turn
alternatives into conjunctions or closed-world admissibility into entailment.

## Two trust boundaries

| Boundary | Question answered | World | Owner |
| --- | --- | --- | --- |
| Extraction admissibility | May this `(subject, predicate, object)` class triple be proposed? | Closed | Synirmos `compile_schema` |
| Native entailment | What follows logically from asserted facts + axioms? | Open | GestaltDB Datalog |

Entailment is **not** extraction approval. A native inference may be true under
the ontology while the extractor is still not allowed to propose it, and vice
versa.

## GestaltDB `gestalt-core-v1` import subset (0.17.0)

Source: `gestaltdb/ontology/adapters/rdf.py`, `gestaltdb/ontology/model.py`.

**Accepted axioms**

- `rdfs:subClassOf`, `rdfs:subPropertyOf`
- `rdfs:domain`, `rdfs:range` (singleton)
- `owl:equivalentClass`, `owl:equivalentProperty`
- `owl:inverseOf`, `owl:SymmetricProperty`, `owl:TransitiveProperty`
- `owl:propertyChainAxiom` (exactly two properties)
- `owl:intersectionOf` on the subclass side
- `owl:unionOf` on the superclass side only
- scoped `owl:ReflexiveProperty` form

**Rejected / unsupported (explicit failure)**

- Quad/named-graph input (`TriG`/`N-Quads`) — "RDF quad ingestion is not
  supported".
- Unscoped `owl:ReflexiveProperty` — requires an explicit scoped form.
- Disjunctive superclass (`unionOf` on the right) — "not Horn".
- Builtin vocabulary terms with semantics outside the profile.
- Relative/non-absolute logical axiom terms.
- Blank subjects outside the recognised collection constructs.
- RDF/XML DTD/entity declarations and non-UTF-8 XML.
- Remote imports; JSON-LD and parser plugins that may fetch contexts.

**Import guarantees:** offline, bounded (`max_triples`, `max_bytes`,
`max_documents`, `max_diagnostics`), `strict=True` by default, incomplete import
requires `allow_incomplete=True`. RDFLib is optional (`gestaltdb[rdf]`).

## Synirmos semantic mapping

| Synirmos concept | Canonical RDF (proposed) | Native `gestalt-core-v1` | Extraction policy |
| --- | --- | --- | --- |
| Class `onto:x` | `owl:Class` IRI (stable mapping) | node/class name | closed vocabulary entry |
| `parent_ids` | `rdfs:subClassOf` | `SubClassOf` | subclass expansion for constraints |
| Property `onto:p` | `owl:ObjectProperty` | property name | closed predicate entry |
| `parent_ids` | `rdfs:subPropertyOf` | `SubPropertyOf` | inherited constraints intersect |
| `domains` (1 value) | `rdfs:domain` | `Domain` | allowed subject alternatives |
| `domains` (>1) | **not** multiple `rdfs:domain` | **none**; `extraction_only_constraints` | disjunctive alternatives |
| `ranges` (1 value) | `rdfs:range` | `Range` | allowed object alternatives |
| `ranges` (>1) | **not** multiple `rdfs:range` | **none**; `extraction_only_constraints` | disjunctive alternatives |
| `aliases` | annotation / manifest | none | lookup only |
| `status` | manifest | active-only projection | active-only admissibility |
| `introduced_in` | manifest | none | lifecycle metadata |
| `contextualizing` | manifest annotation | none | retrieval traversal |
| `supersedes` | manifest | none | release lifecycle |
| Approval | manifest/`Visibility` | none | `WritePolicy` + scope |

### The critical rule: alternatives are not conjunctions

Multiple allowed domain/range classes mean "subject may be any of these".
Emitting one `rdfs:domain` axiom per alternative would entail **every** class
for a subject, which is wrong. Current behavior:

- `NativeOntologyCompiler` emits a native `Domain`/`Range` only when exactly
  one alternative exists.
- Otherwise it records `domains:<property>` / `ranges:<property>` in
  `CompilationBinding.extraction_only_constraints`.
- `compile_schema` keeps the alternatives disjunctive and closed.

Evidence: `tests/test_ontology_compilation.py::test_native_domain_range_alternatives_are_explicitly_extraction_only`
and the Stage 0 conformance suite.

### Inheritance semantics

- Class constraints expand through **active** subclasses.
- Property constraints intersect across the property's active ancestry.
- Within one property's domain/range list, alternatives are **disjunctive**.
- Independent inherited constraints are **conjunctive**.
- An explicit empty set permits **no** class; a missing entry is unconstrained.
- An active element referencing an inactive parent/domain/range is a release
  error, not a silent drop.

## RDFLib round-trip behavior (evaluated, not adopted)

RDFLib can parse/serialize Turtle, N-Triples and RDF/XML and preserves triples,
but:

- Blank-node labels are not stable across parse/serialize; canonicalization
  needs RDFC-1.0.
- It is a mutable `Graph`, not an immutable release value.
- It will happily accept axioms outside `gestalt-core-v1`; strict rejection is
  GestaltDB's importer, not RDFLib's.
- It does not express Synirmos closed-world policy or approval.

**Decision:** use RDFLib (or the GestaltDB adapter) only behind a bounded
importer/exporter; never as the release object.

## SHACL assessment

SHACL is a good fit for **authoring-time shape checks** (e.g. "a property has at
least one domain", "an alias is a string"). It is a poor fit for runtime
extraction admissibility because:

- It validates a data graph against shapes; it is not the closed predicate
  vocabulary the extractor needs.
- It adds a dependency and a second constraint language.
- It does not express approval, source horizons or release identity.

**Recommendation:** do not adopt SHACL in Stage 0/2. Revisit only if authoring
errors become a demonstrated problem; keep `validate_release` as the executable
contract.

## Unsupported-feature policy

1. Reject unknown/unsupported axioms at import; never ignore silently.
2. Keep unsupported-but-valid Synirmos constraints in the application policy
   with an explicit `extraction_only_constraints` record.
3. Never infer a conjunction from disjunctive alternatives.
4. Record the exact native profile and revision in `CompilationBinding`.
5. A compiler/profile change is a versioned breaking change, not a silent
   reinterpretation.

## Executable fixtures

| Fixture / test | Proves |
| --- | --- |
| `test_native_compiler_executes_hierarchy_and_singleton_axioms_with_origins` | hierarchy + singleton domain/range entailment and origins |
| `test_native_domain_range_alternatives_are_explicitly_extraction_only` | alternatives stay extraction-only |
| `test_compiled_extraction_and_registry_agree_for_every_fixture_triple` | registry and compiled schema agree |
| `test_disjoint_inherited_constraints_forbid_all_classes_not_unconstrained` | intersection vs empty-set semantics |
| `test_unconstrained_predicates_still_reject_unknown_classes` | closed vocabulary even without restrictions |
| `test_ontology_conformance.py::test_native_entailment_is_not_extraction_approval` | inferred ≠ observed/approved |

## Open questions

1. Do we need `owl:inverseOf`/`TransitiveProperty`/`PropertyChain` in the
   Synirmos authoring surface, or only in imported third-party ontologies?
2. Should unsupported axioms be a hard import error in every case, or is a
   reviewed allow-list needed for exchange with external ontologies?
3. Where is the `onto:*` ↔ IRI mapping declared and versioned?
