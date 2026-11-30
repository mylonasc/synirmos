# Stage 2 — Consolidate the Synirmos ontology model

**Parent epic:** [`EPIC_REFACTOR_ONTO.md`](../../../EPIC_REFACTOR_ONTO.md) (#48).
**Stage issue:** **#51**.
**Status:** in progress. Stage 2 makes the document/manifest pair the canonical
representation with the registry as its mutable builder; the v3
release/storage path is unchanged (persistence migration is Stage 3).

## Execution status — update during delivery

Updated 2026-11-30.

**Completed**

- Reconnaissance: `seed_document_ontology` has no `src/` callers (only tests
  and one notebook); the ontology `__init__` re-exports it; uv wheels ship
  package data without config changes.
- `S2-01`/`S2-02` canonical pair type (`processing/ontology/document.py`):
  `OntologyDocument` with pair fingerprint, file IO, `from_registry`,
  `author`, `release`, `compile`.
- `S2-03` declarative seed: resources under
  `processing/ontology/resources/seed_ontology.{ttl,policy.json}`,
  `seed_document_ontology` is now the loader (signature unchanged);
  programmatic builder deleted. Equivalence pinned: release
  `586112d2…`, registry version 15, schema `sha256:a095…`.
- `S2-04` consolidation: registry is the builder, document the canonical
  identity and release source, release the deterministic projection.
- `S2-06`/`S2-07` `compile()` runs both projections from the exact pair.
- Strengthened contract (also noted in STAGE1.md): manifest records member
  authoring order, so own-document round-trips are member-exact.

**In progress**

- Full gates; commit; issue updates.

## Design

```text
OntologyDocument (canonical pair: Turtle + manifest, pair fingerprint)
   |  from_registry / author (mutable OntologyRegistry builder)
   +--> release() --> OntologyRelease (deterministic projection)
   |                     +--> compile_schema --> ExtractionSchema (S2-06)
   |                     +--> NativeOntologyCompiler --> CompiledRelease (S2-07)
   +--> compile() shortcut for the documented target flow
```

- **S2-01.** `OntologyDocument` is the canonical representation: version,
  base IRI, Turtle bytes, manifest dict, pair fingerprint covering both
  (INV-02 compatibility rule), file read/write. Mutable `rdflib.Graph` never
  appears; the document is bytes + verified manifest.
- **S2-02.** `OntologyRegistry` is the mutable authoring builder;
  `OntologyDocument`/`OntologyRelease` are immutable. Conversions are
  explicit (`from_registry`, `author`, `release`); the registry API itself is
  unchanged.
- **S2-03.** Seed resources live at
  `processing/ontology/resources/seed_ontology.{ttl,policy.json}` (copies of
  the Stage 1 fixtures; a test pins them equal). `seed_document_ontology(*, at)`
  keeps its signature and becomes the loader; the programmatic builder is
  deleted. Equivalence anchor (programmatic, 2026-11-30): release fingerprint
  `586112d2ab8310adb094c361834a20177975c5ee8b7eb08e8a405f185e0262e9`,
  registry version 15, schema `sha256:a0954dca3b081c5322724495545cdbf62a4d798be145a699c0006b10406bd498`.
- **S2-04.** Declaration/lookup/aliases/hierarchy stay on the registry as the
  builder API; the document is the interchange/persistence identity and the
  canonical release source. No parallel builder is introduced.
- **S2-05.** Merges, deprecation, identity and lifecycle ops are unchanged on
  the registry; the conformance suite plus round-trip tests prove preservation.
- **S2-06/S2-07.** `OntologyDocument.compile()` runs both projections from
  the exact pair; tests assert equality with the direct registry path.
- **S2-08.** No model change: release fingerprint (content) + manifest
  fingerprint (document binding) + `CompilationBinding` (native linkage) form
  the documented identity chain, pinned by a determinism test. Rebinding the
  release fingerprint to the pair is Stage 3 scope (persistence migration).
- **S2-09.** Obsolete after equivalence: the programmatic seed builder. Nothing
  else qualifies; no speculative deletion.

## Acceptance checklist

- [x] One clearly documented canonical ontology representation.
- [x] Equivalent class/property IDs and extraction decisions.
- [x] No regression in hierarchy, alternatives, lifecycle, alias semantics.
- [x] Deterministic release and compiler identities.
- [x] Existing ontology functionality remains accessible via a documented API.
- [x] No newly introduced general-purpose RDF parser, reasoner, or registry framework.
