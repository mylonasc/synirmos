# EPIC: Simplify Ontology and Knowledge Lifecycle Across Synirmos and GestaltDB

**Repositories:** [Synirmos](https://github.com/mylonasc/synirmos) · [GestaltDB](https://github.com/mylonasc/gestaltdb)

**Status:** Complete — all stages merged to `main` through PR #63 (2026-11-30); Stages 0–6 tracked in #49–#55 (closed), hardening in #61/#64 (closed).

This document preserves the implementation plan and acceptance history. For current
behavior, use [ontology persistence](docs/ONTOLOGY_PERSISTENCE.md),
[compilation](docs/ONTOLOGY_COMPILATION.md), and the
[migration guide](docs/epics/refactor_onto/MIGRATION.md).

**Priority:** High

**Approach:** Incremental, evidence-driven refactoring with explicit compatibility and correctness gates

## 1. Purpose

Simplify the architecture, implementation, and public APIs of Synirmos and GestaltDB by consolidating overlapping functionality, delegating generic RDF and ontology operations to established libraries, and using GestaltDB's existing storage, temporal, epistemic, and reasoning capabilities wherever appropriate.

The primary goal of Synirmos is to extract, preserve, and provide deep, trustworthy context for agentic AI. The underlying infrastructure should support that purpose without becoming unnecessarily difficult to understand, operate, or extend.

The resulting architecture should:

- Make ontology creation, versioning, publication, loading, and use straightforward.
- Support portable, exchangeable representations such as Turtle, RDF, TriG, and N-Quads where applicable.
- Avoid multiple independently authoritative representations of the same ontology or knowledge.
- Reduce custom infrastructure when robust functionality already exists in GestaltDB or established external libraries.
- Preserve correctness, provenance, temporal reproducibility, authorization, review, and evidence verification.
- Provide a simple developer-facing workflow while retaining advanced capabilities for users who need explicit control.
- Reduce maintenance burden and conceptual complexity in **both** projects, not merely move complexity from one repository to another.

**Success means fewer concepts, simpler workflows, and less duplicated code, with equivalent or stronger verified guarantees.**

The objective is not to implement an RDF database, a complete OWL reasoner, or a second knowledge-management system.

---

## 2. Architectural direction

The preferred responsibility boundaries are:

### GestaltDB — general-purpose graph and reasoning infrastructure

Owns:

- Graph persistence and transactions.
- Temporal and historical graph versions.
- Native epistemic claims and corrections.
- Query execution, indexing, and graph traversal.
- Native ontology axioms and logical reasoning.
- Generic RDF interoperability, where reusable beyond Synirmos.
- Database-level consistency, integrity, and performance.

### Synirmos — knowledge and context intelligence

Owns:

- Ontology authoring and application-specific lifecycle operations.
- Ontology release approval and activation policies.
- Source capture, extraction, and evidence verification.
- Extraction admissibility constraints.
- Identity resolution, reviewed merges, and semantic deprecation.
- Provenance and information-availability semantics beyond native database history.
- Context selection and trustworthy agent-facing retrieval.
- User-facing orchestration and simplified developer APIs.

### External libraries

Prefer existing, well-maintained implementations:

| Concern | Preferred library |
|---|---|
| RDF parsing, serialization, datasets, and RDF terms | RDFLib |
| SHACL constraint validation | pySHACL, if semantic fit is established |
| RDF dataset canonicalization | Existing RDFC-1.0 implementation |
| High-volume RDF exchange | PyOxigraph, only if benchmarks justify it |
| Ontology reasoning | GestaltDB's existing supported ontology compiler |
| Version control for editable source files | Git |

Avoid introducing dependencies or abstractions merely because they might be useful later.

**Design principle:** One authoritative representation for each type of information; other representations must be derivable, cacheable, or explicitly documented as independent evidence.

---

## 3. Initial investigations and design decisions

Complete these investigations before committing to a disruptive persistence or data-model migration.

### INV-01 — Inventory current responsibilities and duplication

**Repositories:** Both

Trace the complete ontology and knowledge lifecycle across both repositories.

Investigate:

- Which Synirmos classes represent ontology semantics, versus lifecycle metadata or storage mechanics?
- Which functions duplicate GestaltDB capabilities?
- Which conversions exist solely because of the current persistence representation?
- Which models are independently authoritative, and which are projections?
- Which APIs are public commitments versus internal implementation details?
- Which invariants rely on apparently redundant structures?
- Which operations are currently unnecessarily exposed to application developers?

Pay particular attention to:

- `processing/ontology/{models,registry,compiler,native,artifacts,seed,context}.py`
- `storage/mappings/ontology.py`
- `storage/ontology.py`
- `GraphWriter`, `WritePolicy`, `WriteContext`, `GraphProfile`
- `GestaltScopedReader`, snapshot/session factories and ontology context providers
- GestaltDB ontology adapters, historical read views, and epistemic claim APIs

**Deliverable:** Responsibility and duplication matrix identifying functionality to retain, delegate, consolidate, or remove.

### INV-02 — Determine the canonical ontology representation

**Primary:** Synirmos

Evaluate three options:

1. RDF is the canonical ontology artifact and RDFLib provides the working document model.
2. A small immutable Python domain model remains canonical, with lossless RDF import/export.
3. RDF is canonical for semantic declarations, while a separate versioned application policy artifact contains extraction and lifecycle constraints.

Compare these against:

- Round-trip fidelity and unsupported RDF statements.
- Stable identifiers and backward compatibility with `onto:*` identities.
- Class/property hierarchies, aliases, and annotations.
- Status, introduction version, merges, and deprecation.
- Multiple allowed domain/range alternatives.
- Extraction-only versus logical constraints.
- Simplicity of editing and release creation.
- Performance and determinism.

Do not assume that RDFLib's mutable `Graph` should become an immutable release object.

**Deliverable:** Accepted architecture decision record (ADR) selecting the canonical ontology representation.

### INV-03 — Evaluate RDF, SHACL, and native ontology semantics

**Repositories:** Both

Determine exactly which semantics can be delegated to established standards and libraries.

Specifically investigate:

- GestaltDB's existing bounded RDF importer and supported OWL/RDFS subset.
- Information discarded by native ontology compilation.
- RDFLib round-trip behavior.
- Whether SHACL is appropriate for Synirmos extraction constraints.
- Closed-world validation versus open-world inference.
- Inheritance of domain/range constraints.
- Handling of disjunctive alternatives.
- How contextualizing properties and retrieval policies should be represented.
- Unsupported axioms and explicit failure behavior.

**Critical requirement:** Multiple allowed domain/range classes are alternatives in Synirmos. They must not accidentally become conjunctions of inferred RDF types.

**Deliverable:** Semantic mapping and compatibility specification with executable test fixtures.

### INV-04 — Evaluate RDF versioning and artifact integrity

**Primary:** Synirmos; GestaltDB support if needed

Investigate:

- Canonical RDF hashing using W3C RDFC-1.0.
- Separate hashes for original source bytes, semantic RDF content, and complete release bundles.
- Blank-node identity and canonicalization behavior.
- Ontology version IRIs versus internal release identities.
- Whether RDF itself or a separate manifest should contain lifecycle metadata.
- How to bind compiler versions and extraction policies to exact releases.
- Packaging RDF and accompanying policies without creating a new artifact framework.
- Durable storage of original artifacts versus references to external files.

**Deliverable:** Versioned artifact format specification and content-identity test suite.

### INV-05 — Reassess ontology persistence in GestaltDB

**Primary:** Synirmos; GestaltDB consulted

Evaluate whether the current strategy of storing a complete artifact, all ontology members, hierarchy relationships, and activation records is necessary.

Compare:

- Current immutable member-based publication.
- Canonical artifact plus activation.
- Canonical artifact plus optional derived graph projection.
- Content-addressed artifact chunks for large releases.

Determine:

- Which guarantees are provided by native GestaltDB transactions.
- Whether release activation is still required across multiple transactions.
- What functionality actually requires ontology members to exist as independent graph nodes.
- Whether reconstructed member validation can be replaced with artifact integrity verification.
- How to retain explicit failure on partial or corrupt publication.
- Record-size limits, write amplification, load cost, and historical reconstruction performance.

**Deliverable:** Persistence ADR, benchmark, and compatibility/migration proposal.

### INV-06 — Evaluate native temporal and epistemic delegation

**Repositories:** Both

Determine which Synirmos mechanisms can rely more directly on:

- GestaltDB historical read views and commit pins.
- Native temporal indexing and historical queries.
- Native sourced claims, corrections, and retractions.
- Native ontology hierarchy expansion and inference.
- Existing transactional and batch-writing capabilities.

Pay special attention to guarantees **not** automatically covered by GestaltDB:

- Source observation time and information horizon.
- Evidence availability before a historical query.
- Application authorization and approval.
- Exact source citations and evidence spans.
- Trusted ontology selection.
- Separation between observed and inferred claims.

**Deliverable:** Delegation matrix with equivalence tests and explicitly documented gaps.

### Investigation exit gate

Before implementation proceeds beyond compatible additions, approve:

- The authoritative ontology and knowledge representations.
- The exact ownership of generic RDF interoperability.
- The semantic mapping and unsupported-feature policy.
- The persistence and versioning strategy.
- The migration and compatibility strategy.
- A measurable baseline for code complexity, API setup steps, correctness, and performance.

Unresolved questions should be made explicit rather than answered through speculative infrastructure.

---

## 4. Staged implementation plan

Each stage should produce a usable, independently testable result.

### Stage 0 — Architecture baseline and conformance suite

**Owner:** Both repositories

**Goal:** Establish what must remain correct before simplifying anything.

**Tasks**

Stage 0 is delivered (commit `1c37f9f` on `onto-kg-feature`; docs-only, no
runtime behavior changed). Execution record:
`docs/epics/refactor_onto/STAGE0.md` (issue #49).

- [x] **S0-01 — Synirmos:** Document current public ontology and knowledge lifecycle workflows. → [`docs/epics/refactor_onto/S0-01_LIFECYCLE.md`](docs/epics/refactor_onto/S0-01_LIFECYCLE.md).
- [x] **S0-02 — Synirmos:** Inventory classes, methods, representations, and callers. → folded into [`docs/epics/refactor_onto/INV-01_RESPONSIBILITY_MATRIX.md`](docs/epics/refactor_onto/INV-01_RESPONSIBILITY_MATRIX.md).
- [x] **S0-03 — GestaltDB:** Document existing RDF, ontology, temporal, and epistemic capabilities and limitations relevant to Synirmos. → [`docs/epics/refactor_onto/S0-03_GESTALTDB_CAPABILITIES.md`](docs/epics/refactor_onto/S0-03_GESTALTDB_CAPABILITIES.md) (installed GestaltDB 0.17.0).
- [x] **S0-04 — Both:** Complete INV-01 through INV-06 and record architecture decisions. → `INV-01`…`INV-06` docs under `docs/epics/refactor_onto/`; ADRs are **proposed**, agreement pending (see Definition of Done). *(Agreement recorded by merges through PR #63.)*
- [x] **S0-05 — Synirmos:** Build a baseline conformance suite from existing ontology, persistence, and retrieval tests. → [`tests/test_ontology_conformance.py`](tests/test_ontology_conformance.py), 17 tests.
- [x] **S0-06 — Both:** Establish performance and complexity baselines. → [`docs/epics/refactor_onto/S0-06_BASELINE.md`](docs/epics/refactor_onto/S0-06_BASELINE.md) + [`scripts/ontology_baseline.py`](scripts/ontology_baseline.py).

The conformance suite must cover:

- Exact ontology round-trips.
- Class/property hierarchy and constraint semantics.
- Aliases, merges, deprecation, and version identity.
- Repeated and conflicting publications.
- Interrupted or incomplete publication.
- Missing, mutated, or tampered artifacts.
- Historical ontology selection and knowledge horizons.
- Approval and authorization boundaries.
- Evidence and citation fidelity.
- Inferred versus observed assertions.

All ten areas have explicit coverage: the 17-test suite above reuses the same
fixtures as the feature tests instead of freezing incidental shapes; the
area-by-area map is in `docs/epics/refactor_onto/STAGE0.md`.

**Acceptance criteria**

- All existing relevant tests pass. → met: `pytest tests/ -q` 954 passed
  (2 pre-existing environment-dependent skips); full `scripts/check.py` green
  at 93.56% coverage (floor 90%), plus example regressions, metrics, build and
  installed-wheel smoke test.
- All critical invariants have explicit test coverage. → met by the suite above.
- ADRs specify which capabilities can safely be delegated. → recorded as
  **proposed** in INV-02/INV-05/INV-06; reviewed agreement is still required
  before Stage 2/3 depend on them.
- No behavior-changing refactor is required to complete this stage. → met:
  Stage 0 added documentation and tests only.

**Stage 0 outcomes (proposals with evidence, not agreed decisions)**

- **Canonical representation (INV-02).** Proposed: option 3 — a versioned
  canonical RDF document for semantic declarations plus a separate versioned
  application policy artifact; `OntologyRelease` is a deterministic projection
  of the two. The mutable RDFLib `Graph` must not become the release object.
  Open: exact RDF dialect/profile, sibling-graph versus manifest policy
  packaging, alias/lifecycle-metadata survival through third-party round-trips.
- **Semantic delegation (INV-03/INV-06).** GestaltDB `gestalt-core-v1` owns
  hierarchy, singleton domain/range and positive Datalog entailment. Synirmos
  retains disjunctive alternatives, closed-world extraction admissibility,
  approval and source horizons. Open: whether SHACL is worth a dependency for
  authoring-time checks.
- **Persistence (INV-05).** Proposed: option C — canonical artifact + verified
  activation, with member graph records retained only while a concrete query or
  history requirement proves they are needed. Activation stays because
  publication can span native transactions. Measured: member records are
  ~2.6–3.4× artifact bytes at every fixture scale; the 500/500 artifact's
  encoded record (1,526,354 bytes) exceeds the 1 MiB default
  `WriteLimits.max_payload_bytes`; no in-tree consumer queries member nodes
  directly. Chunking (option D) only on demonstrated need.
- **Versioning (INV-04).** Current v3 fingerprints semantic content, not source
  bytes or a complete bundle. Open: W3C RDFC-1.0 adoption, separate
  source/semantic/bundle hashes, lifecycle-metadata placement.

**Dependency:** None.

---

### Stage 1 — Standardized RDF interchange foundations

**Owner:** GestaltDB where generic functionality is needed; Synirmos for domain integration

**Goal:** Establish standards-based RDF interchange without creating a competing RDF infrastructure.

#### GestaltDB deliverables

- [x] **G1-01:** Retain and document the existing strict RDF ontology importer, its supported axioms, diagnostics, and security boundaries.
- [x] **G1-02:** Add narrowly scoped RDF ontology export capability where current native ontology structures can be mapped faithfully.
- [x] **G1-03:** Define explicit handling of unsupported axioms and non-representable information.
- [x] **G1-04:** Add RDF round-trip tests for the supported ontology subset.
- [x] **G1-05:** Reuse RDFLib; keep RDF support optional.
- [x] **G1-06:** Assess whether reusable RDF term/dataset codecs warrant a GestaltDB-level API. Do not add them if only Synirmos needs domain-specific mappings.

#### Synirmos deliverables

- [x] **S1-01:** Add RDF ontology import/export using the existing RDF stack.
- [x] **S1-02:** Preserve annotations, aliases, application-specific metadata, and unsupported logical statements without silent loss.
- [x] **S1-03:** Create RDF fixtures representing the current document ontology.
- [x] **S1-04:** Verify semantic equivalence with existing registry and extraction behavior.
- [x] **S1-05:** Keep the current release and storage implementation unchanged during this stage.

**Acceptance criteria**

- Supported ontology documents can be imported, inspected, and exported.
- Unsupported semantics are preserved separately or explicitly rejected.
- RDF metadata is not silently discarded by an internal compilation step.
- Parsing remains bounded and does not fetch untrusted remote resources.
- Existing Synirmos workflows are unaffected.

**Dependency:** Stage 0 design decisions.

---

### Stage 2 — Consolidate the Synirmos ontology model

**Owner:** Synirmos

**Goal:** Reduce the number of independently maintained ontology representations.

**Tasks**

- [x] **S2-01:** Introduce the selected canonical ontology document representation.
- [x] **S2-02:** Separate mutable ontology authoring from immutable published releases.
- [x] **S2-03:** Replace the programmatic seed ontology with declarative RDF resources, subject to verified equivalence.
- [x] **S2-04:** Consolidate ontology class/property declaration, lookup, aliases, and hierarchy access around the canonical representation.
- [x] **S2-05:** Preserve reviewed merges, deprecation, identity stability, and release lifecycle operations.
- [x] **S2-06:** Compile the existing `ExtractionSchema` from the canonical representation and its application-specific constraints.
- [x] **S2-07:** Compile supported logical axioms through GestaltDB's existing ontology compiler.
- [x] **S2-08:** Consolidate compilation metadata and deterministic release fingerprinting.
- [x] **S2-09:** Remove obsolete conversion logic and duplicate representations only after equivalence is proven.

**Target internal flow**

```text
Canonical ontology document
       |
       +--> Synirmos extraction schema
       |      (admissibility and validation)
       |
       +--> GestaltDB compiled ontology
              (reasoning and hierarchy)
```

Both projections should be reproducible from the exact release and compilation versions. They need not be separately authoritative.

**Acceptance criteria**

- One clearly documented canonical ontology representation.
- Equivalent class/property IDs and extraction decisions.
- No regression in hierarchy, alternatives, lifecycle, or alias semantics.
- Deterministic release and compiler identities.
- Existing ontology functionality remains accessible through a documented API.
- No newly introduced general-purpose RDF parser, reasoner, or registry framework.

**Dependency:** Stage 1.

---

### Stage 3 — Simplify ontology persistence and publication

**Owner:** Synirmos; GestaltDB changes only for proven substrate gaps

**Goal:** Eliminate avoidable ontology-storage duplication while retaining exact, auditable publication.

**Tasks**

- [x] **S3-01:** Implement immutable persistence for the canonical ontology release bundle.
- [x] **S3-02:** Bind release metadata, extraction policy, compiler identity, and content fingerprints.
- [x] **S3-03:** Evaluate removing mandatory independent class/property/hierarchy graph records.
- [x] **S3-04:** Retain derived graph projections only where query requirements justify them.
- [x] **S3-05:** Preserve an activation/completeness protocol whenever release publication spans multiple transactions.
- [x] **S3-06:** Simplify exact release loading and verification around the canonical artifact.
- [x] **S3-07:** Handle native record-size limits explicitly; introduce chunking only where required.
- [x] **S3-08:** Provide an explicit compatibility reader or migration tool for the existing ontology storage format.
- [x] **G3-01 — GestaltDB, conditional:** Address a demonstrated storage/transaction capability gap using a general-purpose API rather than a Synirmos-specific database feature. *(Condition never triggered: Stages 1–5 completed on released GestaltDB 0.17.0 with no new native APIs; see mylonasc/gestaltdb#546.)*

**Preferred outcome**

```text
Immutable ontology artifact
        |
    Verification
        |
   Approved activation
        |
  Runtime compilation/cache
```

The final representation must follow the accepted persistence ADR; the diagram is a preferred candidate, not a mandatory migration decision.

**Acceptance criteria**

- No partial release can become visible as complete.
- Conflicting reuse of a release identity fails.
- Repeated valid publication remains idempotent.
- Exact historical releases remain reconstructable.
- Missing or modified content fails integrity verification.
- Metadata and logical semantics survive export and reimport.
- Existing stores are not silently reinterpreted.
- Persistence logic is demonstrably simpler than the current implementation.

**Dependency:** Stage 2.

---

### Stage 4 — Simplify graph initialization, history, and scoped access

**Owner:** Synirmos; GestaltDB only for demonstrated missing capabilities

**Goal:** Delegate database mechanics to GestaltDB and reduce the number of low-level objects required by ordinary Synirmos consumers.

**Tasks**

- [x] **S4-01:** Consolidate default graph setup, profile selection, indexing, batching, and writer lifecycle.
- [x] **S4-02:** Hide routine `WriteContext` and mapping mechanics behind trusted runtime composition.
- [x] **S4-03:** Reuse native historical read views for database-level snapshot consistency.
- [x] **S4-04:** Simplify snapshot/session/provider composition without weakening authorization.
- [x] **S4-05:** Preserve explicit application-level information horizons and approval filtering.
- [x] **S4-06:** Evaluate native indexed graph traversal and ontology hierarchy expansion for retrieval.
- [x] **S4-07:** Replace custom read mechanics only where conformance tests and benchmarks demonstrate equivalence.
- [x] **G4-01 — GestaltDB, conditional:** Improve native query/read capabilities only for a reproducible, general-purpose limitation identified in Stage 0 or Stage 4. *(Condition never triggered: no reproducible general-purpose limitation found; see mylonasc/gestaltdb#547.)*

**Important:** Native commit history is not proof of historical source availability. Likewise, a native read view does not independently authorize an agent to see all records within that view.

**Acceptance criteria**

- Historical queries return equivalent authorized information.
- Later evidence cannot leak into earlier knowledge horizons.
- Unapproved or out-of-scope ontology releases remain inaccessible.
- Incomplete selections fail explicitly.
- No silent weakening of read-work, memory, deadline, or completeness guarantees.
- Common application workflows require materially fewer manually constructed objects.

**Dependency:** Stage 3 for complete lifecycle simplification; independent read optimizations may proceed earlier after Stage 0.

---

### Stage 5 — Portable knowledge interchange and provenance alignment

**Owner:** Both repositories, with separate deliverables

**Goal:** Support portable knowledge exchange while avoiding a second parallel claim-history implementation.

#### Investigation gate

Before development, determine whether RDF knowledge interchange is a reusable GestaltDB feature or whether most of the required mapping is Synirmos-specific.

Do not move source-evidence and approval semantics into GestaltDB merely to share code.

#### GestaltDB deliverables, if justified

- [x] **G5-01:** Provide generic RDF triple/quad interchange for supported native graph or claim structures. *(Not triggered as a GestaltDB feature: interchange delivered Synirmos-side in Stage 5; see mylonasc/gestaltdb#548.)*
- [x] **G5-02:** Preserve RDF term identity, datatypes, language tags, and named-graph distinctions where supported. *(Same as G5-01.)*
- [x] **G5-03:** Document information that cannot be round-tripped. *(Same as G5-01: lossy projections are reported explicitly by the Synirmos importer.)*
- [x] **G5-04:** Provide reusable historical export primitives if existing APIs cannot express the required bounded selection. *(Not needed: existing native APIs sufficed.)*

#### Synirmos deliverables

- [x] **S5-01:** Define a versioned RDF knowledge interchange profile.
- [x] **S5-02:** Support portable exports using TriG or N-Quads, with Turtle for individual graphs where appropriate.
- [x] **S5-03:** Encode source evidence references, stable claim identities, ontology bindings, and historical scope metadata.
- [x] **S5-04:** Provide approved historical knowledge snapshot export.
- [x] **S5-05:** Provide import with validation, explicit trust boundaries, and controlled publication.
- [x] **S5-06:** Evaluate reuse of GestaltDB epistemic claims as the canonical representation of extracted propositions. *(Evaluated in Stage 5: snapshot interchange only; native claim-model consolidation explicitly deferred.)*
- [x] **S5-07:** Preserve corrections, disagreements, retractions, and the distinction between direct observations and inferred conclusions.
- [x] **S5-08:** Verify that exported snapshots can be reconstructed in a fresh store without losing critical provenance semantics.

RDF named graphs may organize snapshots and provenance, but must not be treated as a complete provenance model by themselves.

**Acceptance criteria**

- Equivalent supported RDF facts survive export and import.
- Claim identity, relevant timestamps, and evidence references survive the round-trip.
- Unapproved knowledge is not silently promoted during import.
- Historical snapshots bind to their exact ontology and information horizon.
- Unsupported values produce explicit diagnostics.
- No duplicate authoritative claim store is introduced.
- Native GestaltDB claim semantics remain distinct from Synirmos-specific source verification.

**Dependency:** Stages 2–4 and a successful claim-model design investigation.

This stage may be split into two independent deliverables: RDF snapshot export first, optional native claim-model consolidation later.

---

### Stage 6 — Simplified public API, migration, and cleanup

**Owner:** Primarily Synirmos

**Goal:** Deliver a developer experience that reflects the simpler internal architecture.

**Tasks**

- [x] **S6-01:** Provide one obvious entry point for opening a Synirmos knowledge store.
- [x] **S6-02:** Provide straightforward ontology import, authoring, publication, selection, and export.
- [x] **S6-03:** Encapsulate routine graph setup and resource management.
- [x] **S6-04:** Provide an ontology-aware session abstraction for trusted extraction and retrieval.
- [x] **S6-05:** Preserve advanced APIs for explicit authorization, history pins, policies, and backend controls.
- [x] **S6-06:** Document old-to-new API and data migration paths.
- [x] **S6-07:** Deprecate and remove superseded abstractions through an intentional compatibility policy. *(Per `docs/epics/refactor_onto/MIGRATION.md`: v3 publication superseded, v3 reads frozen; nothing else qualified for removal.)*
- [x] **S6-08:** Update notebooks, examples, integration tests, and architecture documentation.
- [x] **G6-01 — GestaltDB:** Finalize documentation for any new RDF or graph APIs and remove experimental integration code superseded by the selected approach. *(Docs-only no-op: Stages 1–5 adopted no new native APIs and no experimental GestaltDB integration code exists Synirmos-side; see mylonasc/gestaltdb#549.)*

**Illustrative target API — not a committed interface**

```python
with Synirmos.open("./knowledge") as kg:
    ontology = kg.ontologies.load("ontology.ttl")
    release = kg.ontologies.publish(ontology)

    kg.ingest_repository("./project")

    with kg.session(
        ontology=release,
        access=trusted_access,
        known_at=knowledge_time,
    ) as session:
        result = session.retrieve(
            "Why was this architecture chosen?"
        )
```

The host must supply trusted publication and access authority; the simplified runtime must not invent unrestricted permissions or autoapprove unreviewed claims.

**Acceptance criteria**

- A canonical end-to-end example demonstrates ontology import, publication, source ingestion, extraction, and cited retrieval.
- Routine database mechanics are not exposed to ordinary consumers.
- Public APIs are documented with clear ownership and lifetime rules.
- Advanced guarantees remain available without forcing every user to configure them.
- Old APIs and formats have explicit migration instructions.
- Redundant modules and methods are removed after consumers are migrated.

**Dependency:** Stages 2–5 as applicable. The facade may be developed incrementally rather than held until the end.

---

## 5. Cross-repository dependency plan

| Stage | GestaltDB | Synirmos | Dependency |
|---|---|---|---|
| 0 — Investigate | Capability audit and conformance tests | Lifecycle inventory, ADRs and baselines | Starting point |
| 1 — RDF foundations | Existing importer improvements; export if needed | RDF interchange adapter | Stage 0 |
| 2 — Ontology model | Existing native compiler | Canonical ontology and constraint compilation | Stage 1 |
| 3 — Persistence | Conditional general-purpose improvements | Simplified artifact and activation | Stage 2 |
| 4 — History and queries | Conditional native query/read improvements | Simplified trusted sessions | Stages 0–3 |
| 5 — Knowledge interchange | Generic RDF/claim support if justified | RDF knowledge profiles and verified exports | Stages 2–4 |
| 6 — Developer API | Integration documentation | Facade, migration, cleanup | Incremental |

GestaltDB changes should be independently valuable to its consumers. Synirmos-specific behavior should not be added to GestaltDB merely to reduce code in Synirmos.

---

## 6. Non-negotiable guarantees

Every implementation stage must preserve the following:

1. **Ontology integrity:** A release refers to exact immutable content and an identifiable compilation policy.
2. **Historical reproducibility:** Queries can reconstruct the appropriate ontology and knowledge as of their authorized historical view.
3. **Information-horizon correctness:** Information observed later must not leak into earlier queries merely because it was valid earlier.
4. **Provenance:** Facts retain sufficient source identity and evidence to support verification.
5. **Authorization:** Model-supplied values do not become trusted scope, approval, or release-selection authority.
6. **Review:** Unreviewed extracted propositions do not silently become approved facts.
7. **Semantic correctness:** Extraction constraints do not silently change into stronger or weaker reasoning axioms.
8. **Identity stability:** Refactoring does not accidentally merge, reinterpret, or recycle existing identifiers.
9. **Publication safety:** Interrupted, conflicting, or tampered publication fails safely.
10. **Explicit incompleteness:** Partial results, unsupported RDF constructs, or incomplete exports are not presented as complete.

Simplification is not acceptable if any of these guarantees can only be maintained through undocumented assumptions.

---

## 7. Scope boundaries and non-goals

This epic explicitly does **not** aim to:

- Build an RDF parser, serializer, or canonicalization algorithm from scratch.
- Convert GestaltDB into a full RDF triple store.
- Implement complete OWL reasoning or a new SPARQL engine.
- Replace GestaltDB's native graph representation with RDF.
- Introduce another independent version-control system.
- Rewrite the entire Synirmos extraction and retrieval stack.
- Replace evidence verification with SHACL validation.
- Treat native database commit time as equivalent to source-information availability.
- Remove useful low-level APIs solely to reduce the number of classes.
- Add multiple storage backends before the required contracts and capabilities are established.

Every proposed abstraction should answer: **Which requirement cannot be satisfied adequately by an existing component or established library?**

If there is no convincing answer, prefer consolidation or removal.

---

## 8. Migration and release strategy

Migration must be explicit and testable.

- Preserve the existing ontology storage format as a documented legacy representation during transition.
- Introduce distinct new-format identities and fingerprints where semantics or storage structure change.
- Support old-format reading or a one-time migration/reprojection process, according to the accepted ADR.
- Never silently rewrite or reinterpret existing history.
- Verify source and destination against exact ontology, policy, and evidence fixtures.
- Require successful historical-selection and integrity tests before cutover.
- Use deprecation warnings and migration documentation for changed public APIs.
- Roll out the simplified public API independently of irreversible storage changes wherever possible.
- Pin and test compatible GestaltDB versions before broadening Synirmos's dependency range.

Migration should be treated as a first-class feature, not cleanup left until after the refactor.

---

## 9. Success metrics

Exact baselines were established in Stage 0
(`docs/epics/refactor_onto/S0-06_BASELINE.md`); measure the final
implementation against them.

| Dimension | Success criterion |
|---|---|
| Developer usability | Common ontology and graph workflows need substantially fewer explicit setup steps |
| Architecture | Each semantic or lifecycle concept has one clear authoritative home |
| Implementation complexity | Reduced duplicated conversion, validation, and persistence code |
| API surface | Fewer required low-level objects for standard workflows |
| Semantic fidelity | Full equivalence for supported existing ontology and extraction behavior |
| Correctness | All critical existing and new conformance tests pass |
| RDF portability | Supported ontology and knowledge exports pass round-trip tests |
| Performance | No material unapproved regression in publication, loading, or retrieval |
| Maintenance | Fewer parallel representations, fingerprints, and synchronization paths |
| Documentation | One complete workflow explains the lifecycle without requiring internal source-code exploration |

Evaluate meaningful reductions in code and abstraction count, but do not set arbitrary lines-of-code targets that encourage removing valuable validation.

---

## 10. Definition of Done

This epic is complete when:

- [x] The architecture and canonical ontology format are documented and agreed.
- [x] Ontology interchange uses established RDF libraries rather than custom parsers.
- [x] Synirmos has one clearly authoritative ontology release representation.
- [x] Extraction and native reasoning semantics remain correctly separated.
- [x] Ontology persistence and loading no longer contain unjustified duplicate representations or synchronization machinery.
- [x] GestaltDB's native capabilities are reused wherever their semantics match the requirements.
- [x] Portable ontology artifacts can be imported, exported, versioned, and verified.
- [x] Supported historical knowledge snapshots can be exchanged without silently losing critical provenance.
- [x] Historical correctness, authorization, approval, and evidence guarantees are covered by executable tests.
- [x] Existing data has a defined, tested compatibility or migration path.
- [x] The standard Synirmos developer workflow is straightforward and documented.
- [x] Superseded implementations are removed or explicitly deprecated.
- [x] Both repositories have less unnecessary complexity than before, with no loss of important functionality. *(Synirmos consolidated around the v4 bundle, facade, and snapshot interchange; GestaltDB required no changes — conditional items never triggered.)*

## 11. Reference implementation areas

**Synirmos**

- [Ontology processing](https://github.com/mylonasc/synirmos/tree/main/src/synirmos/processing/ontology)
- [Ontology graph mapping](https://github.com/mylonasc/synirmos/blob/main/src/synirmos/storage/mappings/ontology.py)
- [Ontology persistence contract](https://github.com/mylonasc/synirmos/blob/main/docs/ONTOLOGY_PERSISTENCE.md)
- [Storage profiles](https://github.com/mylonasc/synirmos/blob/main/docs/STORAGE_PROFILES.md)
- [Retrieval](https://github.com/mylonasc/synirmos/blob/main/docs/RETRIEVAL.md)

**GestaltDB**

- [Repository](https://github.com/mylonasc/gestaltdb)
- [Existing RDF ontology adapter](https://github.com/mylonasc/gestaltdb/blob/main/src/gestaltdb/ontology/adapters/rdf.py)

**External standards and libraries**

- [RDFLib](https://github.com/RDFLib/rdflib)
- [pySHACL](https://github.com/RDFLib/pySHACL)
- [PyOxigraph](https://github.com/oxigraph/oxigraph)
- [W3C RDF Dataset Canonicalization](https://www.w3.org/TR/rdf-canon/)

---

## Final guiding principle

**Make the simplest architecture that preserves the necessary guarantees—not the architecture that exposes the most guarantees as separate objects.**

GestaltDB should provide reusable graph and reasoning infrastructure. Synirmos should provide trustworthy knowledge extraction and agent-facing context. Established RDF libraries should provide standards-based interchange.

Every stage should make the overall system easier to understand and maintain, without weakening its ability to explain what is known, why it is believed, where it came from, and when it was available.
