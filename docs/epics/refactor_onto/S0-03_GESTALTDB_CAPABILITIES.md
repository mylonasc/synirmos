# S0-03 — GestaltDB capability baseline

**Status:** complete. **Task:** S0-03. **Backend:** GestaltDB **0.17.0**
(installed; `gestaltdb` package metadata). **Related:** INV-03 (semantic
mapping), INV-05 (persistence), INV-06 (delegation matrix).

This is a capability inventory, not a design. It records what the installed
substrate already provides to Synirmos, what it explicitly rejects, and which
limits matter for the refactor. Where a guarantee lives in Synirmos, that is
noted so it is not accidentally delegated away.

## Version and optional extras

| Item | Value |
| --- | --- |
| Installed version | `0.17.0` |
| Native profile | `gestalt-core-v1` (`gestaltdb.ontology.PROFILE`) |
| RDF support | Optional (`gestaltdb[rdf]`, RDFLib-backed); not required for core storage |
| Default backend | LMDB (`backend="lmdb"`, `map_size` configurable) |
| Local checkout caveat | `/home/charilaos/Workspace/gource-gestalt/gestaltdb` is a different revision (0.13.0rc1) — never treat it as pinned source |

The version above is the one the baseline harness and tests run against. A
version change is a compatibility event; re-run the conformance suite and
record the new version in this file before relying on a capability.

## Graph storage and transactions

- `GraphDB` supports create/open with explicit backend options and a database
  identity; current and temporal writes are separate paths.
- `commit_versions` writes node/edge versions as one native transaction; a
  batch either lands whole or not at all. Synirmos wraps this with bounded
  batching (`iter_write_batches`) and its own completeness checks; the native
  transaction is delegated, publication ordering is not.
- Native MVCC snapshots and read-provenance tokens underpin `SnapshotPin`
  replay and tamper detection. Provenance parsing/validation is native; the
  application pin/grant is Synirmos.
- Current mutable views and historical/temporal views are distinct. Synirmos
  never repairs an index or falls back to current data inside a scoped reader.

## Temporal history

`TemporalHistory` (0.17.0) exposes:

- `iter_temporal_commits`, `get_temporal_commit`
- `get_node_as_of`, `get_edge_as_of`, `get_claim_as_of`
- `iter_nodes_as_of`, `iter_edges_as_of`, `iter_claims_as_of`
- `entity_as_of`, `get_*_version`, `iter_*_versions`
- `claim_status`

Semantics relevant to Synirmos:

- **Valid time** is stored per node/edge/claim version and queried with an
  explicit valid instant. Synirmos maps source validity into this timing.
- **Commit/system time** is the durability clock. It answers "when was this
  written", not "when was the source observed" (INV-06 gap G1).
- A pinned view exposes a commit horizon; reads through it are replayable after
  reopen. This is what the `through_commit` / snapshot-pin tests rely on.
- `entity_as_of(valid_time, system_time, through_commit)` lets a caller combine
  all three axes. Synirmos still owns which of these a scoped read is allowed
  to expose.

## Epistemic claims

`gestaltdb.epistemic` provides `Claim`, `ClaimPolarity`
(`positive`/`negative`) and `ClaimStatus` (`supported`/`refuted`/`both`/
`unknown`).

- Claims carry `subject`, `predicate`, `object`, `polarity`, `agent`, `source`,
  `confidence`, `world`, `provenance`, `object_kind`, `statement_id`,
  `claim_id`.
- The four-valued status is useful for contradictory-source bookkeeping.
- It does **not** encode Synirmos approval, review, authorization or document
  evidence spans. `ClaimStatus` must not be treated as a publication decision
  (INV-06 gaps G3/G4/G6).

## RDF / ontology import

The strict importer accepts Turtle, N-Triples and RDF/XML, offline and bounded.
It rejects quad formats (TriG/N-Quads), remote imports and parser plugins that
could fetch contexts. `strict=True` is the default; incomplete import requires
`allow_incomplete=True`. Limits include `max_triples`, `max_bytes`,
`max_documents`, `max_diagnostics`.

**Accepted `gestalt-core-v1` axioms** (see INV-03 for the mapping table):

