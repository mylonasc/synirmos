# Priority epic: simplify knowledge acquisition, graph reuse and agent context

**Parent: [#154](https://github.com/mylonasc/synirmos/issues/154) · `arch-refactor`**

## Execution status

**Integration:** #154 slice PRs now target `priority-api-simplifications`.
It starts at merged `bd69703` (S0 and S1A). Reviewed and merged S1B #169
(`ae686ea`) and S2A #168 (`c0b965a`) after all four GitHub checks passed.
Dependent topics can build on open slice heads with explicit dependencies.
Governance/lifecycle simplification remains the absolute priority. Historical
context and AST enriched parsing stay in the existing scope and stages.

Planning baseline: `9051be9` (Synirmos 0.6.1, GestaltDB 0.18.1). Treat target
examples as proposals except where verified below. Update this section with stage, slice, PR,
evidence, remaining checks and blockers at each handoff. Distinguish implementation,
verification and merge. An issue closing is not proof of acceptance.

Planning checkpoint: created and verified ten native sub-issues and eleven direct
blocking relationships under #154. All use `arch-refactor`. No external tracker
is a blanket prerequisite.

**S0A #155 (pushed `d4917b7`, [PR #166](https://github.com/mylonasc/synirmos/pull/166), merged):** [three executable fixtures and
hand-labeled outcomes](S0_REFERENCE_WORKLOADS.md). Focused tests: 3 pass, 2 strict
expected failures. Second-parent labels (#157) and current visibility after
same-key append (#158) require follow-up in their owning stages. Full gate passed:
1,396 library tests, 92.56% coverage, examples, package and wheel smoke.

**S0B #155 (PR #166, merged `610aa1e`):** two native probes
passed with `--extra rag` at `09f3417`: parameterized Cypher, explicit
subclass/inverse reasoning separate from stored edges, and typed
LanceDB prefilters on BM25 and vector search. Added [reproducible costs, consumer
inventory and budgets](S0_REFERENCE_WORKLOADS.md#s0b-repeatable-work-and-quality-gates).
Focused checks: 13 passed and the two S0A gaps reproduced. Repeated build embeds
zero rows but returns all 14 visible records; indexed lookup returns five.
`1964eb0` passed `uv run python scripts/check.py` on Python 3.11: 1,396 library
tests passed, 2 skipped, 92.56% coverage; 48 example tests passed, 1 skipped,
2 expected failures; package build and installed-wheel smoke passed. Four CI
checks passed. #155 closed; #156 and #157 unblocked.

**S1A #156 ([PR #167](https://github.com/mylonasc/synirmos/pull/167), merged
`bd69703`):** `KnowledgeBase.open`, `ingest_text`
and `document` support proposed-only local capture and scoped lookup without
an ontology. Three focused tests and `examples/onto_kg/local_workspace.py`
passed. Changed keys require explicit future replacement semantics (#158).
Full Python 3.11 gate passed: 1,399 library tests, 92.59% coverage, example
regressions, build and installed wheel.

**S1B #156 ([PR #169](https://github.com/mylonasc/synirmos/pull/169), pushed
`5a0ca66`, merged `ae686ea`):**
`Ontology.from_dict` and local `Ontology.load` now derive shared vocabulary,
extraction and native plans without artifact export/import or activation.
Existing GLiNER/Relex construction shares that vocabulary. 56 focused tests and
`examples/onto_kg/simple_ontology.py` passed. Full Python 3.11 gate with CI extras:
1,419 library tests passed, 92.64% coverage, 48 example tests passed, 1 skipped,
2 expected S0 gaps; package and new installed-wheel smoke passed. CI push coverage
now includes integration. Next: review S1B, continue S2 adapters in #168's line,
and retain S3 ownership of graph persistence, selection and ingestion. S1 is not
closed by this PR; combined scoped ingestion/retrieval remains to verify.

## Decision and motivation

Synirmos should let a developer answer three questions with the same knowledge base:

1. What can I learn from these sources, deterministically and with models?
2. What do I already know that would help interpret the next source?
3. Which passages, relationships and justified inferences should an agent see now?

The existing library solves substantial parts of all three. The friction is in
connecting them. A parser author encounters storage profiles to express a known
edge. A local user encounters release administration, access grants, temporal
intervals and staging to try an extractor. A caller of `Session.retrieve()` gets
the lexical path even though multi-channel indexed search exists. A publisher
given no exposure does not automatically find prior knowledge. Adding another
facade over all the same mandatory steps would leave these problems intact.

**Priority:** eliminate unnecessary work as well as public parameters. Lifecycle,
approval, audit and governance serve applications that need them. They do not
define ordinary acquisition or retrieval. Store useful knowledge with its origin;
do not require a review journal, worker, named release ceremony or fake credentials
to inspect it. A local candidate is never implicitly approved. Keep governed
publication explicit and isolated from exploration.

This document supersedes conflicting forward requirements in `PROJECT_SPEC.md`,
the [decoupling](epics/EPIC_DECOUPLING.md), [ONTO-KG](epics/EPIC_ONTO_KG.md),
[repository](epics/EPIC_REPOSITORY.md) and [JERE](epics/EPIC_JERE.md) plans.
Each slice edits the affected specifications, examples, issue dependencies and
guides in the same PR. Mark historical decisions as such; do not erase results
or silently declare old acceptance satisfied. Avoid a second permanent pipeline.

## Runtime design

```mermaid
flowchart TD
    S[Explicit source capture] --> P[Parse and emit structure in one pass]
    P --> D[Deterministic facts]
    P --> T[Passages with owners and metadata]
    T --> E[NER and relation extraction]
    O[Ontology] --> E
    O --> G[(GestaltDB)]
    D --> W[Resolve and write bounded batches]
    E --> W
    W --> G
    G --> I[Search projection]
    I --> L[(LanceDB)]
    G --> R[Context selection and assembly]
    L --> R
    R --> A[Agents]
    R -->|prior committed context| E
    R -->|identity candidates| W
```

| Owner | Responsibility | Avoid |
| --- | --- | --- |
| Synirmos | Explicit acquisition, source maps, deterministic structure, vocabulary, extraction, linking, contextual ranking, provenance and projection updates | Another graph engine or workflow platform |
| GestaltDB | Authoritative graph, indexes, transactions, history, Cypher and supported ontology reasoning | Duplicating these in Python or buffering a second complete graph |
| LanceDB | Rebuildable BM25/vector index over passages, entities and relationships | Authoritative entity identity, policy decisions or independent facts |
| Host / Studio | Trust boundaries, review decisions, job dispatch, progress, operational recovery | Mandatory application setup in the library quickstart |

GestaltDB is a deliberate dependency. Pure parsers and proposers still run without
opening it. The long-term enrichment architecture is **language- and source-agnostic**:
`Enricher`, pure structural `Ontology` fragments (`document`, `code`, `git`) with
typed `DatatypeProperty` metadata, version-addressed `FileVersion` identities, and
`ParserRegistry` define one stable contract toward storage, retrieval and reasoning.
Specialized Git/GitHub or language-specific adapters (such as future optional
Tree-sitter grammars) build richer observations on top of that same interface rather
than introducing parallel storage pipelines. LanceDB is the supported hybrid engine; retain the explicit `rag`
install path so deterministic use needs no embedding service. No automatic remote
calls, hidden crawling or execution of indexed code. No requirement for another
backend, full OWL/SHACL, unrestricted agent Cypher or general reasoning engine.

### Target: one ordinary workflow

Illustrative end state; `embedder` and `extractor` are supplied by the caller.
The workspace owns resources. `Pipeline` describes acquisition choices, not a
job queue. `Enrichment` is a bounded parser contribution. `Ontology` derives
model and graph views. A shared retriever supplies task-specific context.

```python
from synirmos import KnowledgeBase, Ontology, Pipeline
from synirmos.sources import Directory, GitRepository

ontology = Ontology.load("software.ttl")
with KnowledgeBase.open("./knowledge", ontology=ontology, embeddings=embedder) as kb:
    kb.ingest(GitRepository("./repo"))  # deterministic, no extractor
    pipeline = Pipeline(extractor=extractor, context="hybrid")
    report = kb.ingest(Directory("./docs"), pipeline=pipeline)
    answer = kb.retrieve(
        "How does the gateway authenticate?", mode="hybrid",
        filters={"project": "Apollo"}, entity_types=["SoftwareComponent"],
        hops=2, reasoning=True, max_tokens=1800,
    )
    print(report.diagnostics, answer.to_markdown())
```

Ordinary ingestion returns counts, diagnostics, affected IDs or a bounded iterator
and index readiness, not a full Python graph. Local, explicitly isolated exploration
may inspect extracted candidates with their status. Default agent context and
feedback use eligible committed knowledge only. A host may explicitly select a
restricted exploratory view; it cannot widen a grant or promote a candidate.
Report when the latest batch is not yet eligible or indexed. The example does not
promise that every newly proposed fact appears in the answer.

### Keep the guarantees that affect answers

| Keep | Simplify |
| --- | --- |
| Stable source-qualified IDs; original-byte spans or native structural evidence; distinct supports | Generate identity and evidence internally, expose useful citations |
| Validity, observation and information horizon distinct from DB time | Source adapters derive known times; document local capture defaults and unknowns |
| Read scope before ranking, expansion, inference and citations; one pinned view | Workspace manages sessions; host supplies trusted grants in shared deployments |
| Endpoint integrity, schema admissibility, grounding and bounded processing | Validate at actual trust boundaries; show rejected proposals as diagnostics |
| Replay, corrections, withdrawals, index consistency and configuration identity | Record the minimum needed to reproduce or repair; avoid mandatory full run ledgers |
| Conservative identity and claim status | Never use name similarity, ontology equality or model confidence as approval |

## Stage dependencies and ownership

**S2A update #157:** Joint parsing is source-first. `parse_enriched` passes the
original source to the parser once with a bounded output collector. Eight focused
tests and both the listing and synthetic PDF examples passed, including a
single-use stream and a Git comparison without documents. No live Docling test.
S3 consumes this result without re-parsing. Full gate with CI extras passed:
1,407 library tests, 92.58% coverage, examples, build and installed-wheel smoke.

**S2A #157 ([PR #168](https://github.com/mylonasc/synirmos/pull/168), merged
`c0b965a`):** after S0 merge `610aa1e`, added
`synirmos.enrichment.Enricher` for bounded source-qualified entities, supported
edges and owned passages. Four focused tests and `custom_enrichment.py` passed
offline. Full Python 3.11 gate with CI extras passed on `30fc7f7`: 1,400 library
tests, 92.56% coverage, examples, package and installed wheel. The test suite
includes both the existing LLM and new parser enrichment cases. S2B owns source
adapters; S2C owns Git comparisons. Persistent mapping belongs to S3.

**S2B/C #157 (source adapters implemented, unmerged):** the actual Python AST
joint parser emits definitions, unresolved import references and owned docstring
spans from one syntax parse. Selected paths, Markdown and structured records
have bounded adapters. Captured Git comparisons emit facts with their actual
parent, old/new versions and deletion semantics. The S0 Git merge workload now
checks two labeled parent comparisons and composes the changed file with its
AST definitions. [PR #170](https://github.com/mylonasc/synirmos/pull/170), tested
revision `5385bca`: 1,432 library tests and 92.42% coverage, 49 example passes,
one expected S3 replacement gap, build and installed-wheel smoke. The first
full run exposed an import-boundary violation; parser implementations now use
their domain module directly, while the public import remains unchanged.
S3 structural persistence is stacked on #170, not blocked on its merge.

**S3A #158 ([PR #171](https://github.com/mylonasc/synirmos/pull/171), stacked
on #170):** `KnowledgeBase.ingest`
persists one bounded structural observation from a joint parser or its result,
without staging, approval, model calls or reparsing. Evidence, owned passages
and graph edges share the native transaction. Trusted-local parameterized
`cypher` queries the graph; it is not an agent or historical visibility API.
The S0 merge-to-AST path returns `Gateway` and its original docstring. Full local
gate with CI extras passed at `4b29ec4`: 1,436 library tests (92.38% coverage),
49 example passes, one expected replacement gap; build and installed wheel.
Remaining
S3 work: explicit replacement and independent support changes, parser/config
binding, ontology-aware extraction and validation, and larger bounded batches.

**S3 #158 local replacement ([PR #172](https://github.com/mylonasc/synirmos/pull/172),
stacked on #171):** `replace_text` atomically
replaces an exact local text revision and retires only its lexical records and
owned evidence. Pinned reads, independent same-text sources, restart/replay,
multiple chunks, empty edits and refusal of oversized edits are covered. A
native sequence probe measured one commit for replacement and zero for replay.
Governed append remains append. Separate local/original S0 assertions now pass;
this does not retire semantic supports or synchronize LanceDB. Full local gate
with CI extras passed at `bced70b`: 1,439 library tests (92.38% coverage),
51 example tests, package build and installed-wheel smoke. Next: parser/config
and ontology binding, followed by semantic-support handling.

**S3 #158 observation binding ([PR #173](https://github.com/mylonasc/synirmos/pull/173),
stacked on #172):** joint results carry the
parser/version/configuration when known. Optional `KnowledgeBase.open(ontology=...)`
binds a content-addressed definition to each structural observation, with no
activation or review step. `kb.observation(..., at=...)` restores that exact
definition, including after reopen and out-of-order capture delivery. Conflicting
replay fails without replacing either the graph or its definition. 114 focused
checks passed. Full local gate with CI extras passed at `56d9866`: 1,443 library
tests (92.39% coverage), 51 example passes, build and installed-wheel smoke.
Next: validated semantic extraction and independent supports. Scoped hybrid
retrieval is not part of this checkpoint.

**S3 #158 semantic supports ([PR #174](https://github.com/mylonasc/synirmos/pull/174),
stacked on #173):** repeated observations of the
same payload keep one current row whose `evidence_ids` union through an
unreviewed `CORRECT` of the current version; an exact replay writes nothing
(writer retry key) and reports `recorded` supports; a different payload stays
a competing version with readable history. Relation identity became
observation-independent (`enrichment-v2` mapping), so one
`(source, predicate, target)` edge accumulates supports across observations.
`kb.withdraw_observation` retires one observation's evidence and record,
reinforces rows that keep other supports and retracts only rows losing their
last support; unknown or already-withdrawn returns `None`. Merges and
withdrawals stamp at the writer's wall-clock pin, so earlier as-of views keep
the supports known then. `StructureReport.supports` reports new/supported/
recorded counts. Full local gate with CI extras passed at `1b15533`: 1,453
library tests (92% coverage), 39 example regressions, build and
installed-wheel smoke. Remaining S3 work: ontology-guided extraction/validation
surface and larger bounded batches.

**S3 #158 version-addressed multi-language enrichment (`feat/s3-versioned-multilang-enrichment`,
stacked on #174):** unified structural parser emissions under Synirmos's pure
`Ontology` model (`Ontology.structural("document", "code", "git")`,
`Ontology.compose(...)`, collision-safe `native_labels()` / `native_predicates()`,
and `onto:` normalization in `Enricher`). Adopted a **version-addressed code and
document graph**: `FileVersion` keyed by `(path, git_blob_oid)` links
`OF_FILE -> File`, so `enrich_git_changes`, `enrich_python`, `enrich_typescript`
(new zero-dependency TypeScript/JavaScript second language), and `enrich_markdown`
compose on the same immutable `FileVersion` without leaking stale symbols across
commits or branches. Added the language- and source-agnostic `ParserRegistry` /
`LanguageEnricher` plugin seam and bounded multi-observation `KnowledgeBase.ingest_many`.
Fixed PR #174 review findings: optional edge qualifier `key` on `Enricher.relate`
(fixing multi-alias Python/TS `IMPORTS`), refusal of backdated withdrawals that
would erase newer supports, paginated endpoint scoping in `current_rows`, and
full write-count checking in `map_enrichment`. Verified offline in
`examples/onto_kg/multilang_repository.py` and `tests/test_multilang_versioned_graph.py`.

**S3 #158 extraction pipeline (`feat/s3-extraction-pipeline`, targeting
`priority-api-simplifications`):** added `synirmos.Pipeline` and the pure
`synirmos.extraction.simple.extract(passage, schema, extractor, ...)` adapter
supporting both existing `Extractor` port implementers (`CapitalizedMentionFake`,
`GlinerExtractor`, `GlinerRelexExtractor`, `JereExtractor`) and simple callable
extractors without manual host ceremony. `KnowledgeBase.ingest`, `ingest_many`,
and `ingest_text` accept `pipeline=Pipeline(...)` and persist structural facts,
validated `PROPOSED` semantic entities/relations, `MENTIONS` provenance edges,
and exact original-byte (or native-rendered, `source_span=None`) evidence in one
atomic graph without re-parsing or staging. Mandatory byte grounding always fails
closed; `on_schema_error="report" | "strict"` controls schema violations.
Context modes `"none"` and `"structural"` run offline; `"graph"`/`"hybrid"`
fail explicitly until S6. Added `examples/onto_kg/extract_pipeline.py` and
`tests/test_extraction_pipeline.py`.

Dependencies are **direct completion gates**, not a ban on early design or fixture
work. S1 and S2 run in parallel. After S5, S6 and S7 can proceed independently:
S6 initially uses frozen, explicitly rebuilt generations; integrated continuous
reuse is verified in S8. S8 migration inventory can start at S0. Stage headings
below define the scope of each GitHub sub-issue. Lettered slices are ordered
within a stage unless specified. Each slice includes an offline example, focused
tests and migration/spec updates. Prefer small PRs over a package-wide rewrite.

| Stage | Direct prerequisites | Deliverable |
| --- | --- | --- |
| S0 [#155](https://github.com/mylonasc/synirmos/issues/155) | None | Baselines and capability map |
| S1 [#156](https://github.com/mylonasc/synirmos/issues/156) | S0 | Local workspace and shared ontology |
| S2 [#157](https://github.com/mylonasc/synirmos/issues/157) | S0 | Source-neutral enrichments |
| S3 [#158](https://github.com/mylonasc/synirmos/issues/158) | S1, S2 | Native graph mapping and Cypher |
| S4 [#159](https://github.com/mylonasc/synirmos/issues/159) | S3 | Unified retrieval and agent output |
| S5 [#160](https://github.com/mylonasc/synirmos/issues/160) | S4 | Metadata constraints and reasoning |
| S6 [#161](https://github.com/mylonasc/synirmos/issues/161) | S5 | Context-assisted ingestion |
| S7 [#162](https://github.com/mylonasc/synirmos/issues/162) | S5 | Incremental projection and recovery |
| S8 [#163](https://github.com/mylonasc/synirmos/issues/163) | S6, S7 | Governance separation and consumer migration |
| S9 [#164](https://github.com/mylonasc/synirmos/issues/164) | S8 | Retire superseded paths and release evidence |

## S0 — Establish reference workloads and measure current friction

**Why / current:** `examples/onto_kg/simplified_lifecycle.py` sets up policy,
timing, registry export/import and retrieval for one sentence. It demonstrates
passage retrieval, not extraction. `00_quickstart.ipynb` also teaches reviewed
publication. Neither should be the only measure of a first useful graph.

**Target:** executable comparisons of `kb.ingest(source)`, `kb.cypher(...)` and
`kb.retrieve(...)` with the current paths. Record missing capabilities as gaps,
not passing mocks of a future API.

### A. Freeze three small, offline reference workloads

- [ ] Repository: nested folders, Python symbols, Markdown, Git rename, deletion
  and two-parent comparison. Specify expected paths from commit to changed file
  to defined symbol and a supported semantic mention.
- [ ] Technical corpus: aliases, subclass, inverse predicate, ambiguous names,
  conflicting statements and two projects. Specify accepted graph answers,
  citations and a high-scoring forbidden passage.
- [ ] Growing corpus: ingest A, reopen, ingest B, correct A, replay. Include a
  future observation, duplicate text with distinct owners and a withdrawn alias.
  Use synthetic fixtures and labeled fake/recorded model outputs; no credentials.

### B. Measure cost and map dependencies before refactoring

- [ ] Record environment, corpus sizes, public imports/required arguments, user
  steps, native writes, index rebuild work, embedding/model calls, hydrated
  records, latency and bounded memory observations. Separate cold/warm and
  unavailable measurements. Reuse #71 and `docs/READ_PATH_PERFORMANCE.md`.
- [ ] Record retrieval recall at k, correct citations, linking precision/recall,
  relation quality and context tokens where ground truth exists. Decide numerical
  regression budgets for controlled workloads before performance claims.
- [ ] Map consumers including Studio, scripts, notebooks and installed-wheel smoke
  to keep/consolidate/move/retire decisions. Verify the pinned GestaltDB Cypher
  subset, native inference visibility and LanceDB filters with small probes.
  Publish reproduction commands, failures and baselines for S1–S9.

## S1 — Simplify the local workspace and compile one ontology

**Why / current:** `src/synirmos/facade.py` exposes `Synirmos.open`,
`KnowledgeStore.collections_for`, `WritePolicy`, `TrustedAccess`, `RevisionTiming`,
`ReadPoint`, `OntologyGateway.publish`, release selection and `kg.session`.
These express real host responsibilities. Local callers currently manufacture
much of that configuration before doing useful work.

```python
# Current shape, configured host objects omitted
with Synirmos.open(path) as kg:
    release = kg.ontologies.publish(document, at=now, policy=policy)
    doc = kg.ingest_document(key, title, text, source_instance=source,
                             policy=policy, timing=timing)
    with kg.session(ontology=release, access=access, known_at=point) as session:
        ...

# Target
ontology = Ontology.from_dict({"entities": ["Person", "Organization"],
    "relations": {"WORKS_FOR": {"domain": "Person", "range": "Organization"}}})
with KnowledgeBase.open(path, ontology=ontology) as kb:
    report = kb.ingest_text(text, key=key)
```

### A. Local ownership and defaults

- [ ] Ingest and reopen a local text source in ≤10 user lines without creating
  a policy, scope, review journal, collection list or temporal interval. Allow
  structural ingestion without a domain ontology. No dummy repository identity.
- [ ] Distinguish a new local workspace from a governed store; never reopen the
  latter with broader defaults. Test denied reads/writes, explicit historical
  selection, backdated observations, resource closure and idempotent re-ingest.
- [ ] Return concise counts and diagnostics. Keep source clocks and access checks
  in adapters. Reuse existing transactions and release identities; avoid a second
  local storage implementation or a mandatory file export/import round trip.

### B. Vocabulary and native compilation from one input

- [ ] Support a small dictionary and a documented local ontology file subset via
  `Ontology.load(path)`. Resolve IDs, labels, descriptions, aliases, attributes,
  hierarchy and relation alternatives once. Reject unsupported constructs or
  label collisions explicitly; no implicit remote imports.
- [ ] Reuse `processing/ontology/compiler.py`, `extraction/schema.py` and existing
  label adapters. Demonstrate matching GLiNER, Relex, JERE, linking and retrieval
  vocabulary IDs offline. Coordinate #151; descriptions remain model-configurable.
- [ ] Cache by exact ontology/config identity. Show changes invalidate affected
  artifacts without reinterpreting prior data. Test alternative domain/range
  choices versus native inference; entailment cannot approve an extraction.

## S2 — Make parser enrichment a source-neutral extension point

**Why / current:** `core/parsing.py:ParsedDocument` carries text structure.
`runtime/documents.py:run_standalone` returns revisions, parsed documents and
chunks. `ingest_document(parser=..., chunker=...)` accepts adapters, but adding
custom graph facts entails learning storage mapping. `sources/git.py` already
captures `FileChangeRecord`; the Git projection in `storage/mappings/repository.py`
connects snapshots, parents and branches without exposing those changes as facts.

```python
from synirmos.enrichment import parse_enriched

def parse_rows(rows, out):
    for key, description in rows:
        owner = out.entity("Product", key=key, evidence=key)
        out.native_passage(description, owner=owner, locator=f"{key}:description")

batch = parse_enriched(rows, parse_rows, source_instance="inventory", revision_id="snapshot:42")
```

### A. Bounded enrichment contract

- [ ] Accept a joint parser-enricher. Enrichment describes **what a parser emits**,
  not a mandatory processing stage. One conversion and one visit per layout item
  can emit entities, edges, metadata and passages. Do not require a flat text
  representation, a second enrichment walk or a generic splitter. Standalone
  enrichers remain useful when facts come from independent inputs.
- [ ] Native Git comparisons, listings and record streams must work without a
  document, text, byte offsets or even passages. Source plus revision identifies
  the observation. Captured documents are one specialization with byte evidence.

- [ ] Keep parsing pure. Allow incremental entity, relationship and owned passage
  contributions with stable keys, typed metadata, diagnostics and original spans
  or native evidence. Reject missing endpoints, invalid spans and conflicting IDs.
- [ ] Demonstrate a custom enricher in ≤30 lines without DB, model, authorization
  or storage-profile imports. Verify repeated content preserves occurrences,
  Unicode/CRLF offsets, bounded truncation and deterministic replay.

### B. Files, text, symbols and structured records

- [ ] Explicit bounded directory selection, no hidden crawling, symlink escapes
  or code execution. Produce folder containment, Markdown sections/links, Python
  definitions/imports and contextual docstrings using existing parsers.
- [ ] Map a structured record ID and foreign key without a model. Test missing
  targets and ambiguous references; distinguish syntax from inferred semantics.
  Propagate owner, project, path, language and heading to extraction passages.
- [ ] Execute the joint Python AST adapter in the repository workload; prove one
  AST parse of the captured blob, real `DEFINES` edges, scoped import references
  and original-byte docstring evidence. Never run indexed source code.

### C. Git comparisons

- [ ] Project `Commit → HAS_CHANGE → Change` with comparison identity, status,
  old/new paths, object IDs and links to applicable file versions. Cover root,
  merge parents, copies, renames, deletes, binary files and bounded history gaps.
  Mark similarity-based rename detection as such. Do not fabricate diff hunks.
- [ ] Preserve existing branch, snapshot and GitHub evidence. Coordinate #19/#20
  without making provider migration a blocker. Deliver model-free batch fixtures
  for S3 and update `docs/epics/EPIC_REPOSITORY.md`.

## S3 — Stream enrichments and extracted facts into a Cypher-friendly graph

**Why / current:** a caller can inspect a proposal, but the usual route to a
persisted domain assertion goes through `kg.publisher(..., staging_path=...)`,
`publisher.propose(..., session=...)` and `publisher.publish(..., decision=...)`.
Repository and document mappers also produce different shapes. A graph user
should be able to inspect construction results without administering publication.

```python
# Target, trusted local workspace
kb.ingest(GitRepository(root))
rows = kb.cypher("""
    MATCH (c:Commit)-[:HAS_CHANGE]->(d:Change)-[:MODIFIES]->(f:File)
    WHERE c.sha = $sha RETURN f.path, d.status
""", params={"sha": sha})
report = kb.ingest(notes, pipeline=Pipeline(extractor=extractor))
```

### A. One bounded construction path

- [x] Accept S2 joint output directly, including batches with no passages or document.
  Prove one parser invocation during ingestion
  and no re-conversion for graph projection, indexing or extraction. Retain the
  revision, parser/config identity, owner, native locator and layout metadata.
  Rendered text offsets refer to that rendering only. Never manufacture PDF byte
  spans, or pass native-only evidence into a byte-grounding check as verified text.

- [x] Map S2 batches and ordinary document ingestion through shared GestaltDB
  writers. Persist structural, semantic and evidence links in one graph. No
  whole-corpus Python graph, duplicate source capture or staging round trip.
- [x] Demonstrate a simple `extract(passage, schema, context=None)` adapter for
  existing proposers. Generate profiles and budgets internally. Keep independent
  parser/proposer use. Inspect local candidates without claiming approval.
- [x] Structural integrity and grounding are mandatory. Strict versus reporting
  policy controls how schema errors surface; rejected items remain diagnostics,
  never eligible facts. Preserve governed publication rechecks at trust boundaries.

### B. Native graph shape and access

- [x] Specify collision-safe mapping of ontology IDs to native labels/types and
  stable IDs. Run parameterized queries for folders, changed files, classes,
  `Person → WORKS_FOR → Organization` and mixed structural/semantic paths on the
  pinned backend. A user need not traverse administrative records.
- [x] Distinct supports survive deduplication. Withdraw one then the last support;
  test current and historical reads, replay, rollback and correct truth/status.
  Document how candidate and eligible views stay distinct in native queries.
- [ ] Trusted local Cypher is explicit. Do not expose an unrestricted handle or
  write-capable query to agents. Keep scoped readers where native operations
  cannot enforce visibility. Benchmark bounded transactions versus bulk paths
  before selecting optimizations. Document schema/version and safe migration.

## S4 — Unify hybrid search, graph expansion and agent context

**Why / current:** `Session.retrieve()` calls the lexical `retrieve()`. Indexed
callers separately configure `HybridVectorGraphStore.build`, `open_candidates`
and `retrieve_indexed(query, candidates=..., ontology=..., seed_kinds=...)`.
`retrieval/indexed.py` already ranks chunks, entities and relations, reads by ID
and assembles citations. Use it as the starting point; do not rewrite ranking.

```python
# Current: host assembles a pinned candidate session and ontology provider
result = retrieve_indexed(text, candidates=candidates, ontology=provider,
                          mode="hybrid", max_hops=2, max_fanout=8)
# Target: the workspace selects one consistent graph/index view
ctx = kb.retrieve(text, mode="hybrid", hops=2, fanout=8, max_tokens=1500)
print(ctx.to_markdown())
```

### A. One request path and explicit strategies

- [ ] Make the existing same-pin historical context requirement visible in the
  API: a local `as_of` shortcut may set both validity and knowledge time; advanced
  reads can use separate instants. Graph/evidence, ontology and search generation
  must match the requested view. Missing historical index is explicit, never
  a current-data fallback. This is not the native local Cypher snapshot option.

- [ ] `lexical` (BM25), `vector`, `hybrid` (fusion) and `graph` (IDs/structured
  selection) share selection and assembly. `hops=0` permits seed-only retrieval.
  Document which modes require the extra, index and embedder. No silent fallback
  from a missing embedder, stale generation or incompatible ontology.
- [ ] Reuse one query embedding across channels. Test chunk-only, entity-only,
  relation-only and mixed queries. Deterministic order, score provenance,
  fanout/candidate limits, record-version checks and no full graph hydration.
  Measure metadata scans separately from hydrated records.
- [ ] Keep explicit no-index lexical reference until parity/migration is decided.
  Do not call a different scorer BM25. Graph-only lookup needs no embeddings.

### B. Assemble useful, bounded context

- [ ] Expose `passages`, `entities`, `relations`, `inferences`, `citations` and
  `diagnostics` with JSON and Markdown renderers. Include source locator, status,
  provenance and why each item was selected. Avoid a universal context object
  passed wholesale into every consumer.
- [ ] Deduplicate overlapping evidence, retain distinct supports and prioritize
  complete statements with citations over dangling references. Test tight budgets,
  tokenizer/estimate semantics, empty versus partial results, stale IDs, denied
  endpoints and future evidence. Close borrowed sessions on exceptions.
- [ ] Compare against S0 lexical and existing indexed outputs. Update
  `docs/SEARCH_PATHS.md`, `docs/RETRIEVAL.md` and an offline agent example.

## S5 — Make metadata filters and ontology reasoning practical

**Why / current:** `retrieval/graph_hybrid.py:_project` primarily projects IDs,
labels, evidence and class/predicate metadata. `integrations/lancedb.py:_prefilter`
can scan serialized metadata to evaluate a callback. `include_inferred=True`
uses selected inverse, symmetric, subproperty and reviewed equivalence steps;
this is not complete native entailment. `Session.reasoning(frozen_reads=...)`
is a distinct advanced path.

```python
# Current, if the projection contains the field
retrieve_indexed(q, candidates=c, ontology=p, include_inferred=True,
                 metadata_filter=lambda row: row.get("project") == "Apollo")
# Target
kb.retrieve(q, filters={"project": "Apollo"}, seed_filters={"language": "python"},
            entity_types=["SoftwareComponent"], include_subclasses=True,
            relations=["DEPENDS_ON"], reasoning=True, hops=2)
```

### A. Filter before ranking and respect boundaries during traversal

- [ ] Propagate S2 owner metadata. Define typed columns for common paths, projects,
  repositories, dates, source/document kind, language, author and ontology IDs.
  Specify missing values, multiple owners, ranges, membership and prefix matching.
  Preserve extra metadata. Reject invalid fields/operators; never interpolate
  arbitrary model-provided expressions into backend queries.
- [ ] `filters` constrain all returned context; `seed_filters` only narrow starting
  points. Neither broadens host scope. A Python seed may reach allowed project
  documentation; a shared entity must not expose another project's support.
  Verify rank-before-filter counterexample, mixed-owner citations and scoped
  inference. Apply restrictions to both search channels before top-k.
- [ ] Push supported predicates into LanceDB and graph restrictions into native
  lookups. Compare selectivity and scan counts with the callback reference. Keep
  unsupported predicates explicit, never ignore them or silently scan unboundedly.

### B. Bounded, explainable reasoning

- [ ] Use the S1 ontology for subclass/type selection and predicate expansion.
  Verify inverse, symmetric and subproperty parity with current examples. Add
  selected transitive steps/property chains only where native support, provenance
  and bounds are verified; document unsupported constructs and query visibility.
- [ ] Separate asserted and inferred results; include derivation and visible
  supporting evidence. Test cycles, work-limit truncation, inverse direction,
  stale ontology, restricted premises and withdrawal of the last support.
  Do not imply ordinary Cypher sees inferred edges or persist inferred claims as
  independent evidence. Compare reasoning on/off using S0 competency questions.

## S6 — Reuse committed knowledge during extraction and linking

**Why / current:** `KnowledgePublisher.propose(..., exposure=None)` defaults to
`ExposureSet(scope=session.scope)`. The caller must arrange useful prior context.
`context/providers.py`, `resolution/linking.py` and extraction jobs already have
selection, linking and exposure machinery. Reuse it rather than creating an
independent ingestion search engine. S6 can run on explicitly rebuilt snapshots.

```python
# Current
proposal = publisher.propose(doc, extractor, session=session, exposure=exposure)
# Target
pipeline = Pipeline(extractor=extractor, context="hybrid")
report = kb.ingest(next_batch, pipeline=pipeline)
```

### A. Task-specific prior context

- [ ] Support `none` (independent), `structural` (owner and parser hints, default),
  `graph` (eligible identities/neighbors) and `hybrid` (also relevant passages).
  Show effective strategy and missing-index behavior. Never trigger a model or
  external call merely by opening a workspace.
- [ ] Pin the eligible prior view for a batch. Detect mentions, find exact IDs,
  aliases and compatible types, then use bounded contextual evidence for ambiguous
  cases and relationship extraction. Use the S4/S5 retriever with task-specific
  budgets; do not send whole graphs or generic agent messages to every model.
- [ ] GLiNER/Relex use labels and linking hints; JERE receives grounded context
  with separate prior and source fields. Record actual exposure/config identity
  for cache invalidation. Verify with recorded inputs, no provider credentials.

### B. Conservative linking and feedback safety

- [ ] Coordinate #121. Ingest “John Smith leads Apollo”, then “Smith introduced
  the gateway” in Apollo. Show an eligible candidate, explain match features and
  preserve ambiguity with a second Smith. Exact source IDs, not names alone,
  support deterministic reuse. No implicit physical merge or approved publication.
- [ ] Exclude the current occurrence as independent evidence, disallowed or
  withdrawn facts, future records, out-of-scope identities and unapproved context
  in governed reads. Inferences may guide selection but cannot support themselves.
  Re-run after correction; invalidate cached decisions when relevant context changes.
- [ ] Compare independent, structural, graph and hybrid strategies on S0 ground
  truth; report linking errors, relation quality, model calls, tokens and latency.
  Demonstrate stable batch replay and document batch-order effects, including the
  empty first batch. Update `docs/epics/EPIC_JERE.md` and extraction examples.

## S7 — Incrementally synchronize GestaltDB and LanceDB

**Why / current:** `HybridVectorGraphStore.build` and `GraphHybridIndexer.prepare`
use a complete selected graph for generation construction. `open_candidates`
already ranks without full reprojection. Keep that read property and full rebuild
as a repair oracle; avoid rebuilding every embedding after a small change.

```python
# Target: graph commit is authoritative, readiness is explicit
report = kb.ingest(changed_sources, pipeline=pipeline)
if not report.index_ready:
    kb.sync_index()  # explicit writer action, safe to resume
```

### A. Track affected projections

- [ ] Record bounded changed IDs/tombstones with the graph commit or provide an
  equivalent replayable native change cursor. Define version, scope, projection,
  model and ontology identity. Include affected ownership, alias, class and
  relation text when an endpoint name, support or visibility changes.
- [ ] Reuse parsed content and embeddings only under matching content/config;
  retain distinct occurrences and access boundaries. Separate extraction cache
  identity from embedding identity. Test rename, metadata-only edit, deletion,
  retraction, merge reversal and model/dimension changes.

### B. Safe generation publication and recovery

- [ ] Apply bounded incremental updates/deletes and publish readiness only when
  complete. No assumed cross-database atomicity. Inject crashes after graph commit,
  during Lance writes and before publication. Resume without duplicates; leave
  old pinned readers consistent. Never serve stale current answers, widen scope
  or repair from a scoped reader. Surface rebuild requirements explicitly.
- [ ] Compare eligible rows, IDs, exact-mode results and citations with a clean
  rebuild. Characterize ANN recall separately. No embeddings on unchanged replay;
  a one-file edit must not re-embed unrelated records. Measure scan, write and
  storage amplification, including deferred native index maintenance.
- [ ] Demonstrate incremental reopen and query without a job queue. Document
  backup, rebuild, retirement and unsupported migration paths. Supply the S8
  integration fixture with consistent graph and index revisions.

## S8 — Separate application governance and migrate real consumers

**Why / current:** `KnowledgeStore` exposes publication, merge/unmerge, synthesis,
rule packs and world accessibility alongside ingestion. `runtime/jobs.py`,
`job_worker.py` and `extraction_jobs.py` support Studio's operational needs.
Application behavior should not dictate every parser, extraction or query call.

```python
# Current reviewed route (retain explicitly for governed consumers)
staged_id = publisher.stage(proposal)
trace = publisher.publish(staged_id, decision=decision, original=data)
# Target ordinary route (no approval transition)
report = kb.ingest(source, pipeline=pipeline)
```

### A. Separate by responsibility, not by duplicating logic

- [ ] Move queue dispatch, pause/recovery and durable review orchestration behind
  application/extension imports. Keep the shared extraction/linking functions
  usable synchronously. Verify no queue, review journal or release export created
  by ordinary ingestion. Coordinate Studio #140 and #131; preserve recovery and
  governed revalidation for consumers that need them.
- [ ] Keep support correction, explicit review decisions, restricted reads and
  replay. Isolate ontology administration, reviewed merges, synthesis, signed and
  possible-world reasoning where still used (#87). Retire unused paths only after
  documenting capability and version decisions. No silent data conversion.
- [ ] Check minimal import/install boundaries and each relevant extra. Avoid new
  distributions solely to move files. Keep GestaltDB first-class and the LanceDB
  hybrid workflow documented, tested and accessible through the same workspace.

### B. Migrate and test end-to-end

- [ ] Port the three S0 examples, quickstart, custom parser, repository example,
  Studio and wheel smoke to their appropriate new entry points. Run S6 against
  S7 updates: A → index → B → correct A → reopen → retrieve → replay. Test failure
  between commits and an active old reader. Confirm withdrawn facts no longer
  influence subsequent ingestion or new agent answers.
- [ ] Update `PROJECT_SPEC.md`, active epics, API guides and outstanding issues.
  Publish an old-to-new call table, data compatibility boundaries and rollback
  guidance. Explicitly name consumers that keep advanced behavior. No unmanaged
  dependency on an API proposed for removal in S9.

## S9 — Retire superseded paths and verify the release

**Why / current:** adding a convenience facade without removing duplicate
orchestration and competing documentation increases maintenance. The target is
one taught construction path, one retrieval service and explicit advanced tools.

### A. Remove obsolete requirements and implementations

- [ ] Reconcile S0 inventory with S8 migrations. Remove superseded adapters,
  duplicate workflows, obsolete public exports and compatibility-only fixtures.
  Retain capability tests. Explain any remaining reference implementation and
  which measured need distinguishes it. No removal based on line count alone.
- [ ] Verify a clean install and a documented existing-store scenario. Publish
  breaking API, ID, schema, dependency and artifact version decisions in
  `CHANGELOG.md`. Refuse incompatible stores safely; no destructive upgrades.
- [ ] Replace default README paths with tested acquisition → query → contextual
  re-ingestion examples; preserve a distinct governed tutorial. Cross-check all
  tracker statuses and remove contradictory forward instructions in `AGENTS.md`.

### B. Demonstrate usefulness and close only with evidence

- [ ] Re-run S0 on comparable hardware and inputs. Report user steps, required
  imports, throughput, latency, memory, rebuild work, citation quality, retrieval
  recall, extraction/linking accuracy and tokens. Resolve regressions against S0
  budgets or record an explicit scope decision. Separate fake, recorded and live
  results. No live calls without consent and cost limits.
- [ ] Target ≤3 lines to open or load an ontology, ≤10 per basic ingestion or
  retrieval, ≤15 for configured extraction, ≤30 for a custom enricher, one option
  for context reuse and **zero required governance objects** in local examples.
  Count user code consistently, including required configuration.
- [ ] Run focused and full quality gates (`uv run python scripts/check.py`),
  offline notebooks, hybrid-extra and Studio regressions, installed-wheel examples
  and repository CI matrix. Link evidence for each child to #154. Document
  limitations and remaining issues before requesting parent closure.
