# Drammar + Sherlock Holmes: Narrative KG Design & Native 0.6.1 Architecture

This document explains how **Drammar** (Lombardo, Damiano, & Pizzo) maps onto
**Synirmos 0.6.1** (on GestaltDB 0.18.1 / LMDB) over Arthur Conan Doyle's
*The Hound of the Baskervilles*, and records how the 9 architectural gaps
originally discovered when prototyping this example against Synirmos 0.4.0 were
resolved natively in `0.5.0`–`0.6.1`.

---

## 1. Drammar Narrative Model in Synirmos 0.6.1

Drammar models storytelling as the interplay between **intentional BDI agents**
(`Agent`, `Goal`, `Plan`, `Belief`, `Value`), **chronological story structure**
(`Timeline`, `Unit`, `Action`, `StateOfAffairs`), and **dramatic conflict**
(`inConflictWith`).

### 1.1 Ontology Backbone (`drammar_ontology.py`)

Registered natively in `OntologyRegistry`, exported as `drammar.ttl` +
`drammar.policy.json`, and compiled by `NativeOntologyCompiler` (**83 native
Datalog rules**):

| Layer | Drammar Classes (22) | Object Properties (30) & Native Axioms | Typed Attributes (3) |
| --- | --- | --- | --- |
| **Agents & Roles** | `Agent` → `Investigator`, `Suspect`, `Victim`, `ConflictedAlly` | `opposes_agent`, `deceives` (`SubPropertyOf`), `protects`, `bound_to`, `sibling_of` | — |
| **Mental States & Plans** | `MentalState` → `Goal`, `Belief`, `Value`; `Plan` → `DirectlyExecutablePlan` | `has_goal`, `motivates_plan`, `intends_plan` (`PropertyChain(has_goal, motivates_plan)`), `is_intended_by` (`InverseOf`), `in_conflict_with` (`Symmetric`), `holds_belief`, `contradicts_state`, `engages_value`, `threatens_value` | `onto:is_covert: boolean` |
| **Plot & Causality** | `Timeline`, `Unit`, `Action`, `StateOfAffairs` | `in_timeline`, `precedes` (`Transitive`), `has_plan_step`, `executes_action`, `orchestrates` (`SubPropertyOf`), `occurs_in_unit`, `has_precondition`, `has_effect`, `achieves_goal`, `frustrates_goal` | `onto:chapter_number: integer` |
| **World, Clues & Stakes** | `DramaObject` → `PhysicalClue`, `EstateAsset`; `Location` | `holds_asset`, `next_heir_of`, `targets_asset`, `controls_instrument`, `takes_place_at`, `located_at` | `onto:region: string` |

Multi-class disjunctive domain/range alternatives (`in_conflict_with`,
`occurs_in_unit`, `has_precondition`, `takes_place_at`) stay explicitly in
`extraction_only_constraints` so closed-world validation enforces alternatives
without creating false conjunctive native axioms.

### 1.2 Independent Time Axes

The example relies on Synirmos's separation of **story valid time** from
**discourse/reading information horizon**:

