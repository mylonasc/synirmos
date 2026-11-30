# INV-01 — Responsibility and duplication matrix

**Status:** complete (inventory only). **Task:** S0-02 + INV-01.
**Evidence:** source read at `31941ed`; GestaltDB `0.17.0`.

This inventory traces the ontology and knowledge lifecycle and separates
semantic authority from lifecycle metadata and storage mechanics. It names
what to **retain**, **delegate**, **consolidate**, or **remove**; removal is a
Stage 2/3 action, never part of Stage 0.

## Layer model

```text
authoring                      release                         use
---------                      -------                         ---
OntologyRegistry  --release--> OntologyRelease  --project-->  OntologyMapper
(mutable working set)          (immutable value)                (graph writes)
                                     |                              |
                              compile_schema                  load_active_release
                                     |                              |
                          ExtractionSchema (closed)      GraphOntologyContextProvider
                                     |                              |
                          NativeOntologyCompiler         ApprovedOntologyContext
                                     |                              |
                          GestaltDB CompiledOntology       retrieval/retriever
```

Three representations exist today:

1. `OntologyRegistry` — mutable authoring state (`version`, `updated_at`).
2. `OntologyRelease` — immutable, fingerprinted semantic snapshot.
3. Persisted v3 records — `OntologyArtifact`, `OntologyClass`/`OntologyProperty`
   member nodes, `SUBCLASS_OF`/`SUBPROPERTY_OF` edges, `OntologyRelease`
   activation marker.

`ExtractionSchema` and GestaltDB `CompiledOntology` are **projections** of the
release, not independent authorities.

## Component matrix

| Component | Current responsibility | Authority | Decision | Rationale / next step |
| --- | --- | --- | --- | --- |
| `processing/ontology/models.py` | `OntologyClass`, `OntologyProperty`, `OntologyRelease`, `CompilationBinding`, `onto:*` ID derivation | Semantic + lifecycle value | **Retain (shape may change)** | Canonical projection target. `introduced_in`, `status`, `aliases`, `supersedes` are lifecycle metadata, not OWL semantics. |
| `processing/ontology/registry.py` | Mutable working set; collision rejection, aliases, merge, deprecation, `release()` fingerprinting | Authoring authority | **Retain; separate from publication** | Stage 2 should keep authoring mutable and releases immutable; do not let a mutable RDF `Graph` become a release object. |
| `processing/ontology/artifacts.py` | JSON/TOML release I/O; `validate_release` (uniqueness, references, alias collisions, fingerprint) | Artifact integrity | **Retain; extend for canonical bundles** | Fingerprint covers semantic content only. INV-04 proposes source/bundle hashes. |
| `processing/ontology/compiler.py` | `compile_schema`: active-only closed vocabulary, inherited alternatives, empty-set semantics | Extraction admissibility | **Retain (Synirmos-specific)** | Closed-world policy is not an RDF/OWL entailment and cannot be delegated to GestaltDB. |
| `processing/ontology/native.py` | Maps active hierarchy/singleton domain/range to GestaltDB axioms; records extraction-only alternatives | Logical projection | **Retain; delegate compilation** | GestaltDB owns Datalog compilation. Synirmos must keep the "alternatives are not conjunctions" split. |
| `processing/ontology/seed.py` | Programmatic seed document ontology | Fixture/authoring | **Consolidate** | Stage 2 S2-03 replaces with declarative resource after equivalence proof. |
| `processing/ontology/context.py` | `ApprovedOntologyContext`, `OntologyContextProvider`; exact scope/compilation binding | Trust boundary | **Retain** | Approval, horizon and release binding are Synirmos/application concerns, not storage. |
| `storage/mappings/ontology.py` | `OntologyMapper.project` (artifact → members → activation), `load_active_release`, `GraphOntologyContextProvider` | Persistence mechanics | **Consolidate** | Candidate for "canonical artifact + activation" (INV-05). Member projection only where queries need it. |
| `storage/ontology.py` | `SUBCLASS_OF`/`SUBPROPERTY_OF`, profile labels/indexes, `ontology_profile()` | Storage vocabulary | **Retain for v3; revisit with INV-05** | This is the only place ontology storage identity is declared. |
| `core/graph.py` (`GraphProfile`, `WriteContext`, `WritePolicy` inputs) | Neutral profile/scope/approval values | Shared contract | **Retain** | Not ontology-specific; already used by documents/repository. |
| `storage/write_policy.py` | Runtime-issued destination/source/collection/approval authority | Application authorization | **Retain** | GestaltDB has no application approval model. |
| `storage/readers.py` (`GestaltScopedReader`, `PinnedReadSession`, factory) | Authenticated pinned reads, scope enforcement, evidence reconstruction | Read trust boundary | **Retain; delegate primitives** | Uses GestaltDB snapshots/history; Synirmos owns scope/approval and completeness semantics. |
| `retrieval/retriever.py` | `contextual_predicates`, policy loading, cited traversal | Use site | **Retain; thin against canonical release** | Only consumes `OntologyRelease` + `ApprovedOntologyContext`. |
| GestaltDB `ontology/model.py`, `compiler.py` | `gestalt-core-v1` axioms, positive Datalog, origins, structural revision | Logical engine | **Delegate** | Do not reimplement hierarchy/reasoning in Synirmos. |
| GestaltDB `ontology/adapters/rdf.py` | Strict bounded offline Turtle/N-Triples/RDF-XML import | RDF interop | **Delegate (future)** | Not wired into Synirmos yet; no fetch, no JSON-LD. |
| GestaltDB `history.py`, `readview.py` | Commit/version history, pinned read views, provenance tokens | Temporal substrate | **Delegate** | Synirmos adds source observation time and info horizon, which GestaltDB lacks. |
| GestaltDB `epistemic.py` | `Claim`, polarity, 4-valued `ClaimStatus` | Epistemic substrate | **Delegate selectively** | Does not carry Synirmos evidence spans/approval or separate observed/inferred provenance by itself. |