- `rdfs:subClassOf`, `rdfs:subPropertyOf`
- `rdfs:domain`, `rdfs:range` (singleton)
- `owl:equivalentClass`, `owl:equivalentProperty`
- `owl:inverseOf`, `owl:SymmetricProperty`, `owl:TransitiveProperty`
- `owl:propertyChainAxiom` (exactly two properties)
- `owl:intersectionOf` (subclass side), `owl:unionOf` (superclass side only)
- scoped `owl:ReflexiveProperty`

**Explicitly rejected / unsupported:** unscoped `owl:ReflexiveProperty`,
disjunctive superclass (`unionOf` on the right), builtin vocabulary terms with
semantics outside the profile, relative/non-absolute axiom terms, unrecognised
blank subjects, RDF/XML DTD/entity declarations, non-UTF-8 XML, remote imports,
JSON-LD and fetch-capable parsers.

RDFLib is a parser/serializer, not a semantic authority. It preserves triples
but not blank-node labels across round-trips, and it will accept axioms outside
the profile. Canonicalisation needs RDFC-1.0 (INV-04), and strict rejection must
come from the GestaltDB importer, not from RDFLib.

## Ontology compilation and reasoning

- `Ontology(name, axioms)` is a plain semantic value; `compile_ontology`
  produces a `CompiledOntology` without a database, fact evaluation, model calls
  or global activation.
- `CompiledOntology.origins` maps compiled rules back to source axioms.
- `CompiledSchemaCache` (bounded, `maxsize`) reuses immutable logical plans;
  a metadata-only application change can reuse the same logical revision while
  the application binding still differs.
- Positive Datalog evaluation runs in `gestaltdb.reasoning`; entailments are
  conclusions with proofs/origins, not approved observations.
- Native `Domain`/`Range` are singleton axioms. Synirmos keeps multiple
  domain/range alternatives extraction-only; emitting several native axioms
  would wrongly infer every alternative (INV-03).

Synirmos therefore delegates the *logical* subset only. Closed-world extraction
admissibility, aliases, lifecycle status, release approval and horizons remain
application policy.

## Security and bounds

- Offline import with explicit byte/triple/document/diagnostic caps.
- No hidden network fetch from the RDF path.
- Native transactions bound by the caller's batch; Synirmos additionally bounds
  records (`max_records=256`) and payload bytes (`1 MiB` per record) and rejects
  an oversized single record rather than splitting it silently.
- Output caps are not physical-work/RSS/time guarantees; `ReadLimits` and
  `ReadPoint` remain the application's contract.

## Capability gaps (must stay in Synirmos)

| Gap | Why it is not native | Where Synirmos handles it |
| --- | --- | --- |
| Source observation time / info horizon | Commit clock ≠ source horizon | `RevisionTiming`, `ReadPoint.info_horizon`, scope filtering |
| Evidence availability as of a horizon | No native "evidence as-of" index | `EvidenceRecord`, scoped evidence reads, incomplete-result reporting |
| Application authorization / approval | No principal/collection/approval model | `WritePolicy`, `ScopeGrant`, `Visibility.approval` |
| Exact citations / byte spans | Claims carry values, not document spans | `SourceSpan`, retrieval citations |
| Trusted ontology release selection | No scoped approved-release chooser | `ApprovedOntologyContext`, `load_active_release`, explicit pins |
| Observed vs inferred vs approved | No single native flag | Compiler `extraction_only_constraints`, publication path |

See INV-06 for the full delegation matrix and equivalence tests.

## Baseline evidence

`scripts/ontology_baseline.py` exercises the installed version through the
Synirmos mapping (publish/load/reconstruct and artifact size) on a disposable
store. Measured numbers and the exact environment are recorded in
[`S0-06_BASELINE.md`](S0-06_BASELINE.md). The lower-level LMDB/history probes
remain in `scripts/characterize_gestaltdb.py`.

## Open questions

1. Should GestaltDB gain a native observation-time/info-horizon field, or is the
   application mapping sufficient? (INV-06 open question 1.)
2. Is the RDF importer's accepted fragment stable enough to version the
   `onto:*` ↔ IRI mapping against, or should Synirmos pin a profile revision?
3. Can native claim status ever replace application approval without losing
   review/authorization semantics? (Recommendation: no, for now.)