- **Story valid time (`1889`)**: Sir Charles's death occurs on `[1889-05-04,
  1889-05-05)`, Barrymore's Hall presence spans `[1889-10-01, 1889-10-05)`,
  Stapleton's London lodging spans `[1889-10-02, 1889-10-05)`, and the Regent
  Street shadowing occurs on `[1889-10-03, 1889-10-04)`.
- **Information horizon (`2026-10-01 + chapter days`)**: Chapters 1–15 become
  knowable sequentially. Chapter 15's flashback about Stapleton lodging at the
  Mexborough Private Hotel carries `valid_interval = [1889-10-02, 1889-10-05)`
  but `info_horizon = day 15` — invisible to Chapter 5 alibi queries and
  visible to Chapter 15 queries.
- **Review clock (`reviewed_at`)**: The Chapter 13 portrait `ReviewedEqualityMerge`
  (`SameAs(Jack Stapleton, Rodger Baskerville Line)`) is approved at day 13.5,
  making it invisible at Chapter 12 and active at Chapter 15 when opting into
  `EqualityPolicy()`.

---

## 2. Reasoning Demonstrations (Zero Direct `gestaltdb` Imports)

All reasoning executes through `kb.reasoning(session, frozen_reads=...)` over one
single LMDB store:

1. **Point Entailment + Pinned Narrative `RulePack` + Read-Time `SameAs`**:
   - Evaluates all 83 native ontology rules + 7 Drammar narrative rules
     (`drammar-narrative-rules-v1`).
   - Infers transitive timeline precedence (`Unit 1 → Unit 6`), chained plan
     intentions (`intends_plan` / `is_intended_by`), hidden plan antagonism,
     plan frustration, Beryl Stapleton's OCC moral dilemma & distress appraisal,
     and dramatic irony.
   - **Pre-revelation (Ch. 12)** and **unmerged raw view (Ch. 15 without
     `EqualityPolicy`)**: zero inheritance motives for Stapleton.
   - **Post-revelation (Ch. 15 with `EqualityPolicy`)**: infers
     `inferred:has_inheritance_motive` and `inferred:prime_suspect_against` for
     Stapleton against both Sir Charles and Sir Henry, with full `ProofStep` /
     `ProofLeaf` trees and byte-verified `QuoteCitation`s from Chapters 2, 3,
     13, and 15.
2. **Finite-Range Spatio-Temporal Alibi Reasoning (`evaluate_range`)**:
   - Evaluates pinned `drammar-alibi-rules-v1` over `ValidInterval(Oct 1, Oct 6)`
     using typed `onto:region` comparisons (`"Devonshire" != "London"`).
   - At Ch. 5's `info_horizon`: clears Barrymore on `[1889-10-03, 1889-10-04)`
     with verbatim Ch. 4 + Ch. 5 quotes.
   - At Ch. 15's `info_horizon`: clears Barrymore **and** places Stapleton in
     London for the Regent Street shadowing on `[1889-10-03, 1889-10-04)` with
     verbatim Ch. 4 + Ch. 15 quotes.
3. **Native Epistemic Dramatic Irony (`evaluate_epistemic`)**:
   - Chapter 7 records `Beryl --[onto:sibling_of]--> Stapleton` in
     `epistemic_world="belief:watson"` (`holder_agent_id="agent:watson"`) with
     a published `WorldAccessibility(..., kind="belief")` link.
   - Chapter 12 records `Beryl --[onto:sibling_of]--> Stapleton` with
     `ClaimPolarity.NEGATIVE` in `epistemic_world="world"`.
   - `evaluate_epistemic` returns `supported` for Watson's `BELIEVES` query and
     `refuted` for shared world truth, while `session.retrieve(...)` excludes
     both from positive world traversal.
4. **Cross-Chapter Synthesis & Inferred Cited Retrieval**:
   - `kg.record_synthesis()` binds Chapter 2's hound footprints chunk and
     Chapter 13's portrait revelation chunk into one audited `SynthesisClaim`
     with per-span byte verification.
   - `session.retrieve(..., include_inferred=True)` returns byte-verified
     citations with zero uncited records.

---

## 3. Resolution of the Original 0.4.0 Prototype Gaps

The first draft of this example against Synirmos `0.4.0` / GestaltDB `0.17.0`
identified 9 gaps (`G1`–`G9`). Every gap is now closed natively in Synirmos
`0.6.1` + GestaltDB `0.18.1`:

| Gap (0.4.0) | Native Solution Used in `0.6.1` |
| --- | --- |
| **G1** No reasoning port / session API | `kb.reasoning(session)` (`GestaltPointReasoningSession`) with automatic `ProofStep` / `ProofLeaf` / `QuoteCitation` |
| **G2** Only 4 ontology axioms & no versioned rule packs | `PropertyEntailment` (`transitive`, `symmetric`, `inverse_of`), `PropertyChainDeclaration`, and pinned `RulePack` (`kg.publish_rule_pack`) |
| **G3** No typed domain attributes | `DatatypeProperty` (`onto:chapter_number`, `onto:is_covert`, `onto:region`) validated via `ExtractionSchema` and stored in `ResolvedMapper` |
| **G4** Single document-level `ValidInterval` | Per-candidate `valid_interval` on `RelationCandidate` + graph-backed `evaluate_range(window=...)` |
| **G5** No epistemic scope & polarity ignored in retrieval | `epistemic_world` / `holder_agent_id`, `kg.publish_world_accessibility`, `evaluate_epistemic()`, and `is_positive_world_claim()` filtering |
| **G6** Retrieval blind to inferred edges & direction | `retrieve(..., include_inferred=True)` and `KnowledgeQuery.direction` conformance |
| **G7** Single-chunk evidence only | `kg.record_synthesis()` (`SynthesisClaim` / `SynthesisSpan`) with per-revision byte proofs |
| **G8** Two LMDB stores needed for post-merge replay | Single LMDB store with `kg.merge_entities()` (`ReviewedEqualityMerge`) and read-time `EqualityPolicy()` |
| **G9** Whole-store read bottleneck & heavy boilerplate | `GestaltScopedReader._audit_cache`, exact-ID `ontology_policy` reads, and `KnowledgeBase.open()` / `ingest_document()` / `KnowledgeStaging` |
