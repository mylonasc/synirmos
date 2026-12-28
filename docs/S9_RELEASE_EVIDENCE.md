# S9 Release Evidence: Before/After Baselines & Ergonomics

**Parent epic:** [#154](https://github.com/mylonasc/synirmos/issues/154) · **Stage S9:** [#164](https://github.com/mylonasc/synirmos/issues/164) · **Anti-bloat tracker:** [#177](https://github.com/mylonasc/synirmos/issues/177)

Reproduce offline (no network, no credentials, no live LLM calls):

```sh
uv run --extra rag python -m examples.onto_kg.measure_s9_comparison
uv run --extra rag pytest tests/test_workspace_governance_boundaries.py tests/test_entity_linking.py examples/onto_kg/tests/test_s0_migrated.py examples/onto_kg/tests/test_extraction_benchmark.py -q
```

All measurements below use **synthetic offline fixtures** (`HashEmbeddings(dimension=32)` and deterministic rule/fake extractors); **zero live provider calls** were executed.

## Environment

- **OS / Python:** Linux (`x86_64`), Python `3.11.14`
- **Core backends:** GestaltDB `0.18.1`, LanceDB `0.29.2`
- **Combined process peak RSS (both S0 + S9 suites):** `254,400 KiB` (~248 MiB)

## S0 baseline vs S9 `KnowledgeBase` measurements

| Operation | S0 baseline (`Synirmos.open`) | S9 migrated (`KnowledgeBase`) | Scope & delta notes |
| --- | --- | --- | --- |
| Repository workload | `0` graph commits (`6.5 ms`, Git diff only) | `3` commits / `77` versions, `9` reads / `21` records (`296.3 ms`) | S9 persists two-parent Git merge + Python AST + Markdown + semantic `REQUIRES` and runs 3 native Cypher queries (`Commit → Change → FileVersion → Class`). |
| Technical workload (Apollo/Hermes) | `7` commits / `20` versions, `6` reads / `40` records (`145.0 ms`, literal lexical only) | `9` commits / `53` versions, `17` reads / `82` records (`347.4 ms`, extraction + hybrid + SQL filter + inverse reasoning) | S9 extracts entities/relations, syncs LanceDB, pushes `project="Apollo"` into SQL prefilters, selects `Service` via superclass `Component`, infers `Keycloak SUPPORTS Gateway`, and keeps John/Jane Smith unmerged. |
| Growing workload (A → B → replace → replay) | `11` commits / `32` versions, `21` reads / `164` records (`268.6 ms`; **append only — old alias persisted**) | **`8` commits** / `51` versions, `33` reads / `156` records (`615.4 ms`; extraction + `context="hybrid"` linking + `replace_text` withdrawal + incremental sync + replay) | Fewer commits despite adding extraction, hybrid linking, and LanceDB sync; old `JSmith` alias is **absent** (`[]`) from current search and subsequent ingestion while preserved historically; unchanged replay embeds **`0` rows**. |
| Fresh LanceDB build | `1` read / `14` records, `2` embedded rows (`441.2 ms`; 2 chunks only) | `1` read / `53` records, `19` embedded rows (`56.5 ms`; chunks + entities + relations across Apollo + Hermes) | Full multi-channel projection across chunks, entities, and relations. |
| Unchanged repeat sync | `1` full read / `14` records, `0` embeds (`13.2 ms`) | **`0` graph reads, `0` records, `0` embeds** (`14.4 ms`) | S7 eliminates the repeated full graph read on unchanged sync. |
| 1-file incremental edit sync | Unavailable in S0 (required full rebuild) | `1` read / `59` records, **`1` embedded item**, **`19` reused vectors** (`66.3 ms`, `mode="incremental"`) | Adding one document re-embeds only the new item; unrelated vectors are copied directly. |
| Warm hybrid query (median of 5) | `19.9 ms`, `3` reads / `5` records, `6/6` recall@1, tokens N/A | `65.3 ms`, `4` reads / `25` records, `6/6` recall@1, **`6/6` inferred `SUPPORTS`**, **`0` Hermes leaks**, `289` est. tokens (budget `600`) | Scope note: S9 evaluates SQL prefilters, ontology subclass expansion, inverse reasoning, and token-budgeted citation assembly over 19 multi-project rows vs S0's 2-chunk Apollo-only fixture; hydrated records (`25`) remain strictly below full graph (`53`). |

## S9B ergonomics & zero-governance targets

| Target | Measured (ordinary examples) | Status |
| --- | --- | --- |
| ≤ 3 lines to open or load an ontology | `1–3` lines (`Ontology.from_dict(...)`, `Ontology.load(path)`, `Ontology.structural()`) | Met |
| ≤ 10 lines per basic ingestion or retrieval | `4–6` lines (`KnowledgeBase.open` + `ingest_text` / `retrieve`; `local_workspace.py`: 12 non-blank lines total incl. imports & tempdir) | Met |
| ≤ 15 lines for configured extraction | `4–8` lines (`Pipeline(extractor=..., context="hybrid")`) | Met |
| ≤ 30 lines for a custom enricher | `17` non-blank lines total ([custom_enrichment.py](../examples/onto_kg/custom_enrichment.py)) | Met |
| 1 option for context reuse | `context="hybrid"` (or `"graph"` / `"structural"` / `"none"`) on `Pipeline` | Met |
| **0 required governance objects** in local examples | **`0`** across all 8 ordinary examples (`simple_ontology`, `local_workspace`, `custom_enrichment`, `extract_pipeline`, `agent_context`, `context_ingestion`, `incremental_sync`, `s0_migrated`) | Met |

## Reference implementations retained & rationale

- **`synirmos.governance` (`facade.py`, `runtime/jobs.py`, `job_worker.py`, `extraction_jobs.py`, `staging/store.py`):** retained explicitly behind `synirmos.governance` for multi-user/hosted applications requiring write policies, durable staging/review decisions, approved publication, support amendments, reversible merges, and pause/recovery queues (used by `apps/kg-onto-studio-full` and `examples/drammar_sherlock`). Retired from top-level `synirmos` in S9.
- **`examples/onto_kg/reference_workloads.py` & `measure_reference.py`:** retained as the frozen S0 comparison baseline so future changes can still run `measure_s9_comparison.py`.
- **`synirmos.retrieval.retriever.retrieve` (no-index lexical reference):** retained as the explicit no-extra lexical path used by governed `Session.retrieve()` when LanceDB (`--extra rag`) is not installed.

## Known limitations & remaining scope

- Local `KnowledgeBase` is single-owner, single-writer on a trusted local filesystem; multi-user authorization and approval workflows belong in `synirmos.governance` (`Synirmos.open`).
- Ordinary `kb.cypher(...)` inspects stored native graph facts only; inferred edges require `kb.retrieve(..., reasoning=True)`.
- Live LLM/embedding latency and quality depend on external providers and are intentionally excluded from offline CI gates.
- Existing `apps/kg-onto-studio-full` and `examples/drammar_sherlock` remain governed consumers by design; `priority-api-simplifications` awaits explicit user approval before merging into `main`.
