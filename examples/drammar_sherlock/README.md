# Drammar Narrative KG & Reasoning over *The Hound of the Baskervilles*

An offline, reproducible flagship example of **Synirmos 0.6.1** (zero direct
`gestaltdb` imports) that ingests Arthur Conan Doyle's complete 15-chapter novel
*The Hound of the Baskervilles* (1902, public domain, 360,867 bytes) into a
**single LMDB store**, maps its characters, plans, goals, beliefs, values,
clues, and story-world dates onto the **Drammar** narrative ontology, and runs
Synirmos's scoped reasoning and cited-retrieval engines with verbatim quote
proofs.

## What it demonstrates

1. **Full-novel ingestion with the simplified `0.6.1` facade** (`Synirmos.open`,
   `KnowledgeStore.ingest_document`, `TextParser`, `LangChainChunker`) over the
   SHA-256-pinned public-domain novel
   [`assets/hound_of_the_baskervilles.txt`](assets/hound_of_the_baskervilles.txt).
2. **Native Drammar narrative ontology** ([`drammar_ontology.py`](drammar_ontology.py)):
   22 Drammar classes, 30 object properties (including native
   `PropertyEntailment(transitive=True)` on `onto:precedes`,
   `PropertyEntailment(symmetric=True)` on `onto:in_conflict_with`,
   `PropertyEntailment(inverse_of="onto:intends_plan")` on
   `onto:is_intended_by`, and
   `PropertyChainDeclaration(steps=("onto:has_goal", "onto:motivates_plan"))` on
   `onto:intends_plan`), plus 3 typed `DatatypeProperty` attributes
   (`onto:chapter_number`, `onto:is_covert`, `onto:region`). Exported as a
   canonical Turtle + JSON policy-manifest pair (`drammar.ttl` +
   `drammar.policy.json`) and published via `kg.ontologies.publish()`.
3. **Versioned, pinned `RulePack`s** (`kg.publish_rule_pack`):
   - `drammar-narrative-rules-v1`: 7 positive Horn rules (hidden agent
     conflict, plan frustration, inheritance motive, prime suspect synthesis,
     OCC moral dilemma & distress appraisal for Beryl Stapleton, dramatic
     irony).
   - `drammar-alibi-rules-v1`: 2 spatio-temporal alibi rules comparing typed
     `onto:region` literals via `RuleComparison(operator="!=")`.
4. **Closed-world validation & durable review** (`KnowledgePublisher` via
   `kg.publisher()`), including explicit rejection of an invalid Drammar triple
   (`PhysicalClue --[has_goal]--> Goal`) as an `extraction-schema-violation`
   `CoverageGap`.
5. **Single-store bitemporal detective deduction** (`kg.merge_entities` +
   `Session.reasoning().evaluate(equality=EqualityPolicy())`):
   - **Chapter 12 (`info_horizon` = day 12)**: `"Jack Stapleton"` and
     `"Rodger Baskerville Line"` are not yet linked; the reasoner infers
     **zero** inheritance motives for Stapleton.
   - **Chapter 13 Portrait Revelation**: A reviewer persists an audited
     `ReviewedEqualityMerge` (`SameAs`) in the **same store** (never rewriting
     historical observations).
   - **Chapter 15 without `EqualityPolicy`**: Raw unmerged observations still
     yield **zero** motives.
   - **Chapter 15 with `EqualityPolicy`**: The exact same `RulePack` infers
     `inferred:has_inheritance_motive` and `inferred:prime_suspect_against` for
     Jack Stapleton against both Sir Charles and Sir Henry — with `ProofStep` /
     `ProofLeaf` traces and verbatim `QuoteCitation`s from Chapters 2, 3, 13,
     and 15.
6. **Graph-backed spatio-temporal alibi reasoning**
   (`Session.reasoning().evaluate_range(window=ValidInterval(Oct 1, Oct 6))`):
   - **At Chapter 5's `info_horizon`**: Barrymore's Chapter 5 telegram clears
     him of the Oct 3 Regent Street shadowing (`"Devonshire" != "London"`) on
     `[1889-10-03, 1889-10-04)` with verbatim Ch. 4 + Ch. 5 quotes; Stapleton's
     Chapter 15 flashback is not yet knowable.
   - **At Chapter 15's `info_horizon`**: The Chapter 15 Mexborough Private
     Hotel flashback (`valid_interval = [1889-10-02, 1889-10-05)`) becomes
     knowable and infers `inferred:present_for_event(Jack Stapleton, Regent
     Street Shadowing)` on `[1889-10-03, 1889-10-04)` with verbatim Ch. 4 +
     Ch. 15 quotes.
7. **Native epistemic dramatic irony** (`epistemic_world` / `holder_agent_id` +
   `kg.publish_world_accessibility` + `Session.reasoning().evaluate_epistemic`):
   - Dr. Watson `BELIEVES` Beryl is Stapleton's sister (`supported`, citing
     Ch. 7 `"introducing you to my sister"`), while shared world truth refutes
     it (`refuted`, citing Ch. 12 `"in reality his wife."`), and ordinary
     retrieval excludes both the belief and the refuted edge.
8. **Cross-chapter reviewed synthesis & inferred cited retrieval**
   (`kg.record_synthesis` + `session.retrieve(..., include_inferred=True)`):
   links Ch. 2 footprints and Ch. 13's portrait across chunks with per-span
   byte proofs, and retrieves cited passages with zero uncited records.
