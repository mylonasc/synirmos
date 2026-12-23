# Multi-Chunk Extraction Strategy Benchmark (Aurora Field Report)

This benchmark evaluates Synirmos's extraction strategies end-to-end on the
multi-chapter **Aurora field report** (4 Markdown chapters) through the full
neutral pipeline:

```text
Immutable Markdown capture → LangChain section-aligned chunking (4 chapters)
→ Extractor → Ontology schema & UTF-8 byte-span validation
→ Pipeline Entity Linking (ExactName + FuzzyName) → GestaltDB publication
```

The goal is to measure **both computational efficiency and extraction accuracy**
(entity precision/recall/F1, relation precision/recall/F1, cross-chapter entity
linking, and validation/adapter losses) to guide refinements across GLiNER2.5,
GLiNER-Relex, and LLM-backed JERE pipelines.

## Ground-Truth Corpus

- **Document:** 4-chapter Markdown report (`Aurora field report (4 chapters)`),
  chunked deterministically into 4 chapters by `# Chapter N` headings.
- **Ontology (`v1`):**
  - 4 classes: `onto:person`, `onto:organization`, `onto:method`, `onto:dataset`
  - 7 properties: `onto:works_for` (inverse `onto:employs`), `onto:develops`,
    `onto:validates`, `onto:publishes`, `onto:uses_dataset`,
    `onto:collaborates_with`
- **Gold Targets:**
  - **18 chapter-level entity mentions** resolving to **7 unique canonical
    individuals** across all 4 chapters (`Ada Vale`, `Mira Chen`, `Leon Ortiz`,
    `North Observatory`, `Coastal Institute`, `Aurora method`,
    `Harbor Signal Archive`) — requiring **11 cross-chapter entity links**.
  - **12 directed relation claims** (4 in Ch1, 3 in Ch2, 3 in Ch3, 2 in Ch4).
- **Scoring:** Case-insensitive surface normalization stripping leading English
  articles (`"the Aurora method"` → `"aurora method"`), exact class match for
  entities, and exact `(subject, predicate_id, object)` match for relations.
  `Extract (s)` measures total end-to-end 4-chapter runtime (extraction +
  validation + entity linking + publication); `ms/ch` is pure extractor call
  latency per chapter.

## Benchmark Results

Measured on Linux x86_64 CPU (`CUDA_VISIBLE_DEVICES=""`) for local models, local
OpenAI-compatible **Strata** (`qwen3.8-flash-next-iq3_s`) and **OpenAI**
(`gpt-4.1`) for JERE (no Ollama):

