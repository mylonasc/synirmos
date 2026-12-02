# INV-02 — Canonical ontology representation (ADR)

**Status:** Accepted; see [STAGE2 delivery](STAGE2.md). The discussion below records the original design alternatives.
**Date:** 2026-11-30. **Deciders:** Synirmos maintainers.
**Task:** S0-04 / INV-02. **Related:** INV-03, INV-04, Stage 2 (#51).

## Context

Synirmos today has an immutable Python release model
(`OntologyRelease` + `OntologyClass`/`OntologyProperty`) with `onto:*` IDs,
aliases, lifecycle status, `introduced_in`, subclass/subproperty hierarchy,
multiple allowed domain/range classes, and a `contextualizing` retrieval tag.
`compile_schema` turns it into a closed-world `ExtractionSchema`;
`NativeOntologyCompiler` projects a subset into GestaltDB `gestalt-core-v1`.

The epic asks for portable RDF interchange and one clearly documented canonical
representation, without introducing a new general-purpose RDF framework.
Three options were evaluated:

1. RDF is canonical; RDFLib is the working model.
2. The small immutable Python model stays canonical with lossless RDF I/O.
3. RDF is canonical for semantic declarations; a separate versioned application
   policy artifact holds extraction/lifecycle constraints.

## Decision

**Adopt option 3**, with a precise boundary:

- **Canonical semantic document:** a versioned RDF release (Turtle/N-Triples
  authoring, TriG/N-Quads only if named graphs are justified) that expresses
  classes, properties, hierarchy, domain/range, equivalences and annotations.
- **Application policy artifact:** a sibling, versioned manifest that binds
  `onto:*` identity, lifecycle metadata (status, `introduced_in`, aliases,
  `supersedes`), extraction-only alternatives, `contextualizing` flags,
  approval state, compiler/mapping identities and integrity hashes.
- **`OntologyRelease`:** a deterministic in-memory projection of the exact
  document + manifest pair. It is what `compile_schema` and retrieval consume;
  it is not a third independently editable authority.
- **GestaltDB `CompiledOntology`:** a derived logical projection, never edited
  or treated as the release of record.

RDFLib (or a strict GestaltDB importer) may parse/produce the document. A
mutable `rdflib.Graph` must **not** become the immutable release object; it is
a builder input, and the release is a frozen canonical projection.

## Why not option 1

- RDFLib `Graph` is mutable, set-like and blank-node-sensitive; making it the
  release object conflicts with deterministic fingerprints and immutability.
- Closed-world extraction admissibility and approval/lifecycle metadata do not
  map cleanly onto open-world RDF; forcing them into OWL would create false
  entailments.
- A full RDF stack would become a new authoritative framework, contrary to the
  epic's non-goals.

## Why not option 2 alone

- It keeps RDF as a second-class export and does not deliver the portable,
  inspectable interchange the epic asks for.
- It leaves `onto:*` identity and lifecycle metadata trapped in Python, making
  external review and tooling harder.

## Consequences

**Positive**

- One documented semantic source, with a deterministic `OntologyRelease`
  projection and two derived projections (extraction schema, native logic).
- Lifecycle and extraction policy stay explicit instead of being smuggled into
  OWL axioms.
- RDF interchange can be delegated to a strict bounded importer/exporter.

**Negative / costs**

- Two artifacts (document + policy) must be versioned and integrity-bound
  together (INV-04).
- `onto:*` ↔ IRI mapping, alias handling and blank-node policy must be specified
  and tested before migration.
- Stage 2 must prove equivalence against the current seed and registry behavior.

## Compatibility rules

- Preserve existing `onto:*` IDs verbatim; do not derive new IDs from RDF IRIs
  unless an explicit alias/migration says so.
- Keep multiple domain/range entries **disjunctive** in extraction policy; never
  emit them as conjunctive native axioms (see INV-03).
- Preserve deprecation/merge history: absorbed IDs remain resolvable aliases.
- Version the document/manifest pair; a release fingerprint must cover both.

## Delegation boundary

| Capability | Owner after decision |
| --- | --- |
| RDF parsing/serialization, strict offline import | GestaltDB adapter / RDFLib |
| Semantic declarations (classes, hierarchy, domain/range) | Canonical RDF document |
| Lifecycle, aliases, approval, extraction-only policy | Application policy manifest |
| Closed-world admissibility | Synirmos `compile_schema` |
| Open-world entailment | GestaltDB `gestalt-core-v1` |
| Immutable release identity and fingerprint | Synirmos release builder |

## Open questions

1. Which RDF profile/dialect is the authoring contract, and is RDF/XML input
   required or only Turtle/N-Triples?
2. Is the application policy a named graph in the same TriG bundle, or a
   separate JSON/TOML manifest referenced by hash? (Recommendation: separate
   manifest, because it is not RDF semantics.)
3. How do aliases and `introduced_in` survive a third-party RDF round-trip —
   custom annotations, SKOS, or manifest-only?
4. Are blank nodes permitted in releases? If so, canonicalization must follow
   RDFC-1.0 and be tested.
5. What is the migration/versioning story for existing v3 artifacts and the
   programmatic seed?