## Duplication and conversion hotspots

| Duplication | Why it exists | Direction |
| --- | --- | --- |
| `OntologyRelease` vs persisted `OntologyArtifact.release` vs member nodes | Exact historical reconstruction and independent member verification | INV-05: artifact is authoritative; members become an optional projection or a verification cache. |
| `compile_schema` vs GestaltDB `compile_ontology` | Closed-world extraction policy vs open-world entailment | Keep both; document that they are different trust boundaries (INV-03). |
| `OntologyRegistry.subclasses_of` vs GestaltDB `TypeHierarchy` | Registry works without a DB/native dependency | Retain the pure authoring helper; delegate persisted hierarchy expansion. |
| `class_id_for`/`property_id_for` slug IDs vs RDF IRIs | Stable human IDs and backward compatibility | Canonical document must map `onto:*` to IRIs losslessly (INV-02). |
| Release fingerprint vs record fingerprints vs artifact fingerprint | Different integrity scopes | INV-04: define source, semantic and bundle hashes explicitly. |

## Public vs internal

- **Public commitments (keep stable or version explicitly):** `onto:*` IDs,
  `OntologyRelease` equality/serialization, `compile_schema` admissibility,
  `ApprovedOntologyContext`, `load_active_release` semantics, `WritePolicy`
  approval boundaries.
- **Internal implementation details:** v3 record layout, member IDs
  (`ontology-member-v3:*`), `OntologyArtifact` property payload, mapper batching.
  These may change under a versioned migration.
- **Unnecessarily exposed today:** callers must know the mapper, profile,
  writer batching and activation protocol to publish a release. Stage 3 should
  offer a single verified publish/load seam.

## Invariants that rely on apparently redundant structures

- Activation is last, so partial publication is never visible. The artifact +
  member + activation triple is redundant by design; it is the completeness
  protocol.
- `_load_exact` re-projects the release and compares every record fingerprint.
  This looks duplicative but detects member mutation that a lone artifact hash
  would miss.
- `validate_release` checks fingerprint, references and alias collisions before
  any write. A stored artifact is never trusted on read.

## Open questions

1. Do any consumers query `OntologyClass`/`OntologyProperty` graph nodes
   directly, or only through `load_active_release`? (Blocks removing members.)
2. Should the canonical document be the artifact payload itself, or an external
   RDF bundle referenced by the artifact?
3. Which lifecycle metadata (aliases, `introduced_in`, `supersedes`, approval)
   belongs in RDF versus the application policy artifact?