| Strategy | Model / Config | Mode | Load (s) | Extract (s) | ms/ch | Tool Steps | Ent P / R / F1 | Rel P / R / F1 | Graph (Ent / Sup) | Linked | Gaps |
| --- | --- | --- | ---: | ---: | ---: | ---: | :---: | :---: | :---: | ---: | ---: |
| `lexical` | `CapitalizedMentionFake` (heuristic) | progressive | 0.00 | 0.89 | 2 | — | 0.00 / 0.00 / **0.00** | 0.00 / 0.00 / **0.00** | 34/7 · 4/12 | 15 | 0 |
| `gliner-small` | `fastino/gliner2.5-small-v1` (`t=0.5`, default) | progressive | 3.82 | 0.67 | 68 | — | 1.00 / 1.00 / **1.00** | 1.00 / 0.42 / **0.59** | 7/7 · 5/12 | 11 | 0 |
| `gliner-small-t03` | `fastino/gliner2.5-small-v1` (`t=0.3`) | progressive | 0.93 | 0.66 | 50 | — | 0.90 / 1.00 / **0.95** | 1.00 / 0.75 / **0.86** | 9/7 · 9/12 | 11 | 0 |
| `gliner-multi` | `fastino/gliner2.5-multi-v1` (`t=0.5`, default) | progressive | 4.22 | 1.31 | 172 | — | 1.00 / 1.00 / **1.00** | 0.83 / 0.83 / **0.83** | 7/7 · 12/12 | 11 | 0 |
| `gliner-multi-t03` | `fastino/gliner2.5-multi-v1` (`t=0.3`) | progressive | 3.88 | 1.05 | 142 | — | 1.00 / 1.00 / **1.00** | 0.67 / 1.00 / **0.80** | 7/7 · 18/12 | 11 | 0 |
| `gliner-relex` | `knowledgator/gliner-relex-base-v1.0` (`t=0.3`, default) | progressive | 1.39 | 0.92 | 74 | — | 0.95 / 1.00 / **0.97** | 0.35 / 1.00 / **0.52** | 8/7 · 34/12 | 11 | 10 |
| `gliner-relex-t02` | `knowledgator/gliner-relex-base-v1.0` (`t=0.2, rel=0.2`) | progressive | 1.31 | 0.92 | 71 | — | 0.95 / 1.00 / **0.97** | 0.33 / 1.00 / **0.50** | 8/7 · 36/12 | 11 | 12 |
| `gliner-relex-t065` | `knowledgator/gliner-relex-base-v1.0` (`t=0.5, rel=0.65, adj=0.55`) | progressive | 4.18 | 1.03 | 90 | — | 0.95 / 1.00 / **0.97** | 0.50 / 0.92 / **0.65** | 8/7 · 22/12 | 11 | 4 |
| `gliner-relex-t08` | `knowledgator/gliner-relex-base-v1.0` (`t=0.5, rel=0.80, adj=0.70`) | progressive | 1.47 | 0.84 | 78 | — | 0.95 / 1.00 / **0.97** | 0.56 / 0.75 / **0.64** | 8/7 · 16/12 | 11 | 1 |
| `jere-strata` | JERE · `qwen3.8-flash-next-iq3_s` (Strata) | progressive | 0.00 | 53.42 | 13,175 | 24 | 1.00 / 1.00 / **1.00** | 1.00 / 1.00 / **1.00** | 7/7 · 12/12 | 11 | 0 |
| `jere-strata-isolated` | JERE · `qwen3.8-flash-next-iq3_s` (Strata) | isolated | 0.00 | 22.98 | 5,719 | 0 | 0.94 / 0.94 / **0.94** | 0.92 / 0.92 / **0.92** | — | 0 | 0 |
| `jere-gpt41` | JERE · `gpt-4.1` (OpenAI) | progressive | 0.00 | 14.48 | 3,500 | 0 | 1.00 / 1.00 / **1.00** | 1.00 / 1.00 / **1.00** | 7/7 · 12/12 | 11 | 0 |
| `jere-gpt41-isolated` | JERE · `gpt-4.1` (OpenAI) | isolated | 0.00 | 15.70 | 3,902 | 0 | 1.00 / 0.78 / **0.88** | 1.00 / 0.75 / **0.86** | — | 0 | 0 |

*(Note: `isolated` rows stage without publishing between chapters, so `Graph` and `Linked` are omitted; their P/R/F1 scores measure raw admitted chapter candidates.)*

### Post-Refinement Results (#127 & #128)

After landing Pillar 1 (**#127**: decoupled `relation_threshold`, deterministic
span-containment/article-stripped `_endpoint()` matching, co-occurring-span
`max_sentence_distance` & `enforce_schema_endpoints`, and ontology-grounded
post-extraction `CorrectingExtractor`) and Pillar 2 (**#128**: JERE `v4`
inline progressive KG working-set prompt injection, `enable_graph_tools`
toggle, reused-entity auto-hydration, and `allow_repeated_entity_quotes`
multi-occurrence verbatim grounding):

