# EPIC: Ontology-driven knowledge graphs, documents first

Parent **#1 (closed)**. [Temporal maintenance](../README.md#maintain-a-graph) extends the original graph lifecycle. See [the decoupling epic](EPIC_DECOUPLING.md) for the live
execution status, shared architecture, acceptance and dependency gates.

## Goal

**Priority refactor (#154):** ordinary ontology use now has the direct
[`Ontology` API](../ONTOLOGY_API.md). The release, approval and staging diagram
below describes the governed workflow, not a prerequisite for schema-driven
extraction or deterministic graph construction. New slices target the
`priority-api-simplifications` integration branch.

Build evidence-backed knowledge graphs from explicitly captured documents.
One approved, immutable ontology release constrains extraction and supplies
retrieval annotations. Keep lexical content, domain assertions and ontology
policy distinct, with source spans linking every published support to evidence.

```text
captured documents -> parse/chunk -> lexical graph
                                        | MENTIONS
approved ontology -> extraction schema -> proposals
                                        v
                         validation -> staging/review -> resolution
                                        v
                             support-preserving domain graph
                                        v
                   same-pin ontology policy -> cited retrieval
```

Repository text is a document projection, not a prerequisite for documents.
Use one neutral storage path backed by GestaltDB transactions/history.

## Current shape

- **Ontology:** registry classes/properties, aliases and reviewed evolution.
  New immutable releases use exact v4 bundles with activation last;
  historical v3 member-based releases remain readable.
- **Compilation:** immutable extraction-schema v2 provides closed-vocabulary
  admissibility and inherited constraints. Selected logical axioms compile
  through GestaltDB. Alternative domain/range classes remain alternatives,
  not conjunctive native inference axioms. Entailment is not extraction approval.
- **Lexical layer:** shared Markdown/plain-text parsing and deterministic chunks
  with original-byte maps and separate content/occurrence identity. Graph chunk
  writes omit vectors; the hybrid index tracks model and generation identity.
  Exact cosine search reports admission/completeness; hash embeddings are test fakes.
- **Extraction:** `Extractor.propose` returns unapproved neutral candidates.
  Schema-derived allow-lists pass IDs verbatim; byte/schema validation, durable
  staging and guarded reviews are outside the agent. The opt-in JERE provider is
  on `main`; `07_jere_to_kg.ipynb` and `tests/test_jere_publication.py` execute
  provider → validation → review → publication offline. That is fixture
  evidence, not real-model quality or default runtime wiring.
- **Resolution/publication:** qualified mentions stay distinct until reviewed
  merges; merge state is reversible and restartable. `publish_approved` rechecks
  bytes/schema/review and persists distinct supports, polarity, evidence and
  assertion/statement identity. Retry identity excludes incidental run IDs.
- **Retrieval:** a trusted ontology-context provider verifies policy through
  the borrowed reader's same approved scope/pin. The reference admits one complete
  context, then performs lexical selection and contextualizing-predicate traversal.
  Citations contain actual scoped quotes/spans/native versions, not entity IDs.
- **Demonstration:** an offline CC0 corpus exercises capture through publication,
  cited competency answers, old-pin replay and a policy flip. It proves fixture
  behavior, not real-model extraction quality or deployment capacity.

## Slices and open work

Notebooks are in `examples/onto_kg/notebooks/`. See the linked issues for live
tracker status; merging a feature does not by itself complete the parent epics.

| Slice / issue | Status | Acceptance focus / open points | Notebook |
| --- | --- | --- | --- |
| 0 / #2 Registry | Closed | Artifact round-trips, collision/merge consistency, immutable releases | `00_ontology_registry.ipynb` |
| 1 / #3 Persistence/compiler | Closed | Exact releases, horizon/pin safety, native bindings and schema conformance | `01_ontology_in_graph.ipynb` |
| 2 / #4 Lexical/embeddings | Closed | Scope-bound ranked references without query-time graph reprojection | `02_lexical_embeddings.ipynb` |
| 3 / #5 Guided extraction/staging | Closed | Dynamic vocabulary, schema/byte checks, rejected claims excluded with gaps, durable review and ontology binding | `03_guided_extraction.ipynb` |
| 4 / #6 Resolution/publication | Closed | Supports, evidence, reversal and idempotence; merges do not retract history | `04_resolution.ipynb` |
| 5 / #7 Retrieval | Closed | Selective same-pin hydration, policy-driven traversal and actual citations; no global top-k then access filtering | `05_dynamic_retrieval.ipynb` |
| 6 / #8 Final demonstration | Closed | Context comparisons, licensing, cited answers and [measured findings](../FINAL_DEMO.md) | `06_final_demo.ipynb` |

The integration gate #17 passed and #10 is closed. Composed shared-budget
recovery (#16) is deferred under #73. The final fixture showed why byte-valid
citations still need factual review: both edges were grounded, yet the fake
misclassified Ada. Keep semantic evaluation separate from replay checks. See
[decoupling sections 7–9](EPIC_DECOUPLING.md#7-scope-ownership-and-design-decisions)
for ownership and the completion DAG. A notebook or closed issue alone is not
proof that parent acceptance passed.

The [scope map](../SEARCH_PATHS.md) distinguishes full-context hybrid search
from the opt-in indexed cited path. Benchmarking is tracked in #71, deferred
until explicitly requested; tuning and new configuration remain out of scope.

## Required guarantees

- Capture is explicit and bounded; no hidden URL fetching, crawling or code execution.
- Scope/access/approval and source horizons apply before ranking/traversal, to
  endpoints and evidence as well as selected records. Never silently use current
  data when a historical pin cannot be represented.
- Schema conformity and matching quote bytes do not establish factual truth.
  Agents cannot approve candidates, grant access or publish ontology changes.
- Canonical names/embeddings/native equality never authorize physical merges.
  Contradictory claims and independent supports remain distinct records.
- Corrections append history; replay preserves identity and lineage. Breaking
  formats are explicit, with no destructive conversion of user stores.
- Output caps are not hard physical-work/RSS/time limits. Unknown counters remain
  unknown, unsupported guarantees fail explicitly, and measured workload targets
  precede scale claims.

## Non-goals and separately scoped evolution

Full OWL/SHACL, broad RDF import/export, new hosting providers, a governance UI
and autonomous publication are not this epic's delivery requirements. Selected
native compilation/reasoning is reusable behind neutral ports; it is not a
second reasoner or automatic integration of every GestaltDB subsystem.

Reviewed corpus induction shipped under #46. Mining gaps and estimating re-extraction impact are separate extensions. Observe/Suggest
does not authorize unattended publication; Guarded/Policy modes currently refuse
it. This future governance work is **not** Slice 6/#8, the sole final demo.

## Technical references

- [Capture/parsing/chunking](../TEXT_PIPELINE.md)
- [Ontology compilation](../ONTOLOGY_COMPILATION.md) and [persistence](../ONTOLOGY_PERSISTENCE.md)
- [Extraction boundary](../EXTRACTION_BOUNDARY.md) and [staging](../GUIDED_EXTRACTION.md)
- [Resolution/publication](../RESOLUTION.md) and [retrieval](../RETRIEVAL.md)
- [Final demo](../FINAL_DEMO.md), [integration gate](../INTEGRATION_GATE.md)
  and [native capability/scale evidence](../GESTALTDB_SCALE_REVIEW.md)
