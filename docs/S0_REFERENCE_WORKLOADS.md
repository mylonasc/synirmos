# S0: what works before changing the API?

[Stage S0](EPIC_PRIORITY_ARCH_SIMPLIFICATION.md#s0--establish-reference-workloads-and-measure-current-friction)
· [#155](https://github.com/mylonasc/synirmos/issues/155) · slices A and B

Run from a checkout. The [example](../examples/onto_kg/reference_workloads.py)
uses temporary Git objects and GestaltDB stores, synthetic text and explicit
fixture grants. No network, user repository, model, index or secret is needed.

```sh
uv run python -m examples.onto_kg.reference_workloads
uv run pytest examples/onto_kg/tests/test_reference_workloads.py -q -rx
```

Keep these inputs stable as the implementation changes. The target answers below
are hand-labeled oracles, **not** extracted facts fed back to the system. The
initial runner measures Git capture and scoped lexical retrieval. No inference,
entity linking or hybrid quality score can be deduced from those operations.

## Repository: what changed relative to each parent?

Four commits, fixed timestamps, one merge. Relative to the rename branch the
merge deletes `docs/legacy.md`; relative to the delete branch it renames
`src/auth/login.py` to `src/auth/gateway.py`. Use the actual parent SHA in each
change ID. The S0 baseline got both diffs right but mislabeled the second one
`first-parent` ([evidence](https://github.com/mylonasc/synirmos/issues/157#issuecomment-8046530418)).
S2 now reports `other-parent` and promotes the expected failure to a regression test.

S2/S3 target: follow `merge → HAS_CHANGE → rename → new file → DEFINES → Gateway`.
The folder path is `src → auth → gateway.py`. The docstring explicitly says
“Gateway depends on Keycloak.” The Markdown guide independently supports that
relationship. An unchanged blob moved between paths is not new semantic text.
A deletion has no new file. S0 used Python's AST only as an oracle. The S2B/C
regression now also calls the real `enrich_python` and `enrich_git_changes`
adapters, verifies the change links to the same `File` ID as the AST batch,
and checks the class owns the exact docstring literal. The [S3 example](STRUCTURAL_GRAPH.md)
persists both batches and queries the change-to-class path using native Cypher.

## Technical corpus: which project supplied this answer?

Three documents, two projects. Query `Gateway Keycloak` with top-k 1. The
two-project query returns the conflicting Hermes guide. The Apollo-only query
must return one complete citation from Apollo's guide, with no Hermes content.
Both checks pass using `Session.retrieve()`. This is literal substring search;
the broad result is a competing first hit, not a measurement of BM25 relevance.

S4/S5 target: repeat with indexed retrieval. `GW` is an alias for `Gateway`,
a `Service` and therefore a `Component`. The Apollo guide supports
`Gateway requires Keycloak`. Under its inverse declaration, `Keycloak supports
Gateway` should be reported as inferred with the same permitted evidence.
John Smith maintains GW and Jane Smith maintains the scheduler. A surname alone
does not justify merging their identities. No Hermes premise may contribute to
an Apollo-only inference or citation.

## Growing corpus: can an old alias keep influencing new answers?

| Observation day | Input / check | Expected answer |
| --- | --- | --- |
| 0 | A: maintainers note and a day-5 observation valid since day 0 | `JSmith` supported; `FutureOnly` hidden |
| 1 | Reopen, add B: “Smith introduced the gateway.” and a second owner of identical future text | Only the day-1 occurrence visible; John is a candidate, not a proven identity |
| 2 | Reopen, submit corrected maintainers text with same key, replay | Stable new revision ID; old alias absent from current context after replacement |
| 1 revisited | Read historical state after replay | Original alias citation still available |

The current facade preserves the distinct occurrences, observation horizon,
historical answer and replayed revision ID. **Appending changed text is insufficient
to withdraw the old citation.** Both texts remain searchable. Do not treat
`ingest_document` as a replacement operation. S3 must specify explicit replacement
semantics; S6/S7 must verify the old alias disappears from current feedback and
search after replacement, without erasing history or independent support
([evidence](https://github.com/mylonasc/synirmos/issues/158#issuecomment-8046530437)).

S3 splits the append oracle from the replacement oracle: governed append keeps
both observations, while the [local replacement example](STRUCTURAL_GRAPH.md#replace-a-local-note-explicitly)
retires the superseded lexical evidence from current reads. Scoped regressions
cover pinned historical reads and independent owners. Governed support and
indexed context are separate acceptance checks; the S0 run still measures append.

## Initial observations for S0B

Run `uv run --extra rag pytest examples/onto_kg/tests/test_native_baselines.py -q`.
Two probes pass. The parameterized Cypher pattern selects a stored `REQUIRES`
edge. Mapping its IDs to a fact in the compiled ontology yields the inverse in
the Datalog result; a separate service also receives its superclass type. Plain
Cypher does not gain a `SUPPORTS` edge from evaluating that program. S5 must
request inference explicitly. LanceDB's typed project prefilter selects Apollo
at k=1 in both FTS and vector search despite Hermes winning both unrestricted
queries. These tests establish backend behavior, not Synirmos pushdown or ANN.

Python 3.11.14, GestaltDB 0.18.1, Synirmos library revision `9051be9`.
There are 15 direct Synirmos imports across the fixture. Each technical or
growing read reopens the store; writes explicitly construct approval, policy,
validity and observation fields. The growing run performs four write sessions
and seven reads, including historical checks.

| Whole fixture | First invocation (ms) | Median of next five (ms) |
| --- | ---: | ---: |
| Git | 2.16 | 1.27 |
| Technical | 173.37 | 95.10 |
| Growing | 264.83 | 263.75 |

One local run with concurrent checks, fresh temporary directory per invocation,
same interpreter throughout. Time each call to `repository`, `technical`, then
`growing` with `time.perf_counter()` including setup and handle closure but
excluding imports, printing and directory cleanup. These are exploratory timings,
not cold-cache numbers or performance gates.

## S0B: repeatable work and quality gates

```sh
uv run --extra rag python -m examples.onto_kg.measure_reference
uv run --extra rag pytest examples/onto_kg/tests/test_native_baselines.py tests/test_entity_linking.py examples/onto_kg/tests/test_extraction_benchmark.py -q
```

The [measurement harness](../examples/onto_kg/measure_reference.py) observes real
`TemporalEngine.commit_versions` and `GestaltScopedReader.read` calls in one
process. Use it only on these temporary fixtures. Counts include repeated logical
records, not physical KV reads or distinct IDs. Commits count temporal API calls,
not separate current-view mutations. The indexed trial seeds a **fresh** copy of
the technical corpus outside its timers, uses the two visible Apollo passages
and a deterministic 32-dimensional hash fake, and reuses a single pinned session.
No remote models or inference calls are included in the measurement harness.

| Operation | Commit calls / versions | Scoped reads / returned records | Embeddings | Example ms |
| --- | ---: | ---: | --- | ---: |
| Technical, including both lexical reads | 7 / 20 | 6 / 40 | 0 | 130.84 |
| Growing, all writes and queries | 11 / 32 | 21 / 164 | 0 | 259.19 |
| New Lance generation | 0 / 0 | 1 / 14 | 2 rows | 425.99 |
| Same generation build | 0 / 0 | 1 / 14 | 0 | 12.81 |
| First hybrid question | 0 / 0 | 3 / 5 | 1 query | 16.99 |
| Each repeated question (median of five) | 0 / 0 | 3 / 5 | 0 | 11.75 |

Linux, Python 3.11.14, GestaltDB 0.18.1, LanceDB 0.29.2. Process high-water RSS
222,884 KiB including imports, startup and all trials. No filesystem cache flush;
first invocation is session-cold, not guaranteed disk-cold. Observe timing and RSS
on matched machines only. [Read path measurements](READ_PATH_PERFORMANCE.md)
and #71 cover larger workloads. No production latency or scale claim.

**Regression budgets** for these inputs, before changing the API:

- Zero unauthorized or future hits. Technical query recall@1 = 1/1 with the exact
  Apollo quote on all six invocations (one question, **not** six independent
  relevance judgments). The quote has 12 whitespace-delimited words. The hash
  model has no tokenizer or prompt; model tokens are unavailable. S4 must report
  a tokenizer or estimate and check the caller's budget including citations.
- Two embedding inputs for a fresh two-row index, zero on unchanged replay,
  one query embedding per repeated-question session. Fewer graph records returned
  per indexed query than a full build. Monitor the absolute baseline of five;
  investigate >5 on the same graph. S7 should eliminate the repeated full read.
- On the same shape investigate >7 or >11 temporal commit calls respectively.
  Rebaseline only with explicit evidence when adding deterministic facts changes
  the graph. Timing and RSS are observations; compare three isolated runs before
  investigating a median increase above 25%. Never gate CI on wall clock.
- `tests/test_entity_linking.py`: the three expected exact-ID outcomes including
  one reviewed alias yield 3 TP / 0 FP / 0 FN (precision and recall 1.0); the
  ambiguous homonym must abstain. The existing four-chapter Aurora **gold fake**
  has relation precision/recall 1.0, 12 published supports, 11 linked mentions and
  zero validation gaps. Require these controlled outcomes. No model quality or
  surname resolution accuracy can be inferred for the new corpus from these tests.

## Consumer migration inventory

The user currently supplies key, title, body, source instance, write policy and
revision timing to `ingest_document`, plus explicit approval for this demonstration.
Reading requires the release, access and read point. Indexed retrieval separately
requires an indexer, scope, ledger, generation, candidates and ontology provider.
S1–S5 move these choices into the workspace where safe. S8 verifies the following
consumers before S9 deletes any superseded entry point.

| Consumer | Decision and next check |
| --- | --- |
| `examples/onto_kg/simplified_lifecycle.py`, `00_quickstart.ipynb` | Move review details to a governed tutorial; teach the ordinary local flow first (S1/S3). |
| `custom_parser.ipynb`, `examples/tf_gnns`, repository scripts | Keep explicit capture; migrate structure to shared enrichment and graph paths (S2/S3). |
| `indexed_retrieval.py`, `document_hybrid_search.py`, `11_inferred_retrieval.ipynb` | Consolidate public retrieval, retain scored/cited parity and explicit inference; retire redundant orchestration after S4/S5. |
| Aurora benchmark and JERE examples | Keep independent and graph-assisted comparisons; migrate linking context to S6. |
| Studio `kg_onto_studio_full/indexed.py` and `jobs.py`, `queued_passage.py`, `job_worker_lifecycle.py` | Keep trusted scope; adopt S7 consistency. Move dispatch, durable review and recovery behind application imports (S8). |
| `examples/drammar_sherlock/pipeline.py` | Preserve specialist reasoning examples through opt-in APIs, outside ordinary acquisition (S8). |
| `scripts/characterize_gestaltdb.py`, `scripts/check_package.py` | Keep backend probes; add workspace and parser smoke outside checkout before retiring old imports (S9). |

S0 introduces no store format or public API change. Later stages must rerun the
same workloads and identify intentional changes in graph shape or visibility.