| Strategy | Model / Config | Mode | Load (s) | Extract (s) | ms/ch | Tool Steps | Ent P / R / F1 | Rel P / R / F1 | Graph (Ent / Sup) | Linked | Gaps |
| --- | --- | --- | ---: | ---: | ---: | ---: | :---: | :---: | :---: | ---: | ---: |
| `gliner-small-refined` | `fastino/gliner2.5-small-v1` (`t=0.5, rel=0.30, sent<=1, schema+corr`) | progressive | 3.95 | 0.80 | 66 | — | 1.00 / 1.00 / **1.00** | 1.00 / 0.83 / **0.91** | 7/7 · 10/12 | 11 | 0 |
| `gliner-multi-refined` | `fastino/gliner2.5-multi-v1` (`t=0.5, rel=0.45, sent<=1, schema+corr`) | progressive | 2.87 | 1.07 | 152 | — | 1.00 / 1.00 / **1.00** | 0.71 / 0.83 / **0.77** | 7/7 · 14/12 | 11 | 0 |
| `gliner-relex-refined` | `knowledgator/gliner-relex-base-v1.0` (`t=0.5, rel=0.65, adj=0.55, sent<=1, schema+corr`) | progressive | 1.65 | 0.90 | 82 | — | 0.95 / 1.00 / **0.97** | 0.56 / 0.75 / **0.64** | 8/7 · 16/12 | 11 | 0 |
| `gliner-relex-strict` | `knowledgator/gliner-relex-base-v1.0` (`t=0.5, rel=0.65, adj=0.55, sent=0, schema+corr`) | progressive | 1.36 | 0.67 | 71 | — | 0.95 / 1.00 / **0.97** | 0.78 / 0.58 / **0.67** | 8/7 · 9/12 | 11 | 0 |
| `jere-strata-inline` | JERE v4 · `qwen3.8-flash-next-iq3_s` (Strata) | inline+tools | 0.00 | 42.46 | 10,420 | 2 | 1.00 / 1.00 / **1.00** | 1.00 / 1.00 / **1.00** | 7/7 · 12/12 | 11 | 0 |
| `jere-strata-notools` | JERE v4 · `qwen3.8-flash-next-iq3_s` (Strata) | inline+notools | 0.00 | 29.94 | 7,382 | 0 | 1.00 / 1.00 / **1.00** | 1.00 / 1.00 / **1.00** | 7/7 · 12/12 | 11 | 0 |
| `jere-gpt41-inline` | JERE v4 · `gpt-4.1` (OpenAI) | inline+tools | 0.00 | 11.57 | 2,785 | 0 | 1.00 / 1.00 / **1.00** | 1.00 / 1.00 / **1.00** | 7/7 · 12/12 | 11 | 0 |
| `jere-gpt41-notools` | JERE v4 · `gpt-4.1` (OpenAI) | inline+notools | 0.00 | 15.59 | 3,811 | 0 | 1.00 / 0.72 / **0.84** | 1.00 / 0.75 / **0.86** | 7/7 · 9/12 | 6 | 0 |
| `jere-gpt41-isolated` | JERE v4 · `gpt-4.1` (OpenAI) | isolated | 0.00 | 9.52 | 2,356 | 0 | 1.00 / 1.00 / **1.00** | 1.00 / 1.00 / **1.00** | — | 0 | 0 |

