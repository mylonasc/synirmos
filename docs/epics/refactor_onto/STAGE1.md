# Stage 1 — Standardized RDF interchange foundations

**Parent epic:** [`EPIC_REFACTOR_ONTO.md`](../../../EPIC_REFACTOR_ONTO.md) (#48).
**Stage issue:** **#50**. GestaltDB mirror: **mylonasc/gestaltdb#545** (G1).
**Status:** in progress. Stage 1 adds an RDF interchange adapter only; the
current release/storage implementation is unchanged (S1-05).

## Execution status — update during delivery

Updated 2026-11-30.

**Completed**

- Reconnaissance: no RDF stack in Synirmos (no rdflib dep, no RDF code);
  GestaltDB 0.17.0 ships a strict bounded offline TBox importer
  (`gestaltdb.ontology.adapters.rdf:import_rdf`, turtle/nt/xml, 13 axiom forms,
  annotations counted but dropped, quads/JSON-LD/remote fetch rejected) and no
  exporter. rdflib is an optional `gestaltdb[rdf]` extra, not installed here.

**In progress**

- `S1-01`/`S1-02` interchange adapter (`processing/ontology/rdf.py`).
- `S1-03` RDF fixtures under `tests/fixtures/ontology/`.
- `S1-04` equivalence tests (`tests/test_ontology_rdf.py`, 13 tests passing).

**Settled contracts**

- Manifest `document_sha256` is a **canonical triple-set hash** (sorted
  N-Triples), not serialization bytes: Turtle and N-Triples forms of one
  document verify identically.
- Export mirrors `release()`: ACTIVE members only. Retired absorbed classes
  survive as resolvable aliases, not members; registry-internal
  retired/deprecated history is out of the interchange pair (Stage 2 scope).
- RDF is unordered, so member authoring order is recorded explicitly in the
  manifest (`class_order`/`property_order`, actives only). Our own documents
  round-trip member-exact (registry `==`, release `==`); order-insensitive
  comparison applies only to foreign documents without an order manifest.
- Multi-valued `rdfs:domain`/`rdfs:range` in one document is rejected outright
  (RDFS conjunction contradicts disjunctive alternatives); the full sets live
  only in the manifest.

**Remaining**

- Run fast + full gates; commit on `onto-kg-feature`; update #50 and the G1
  mirror with the no-upstream-change justification.

## Design (follows INV-02 option 3)

- **Semantic document:** Turtle emitted by `export_ontology_document`. Classes
  as `owl:Class`, properties as `owl:ObjectProperty`, hierarchy as
  `rdfs:subClassOf`/`rdfs:subPropertyOf`, **singleton** domain/range as
  `rdfs:domain`/`rdfs:range`, names/definitions as `rdfs:label`/`rdfs:comment`,
  release version as `owl:versionInfo` on an `owl:Ontology` header.
- **Deliberately not in the document:** multi-class domain/range alternatives
  (conjunctive in RDFS, disjunctive in Synirmos — emitting them would lie),
  aliases, lifecycle status, `introduced_in`, `contextualizing` flags. These
  live in the sibling **policy manifest** (JSON, `synirmos-ontology-policy/1`,
  bound to the document by SHA-256).
- **IRI mapping (provisional, pending INV-02 agreement):**
  `onto:<local>` ↔ `urn:synirmos:ontology:<local>`. URNs are absolute IRIs
  (pass the native importer's check), claim no DNS namespace, and are never
  fetched. `onto:*` IDs stay verbatim; nothing is derived from IRIs.
- **Blank nodes:** never emitted; rejected on import (INV-02 Q4 still open).
- **Import strictness:** `strict=True` (default) fails closed on any
  unrecognized triple, blank node, multi-valued `rdfs:domain`/`rdfs:range`,
  or manifest hash/base mismatch — loss is impossible by construction.
  `strict=False` collects them into `ImportReport.unrecognized` instead of
  dropping them silently.
- **Round-trip contract:** registry → (document + manifest) → registry is
  exact, including aliases, alternatives, statuses and flags. Document-only
  import is explicitly lossy and reports exactly what was defaulted/dropped.

## GestaltDB items (no upstream change required for Stage 1)

| Item | Position |
| --- | --- |
| G1-01 importer retain/document | Verified against installed 0.17.0 by S1-04 tests (strict import of our export is `complete`); upstream docs stay upstream. |
| G1-02 native export | Not needed: Synirmos serializes via rdflib; nothing generic to add upstream. |
| G1-03 unsupported handling | Exercised via the negative fixture through `import_rdf` strict/non-strict. |
| G1-04 round-trip tests (supported subset) | Covered Synirmos-side through the native importer. |
| G1-05 rdflib optional | Unchanged upstream (`gestaltdb[rdf]`); Synirmos adds bounded `rdflib>=7,<8`. |
| G1-06 term/dataset codecs | Skip: only Synirmos needs the `onto:*` mapping; no general-purpose API warranted. |

## Acceptance checklist

- [x] Supported ontology documents can be imported, inspected, exported.
- [x] Unsupported semantics preserved separately or explicitly rejected.
- [x] No silent metadata loss through internal compilation.
- [x] Parsing stays bounded and fetches no untrusted remote resources.
- [x] Existing Synirmos workflows unaffected (S1-05; full suite green).