9. **Optional real-model CPU extraction** (`--gliner`): the library
   `GlinerExtractor` (local GLiNER 2.5, no API key) proposes over the same
   scene chunks through the identical `propose` → validate → review → publish
   → retrieve seam, under its own `resolution:gliner-cpu` provenance — see
   [Running with CPU-only GLiNER](#running-with-cpu-only-gliner).

## Files

| File | Purpose |
| --- | --- |
| [`drammar_ontology.py`](drammar_ontology.py) | Native 22-class / 33-property Drammar ontology + 2 versioned `RulePack`s |
| [`annotations.py`](annotations.py) | Curated verbatim Conan Doyle scene quotes, typed attributes, and 1889 story intervals |
| [`pipeline.py`](pipeline.py) | End-to-end single-store `0.6.1` walkthrough (`Synirmos.open()` → reasoning → retrieval) |
| [`viewer.py`](viewer.py) | Offline interactive HTML workbench (temporal scrubber, KG-Studio citation reader, 7 reasoning Q&As, tooltips) |
| [`tests/test_drammar_sherlock.py`](tests/test_drammar_sherlock.py) | Offline regression suite (including AST guard asserting zero `gestaltdb` imports and HTML payload checks) |
| [`DESIGN.md`](DESIGN.md) | Drammar modeling design and how `0.5.0`–`0.6.1` closed all 9 pre-0.5.0 gaps |

## Running

From the repository root:

```bash
uv run python examples/drammar_sherlock/pipeline.py
```

Generate and open the **interactive temporal KG & citation explorer** (standalone offline HTML — no Node server or CDN needed):

```bash
uv run python examples/drammar_sherlock/pipeline.py --html reports/drammar-sherlock-explorer.html
```

The interactive workbench lets you:
- **Scrub the Information Horizon** across 10 reading milestones (Ch. 2 → Ch. 15) and toggle **Reviewed `SameAs` (`EqualityPolicy`)**, **Inferred Edges**, and **Epistemic / Refuted Claims** live on the graph canvas (pan, zoom, drag nodes, click any node or edge).
- **Inspect KG-Studio-style byte citations**: clicking any entity, observed edge, inferred proof leaf, or Q&A citation jumps directly to the exact UTF-8 byte span in the **Novel Citation Reader** with inline highlights and a clickable chapter minimap.
- **Walk through 7 pre-computed Reasoning Q&A showcases** (bitemporal `SameAs` motive, graph-backed Oct 1889 `evaluate_range` alibis, `evaluate_epistemic` dramatic irony, OCC moral dilemma, causal plan frustration, transitive timeline, and cross-chapter synthesis + closed-world guard), each with a 1-click **"Inspect at Ch. N →"** button and `?` concept tooltips throughout.

Run the offline regression tests:

```bash
uv run pytest examples/drammar_sherlock/tests -q
```

> **Note:** The default extraction step is an offline, deterministic,
> byte-grounded fixture (`DrammarNarrativeExtractor`) implementing Synirmos's
> neutral `Extractor` port, so the walkthrough runs reproducibly without API
> keys or network access. That makes the flagship reasoning numbers stable;
> real-model proposals are opt-in below.

## Running with CPU-only GLiNER

The example can additionally run **real entity/relation proposals from a local
GLiNER 2.5 checkpoint, pinned to `device="cpu"`** (no API key, no GPU, no
accelerator probing). See [docs/EXTRACTION_GLINER.md](../../docs/EXTRACTION_GLINER.md)
for the full backend contract, model family and device policy.

```bash
uv sync --extra gliner        # adds gliner2[local] (pulls PyTorch)
uv run python examples/drammar_sherlock/pipeline.py --gliner
```

- `--gliner` appends the model pass **after** every deterministic demo (it can
  never change the fixture reasoning, merge, alibi, epistemic or retrieval
  assertions) and prints per-class/per-predicate counts, backend drops,
  validation gaps and a cited retrieval check.
- `--gliner-model` selects the checkpoint; the default is the 74M CPU pin
  `fastino/gliner2.5-small-v1` (use `fastino/gliner2.5-base-v1` for better
  English quality). Checkpoints download from Hugging Face on first load.
- The device is hard-pinned to `cpu`. To make sure no GPU is even visible to
  torch: `CUDA_VISIBLE_DEVICES="" uv run python examples/drammar_sherlock/pipeline.py --gliner`.
- GLiNER proposals flow through the same closed-world validation: only
  schema-admissible, byte-grounded candidates survive; every published proposal
  still carries an explicit `ReviewDecision`. Model output is reported as
  observed (counts/gaps) and is **not** asserted to reproduce the curated
  Drammar graph.
- Proposals are published under their own source instance
  `resolution:gliner-cpu` with a separate staging file (`staging/gliner_staging.jsonl`),
  so reviewed fixture claims and model proposals never mix.
- If you want the CPU-only PyTorch wheel instead of the default CUDA build,
  apply the `pytorch-cpu` index recipe in
  [docs/EXTRACTION_GLINER.md](../../docs/EXTRACTION_GLINER.md#installing).

Tests: the offline suite drives the same `--gliner` route with an injected
GLiNER-shaped stub backend (no torch or downloads, always runs), and an
opt-in `model`-marked test runs the real 74M checkpoint on CPU:

```bash
SYNIRMOS_MODEL_TESTS=1 CUDA_VISIBLE_DEVICES="" \
  uv run pytest examples/drammar_sherlock/tests -q -m model
```