**Measured Before → After Highlights:**
- **`gliner-small`:** Relation F1 jumped **`0.59 → 0.91` (`+0.32`)** with **1.00 Entity F1**, **1.00 Relation Precision**, **`0` gaps**, and **`0` dropped dangling endpoints** at **`66 ms/ch`** CPU — outperforming `gliner2.5-multi-v1` (`0.83`) at `2.3×` faster inference.
- **`gliner-relex`:** Relation Precision rose **`0.35 → 0.78`** (`gliner-relex-strict`, `2.2×` gain) and schema validation gaps dropped **`10 → 0`** while `CorrectingExtractor` automatically folded declared `onto:employs` inverses into canonical `onto:works_for`.
- **`jere-strata`:** Tool calls dropped **`24 → 2`** (`12×` reduction) in `inline+tools` (`53.42s → 42.46s`, **1.00 / 1.00 F1**), and disabling graph tools (`jere-strata-notools`) reached **1.00 / 1.00 F1** in **`29.94s`** (**`1.78×` speedup**, `0` tool calls, `0` gaps).
- **`jere-gpt41`:** Progressive `inline+tools` cut runtime **`14.48s → 11.57s`** (`-20%`, **1.00 / 1.00 F1**), and `jere-gpt41-isolated` jumped **`0.88/0.86 → 1.00/1.00`** in **`9.52s`** (`-39%`) with the Ch2 multi-occurrence abstention eliminated. *(Note: `jere-gpt41-notools` had 1 Ch3 abstention caused by a 1-character typo when copying a 64-char SHA-256 `entity:...` ID — pointing to short session-scoped reuse handles as a clean follow-up under #126.)*

## Diagnostic Findings — Why Entities & Relations Are Missed (or Over-Fired)

### 1. GLiNER2.5 (`GlinerExtractor`): Coupled Entity/Relation Threshold & Dangling Endpoints

- **Severe relation under-recall at default `threshold=0.5` on `small-v1`:**
  `fastino/gliner2.5-small-v1` achieves **1.00 Entity F1** in `68 ms/ch`, but
  only **0.42 Relation Recall** (`5/12` — missing all 3 `works_for` claims in
  Ch1, both `publishes` claims, and both `validates` claims). Relation scores
  sit in `0.30–0.49` while entity scores sit in `0.70–0.99`, yet
  `GlinerExtractor` currently applies a single coupled `threshold` to both.
- **Lowering `threshold` to `0.3` trades entity precision for relation recall:**
  `gliner-small-t03` jumps relation recall from **42% → 75%** (`Rel F1: 0.59 →
  0.86`), but introduces spurious entity spans (`Field team` as `onto:method`,
  `foggy coast` as `onto:dataset`).
- **Dangling relation endpoints (`dropped_dangling`):** `gliner-multi` achieves
  **1.00 Entity F1 / 0.83 Relation F1** at `t=0.5` (`172 ms/ch`) and **1.00
  Relation Recall** at `t=0.3`, but loses **2–3 relations** in
  `GlinerExtractor._endpoint()` when the relation head/tail span offsets do not
  match an entity span verbatim (e.g., `"the Aurora method"` vs `"Aurora method"`).

### 2. GLiNER-Relex (`GlinerRelexExtractor`): Cross-Sentence Over-Firing & Schema Leakage

- **100% recall, but severe false-positive explosion at default `t=0.3`:**
  `knowledgator/gliner-relex-base-v1.0` runs at **`74 ms/ch`** on CPU and hits
  **100% Entity Recall** and **100% Relation Recall**, but only **0.35 Relation
  Precision** (`34` admitted relations + `10` `extraction-schema-violation`
  validation gaps).
- **Root causes observed in Chapters 1, 3, and 4:**
  1. **Whole-chapter Cartesian pairing across unrelated sentences:** Relex
     scores every entity pair in the entire chunk, emitting cross-sentence
     hallucinations such as `Ada Vale --works_for--> Coastal Institute` (Ch1:
     Ada is in sentence 1, Coastal Institute is in sentence 2) and
     `Leon Ortiz --works_for--> Coastal Institute` (Ch3). On single-topic Ch2,
     `gliner-relex-t065` scored **4/4 entities, 3/3 relations, 0 false
     positives (`1.00 F1`)**.
  2. **Threshold defaults are too low for Relex's relation head:** Raising
     `threshold=0.5, relation_threshold=0.65, adjacency_threshold=0.55` lifts
     Relation F1 from **0.52 → 0.65** (`0.92` recall) and cuts schema gaps from
     `10 → 4` with negligible runtime overhead (`90 ms/ch`).
  3. **No schema domain/range pre-filtering and generic noun false positive:**
     Relex emits `partners` as `onto:person` in Ch4 and fires inverse/near-synonym
     predicates (`employs`, `develops` when text says `validates`) and
     domain/range violations that Synirmos's downstream validator must reject.

### 3. JERE with `gpt-4.1` (OpenAI): Perfect Progressive F1, Fragile Bare-Name Grounding

- **Progressive mode (`jere-gpt41`):** **1.00 Entity F1 / 1.00 Relation F1**,
  `7/7` canonical entities, `12/12` supports, `11/11` linked, `0` tool steps,
  `0` gaps in **14.48s total (`3.5 s/ch`)**.
- **Isolated mode failure (`jere-gpt41-isolated`, Ch2):** Whole-chapter
  abstention (`0/4` entities, `0/3` relations) caused by:
  ```text
  candidate 'e2' evidence is not grounded: evidence quote is ambiguous in the subject text
  ```
  In Ch2, `"Aurora method"` appears 3 times verbatim. When `gpt-4.1` quoted bare
  `"Aurora method"` as the entity quote, JERE's strict single-match substring
  check rejected the entire chapter instead of recording all verbatim spans or
  disambiguating via the referencing relation quote.

### 4. JERE with `strata-qwen` (`qwen3.8-flash-next-iq3_s`): Perfect Progressive F1, High Tool-Loop Overhead

- **Progressive mode (`jere-strata`):** **1.00 Entity F1 / 1.00 Relation F1**,
  `7/7` canonical entities, `12/12` supports, `11/11` linked, `0` gaps.
- **Latency bottleneck (53.42s vs. 22.98s isolated — 2.3× slowdown):**
  When graph lookup tools are enabled in progressive mode, `strata-qwen` burned
  **24 sequential tool calls** (`0` in Ch1, `6` in Ch2, `8` in Ch3, `10` in Ch4,
  hitting `max_tool_steps=10`) calling `search_entities` one entity at a time.
  By contrast, `gpt-4.1` used **0 tool calls** and relied on Synirmos's local
  deterministic `CompositeEntityLinker` to link all 11 cross-chapter mentions
  in `<1 ms`. In isolated mode, `strata-qwen` ran in `22.98s` (`5.7 s/ch`) with
  only one minor surface mismatch (`"Aurora"` vs `"Aurora method"` in Ch4).

## Recommended Pipeline Refinements (Prioritized)

1. **Decouple `entity_threshold` and `relation_threshold` in `GlinerExtractor`**
   (`src/synirmos/extraction/gliner.py`): Allow keeping entity precision at
   `t=0.5` while admitting relation candidates down to `rel_t=0.3` — eliminating
   the false-positive penalty on `gliner2.5-small-v1` while unlocking its
   `+33%` relation recall gain at `~55 ms/ch` CPU.
2. **Relax span-overlap matching in `GlinerExtractor._endpoint()`:**
   Allow deterministic overlap/article-stripped matching (`"the Aurora method"`
   ↔ `"Aurora method"`) when a relation endpoint falls strictly inside/covers a
   single entity span, recovering the `2–3` relations currently lost as
   `dropped_dangling`.
3. **Add sentence-windowing & ontology domain/range gating to `GlinerRelexExtractor`**
   (`src/synirmos/extraction/gliner_relex.py`):
   - Raise default Relex relation/adjacency thresholds (`threshold=0.5`,
     `relation_threshold=0.65`, `adjacency_threshold=0.55`).
   - Optionally restrict relation pairing to entities within `max_sentence_distance`
     (e.g., same sentence or adjacent sentences) and pre-filter candidate pairs
     against the compiled schema's `(domains, ranges)` before emitting.
4. **Fix ambiguous multi-occurrence entity quotes in `JereExtractor`**
   (`src/synirmos/processing/agentic/jere_extractor.py`): When a verbatim entity
   quote occurs multiple times in a chunk (e.g., `"Aurora method"` × 3 in Ch2),
   either attach all verbatim occurrences (bounded by `max_evidence_spans`) or
   disambiguate using referencing relation quotes instead of abstaining the
   entire chapter.
5. **Inline compact known-entity context (no tool round-trips) for local JERE models:**
   Supply a read-only compact list of known `(name, class_id, entity_id)` rows in
   the prompt (or rely on the local `EntityLinker` pipeline without exposing
   interactive graph tools by default) so models like `strata-qwen` retain
   **1.00/1.00 F1** at **`~2.3×` lower latency (~23s vs 53s)**.
6. **Hybrid two-stage extraction (Fast GLiNER → Selective LLM Repair):**
   Run `gliner2.5-multi-v1` (`~150 ms/ch`) as a fast first pass, escalating to
   JERE (`strata-qwen` or `gpt-4.1`) only for chapters with low relation
   confidence, ambiguous entity links, or schema validation gaps.

## Reproducing the Benchmark

Run from the repository root:

```bash
# Offline & local CPU models (lexical, GLiNER2.5 small/multi, GLiNER-Relex):
CUDA_VISIBLE_DEVICES="" uv run --extra gliner --extra gliner-relex \
  python examples/onto_kg/extraction_benchmark/benchmark.py \
  --strategies lexical,gliner-small,gliner-small-t03,gliner-multi,gliner-multi-t03,gliner-relex,gliner-relex-t02,gliner-relex-t065,gliner-relex-t08

# Live LLM JERE strategies (Strata Qwen + OpenAI gpt-4.1):
CUDA_VISIBLE_DEVICES="" uv run --extra openai \
  python examples/onto_kg/extraction_benchmark/benchmark.py \
  --strategies jere-strata,jere-strata-isolated,jere-gpt41,jere-gpt41-isolated \
  --strata-url http://10.8.0.6:8080/v1 \
  --strata-model qwen3.8-flash-next-iq3_s \
  --openai-model gpt-4.1 \
  --json-out /tmp/aurora_benchmark.json

# Refined Pillar 1 & 2 strategies (#127 & #128):
CUDA_VISIBLE_DEVICES="" uv run --extra gliner --extra gliner-relex \
  python examples/onto_kg/extraction_benchmark/benchmark.py \
  --strategies gliner-small-refined,gliner-multi-refined,gliner-relex-refined,gliner-relex-strict

CUDA_VISIBLE_DEVICES="" uv run --extra openai \
  python examples/onto_kg/extraction_benchmark/benchmark.py \
  --strategies jere-strata-inline,jere-strata-notools,jere-gpt41-inline,jere-gpt41-notools,jere-gpt41-isolated \
  --studio-catalog apps/kg-onto-studio-full/.workspace/catalog.sqlite3 \
  --openai-model gpt-4.1
```

Pass `--studio-catalog apps/kg-onto-studio-full/.workspace/catalog.sqlite3` to
reuse a Strata provider profile and API key already saved in KG Onto Studio
Full without exporting credentials on the command line.
