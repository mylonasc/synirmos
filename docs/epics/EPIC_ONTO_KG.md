# EPIC: Ontology-driven knowledge graphs, documents first

Parent **#1**, open. The document-first foundation (PR #23) and the opt-in JERE
provider (PR #39) are on `main`; merging did not close the slices or parent
epics. Read [the decoupling epic](EPIC_DECOUPLING.md) for the live execution
status, shared architecture, acceptance and dependency gates. JERE evaluation
and runtime wiring remain under #9.

## Goal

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
Use one neutral storage path backed by GestaltDB 0.17 transactions/history.

## Current shape

- **Ontology:** registry classes/properties, aliases, merge/supersession,
  TOML/JSON artifacts, consistent immutable releases. Storage v3 retains exact
  source/release-qualified members and application/schema/native bindings;
  activation is last and loading verifies complete approved membership.
- **Compilation:** immutable extraction-schema v2 provides closed-vocabulary
  admissibility and inherited constraints. Selected logical axioms compile
  through GestaltDB. Alternative domain/range classes remain alternatives,
  not conjunctive native inference axioms. Entailment is not extraction approval.
- **Lexical layer:** shared Markdown/plain-text parsing and deterministic chunks
  with original-byte maps; separate content and occurrence identity. Co-located
  vectors require caller-supplied model identity. Exact cosine search reports
  admission/completeness; hash embeddings are test fakes, not semantic evidence.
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

Notebooks are in `examples/onto_kg/notebooks/`. Status is tracker status as of
2026-11-29; merged implementation does not by itself satisfy the open slices or
the parent epics.

| Slice / issue | Status | Acceptance focus / open points | Notebook |
| --- | --- | --- | --- |
| 0 / #2 Registry | Closed | Artifact round-trips, collision/merge consistency, immutable releases | `00_ontology_registry.ipynb` |
| 1 / #3 Persistence/compiler | Closed | Exact releases, horizon/pin safety, native bindings and schema conformance | `01_ontology_in_graph.ipynb` |
| 2 / #4 Lexical/embeddings | Open | ANN strategy, model/index/snapshot/access/deletion identity, workload targets (#29) | `02_lexical_embeddings.ipynb` |
| 3 / #5 Guided extraction/staging | Closed | Dynamic vocabulary, schema/byte checks, rejected claims excluded with gaps, durable review and ontology binding | `03_guided_extraction.ipynb` |
| 4 / #6 Resolution/publication | Open | Retraction of already-published facts; retain supports, evidence, reversal and idempotence | `04_resolution.ipynb` |
| 5 / #7 Retrieval | Open | Recall@k/context-precision/cost logging and indexed retrieval; no global top-k then access filtering | `05_dynamic_retrieval.ipynb` |
| 6 / #8 Final demonstration | Open | Final acceptance reconciliation after prerequisites; context comparisons, licensing, cited answers and measured findings | `06_final_demo.ipynb` |

Shared prerequisites remain under #10: #16 needs composed shared-budget recovery;
#17 needs the full workload matrix and explicit targets/backend scope. See
[decoupling sections 7–9](EPIC_DECOUPLING.md#7-scope-ownership-and-design-decisions)
for ownership and the completion DAG. A notebook or closed issue alone is not
proof that parent acceptance passed.

The [LLM / hybrid retrieval integration](../LLM_HYBRID_RAG.md) targets `main`
separately. Its LanceDB sidecar is a reusable index for #4/#7/#29; it does not
complete their graph integration, measurement or scale acceptance.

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

A later evolution loop may mine reviewed gaps, propose ontology changes,
estimate re-extraction impact and support reviewer workflows. Observe/Suggest
does not authorize unattended publication; Guarded/Policy modes currently refuse
it. This future governance work is **not** Slice 6/#8, the sole final demo.

## Technical references

- [Capture/parsing/chunking](../TEXT_PIPELINE.md)
- [Ontology compilation](../ONTOLOGY_COMPILATION.md) and [persistence](../ONTOLOGY_PERSISTENCE.md)
- [Extraction boundary](../EXTRACTION_BOUNDARY.md) and [staging](../GUIDED_EXTRACTION.md)
- [Resolution/publication](../RESOLUTION.md) and [retrieval](../RETRIEVAL.md)
- [Final demo](../FINAL_DEMO.md), [integration gate](../INTEGRATION_GATE.md)
  and [native capability/scale evidence](../GESTALTDB_SCALE_REVIEW.md)
