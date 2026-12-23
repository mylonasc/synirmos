# GLiNER2.5 extraction backend

`synirmos.extraction.gliner.GlinerExtractor` implements the neutral
[`Extractor` interface](EXTRACTION_BOUNDARY.md) with a local, non-generative
model. It runs an
open-weight [GLiNER2.5](https://github.com/fastino-ai/GLiNER2) boundary
checkpoint locally: no external API, no prompt and no tool loop. One backend
call per non-abstained `propose`; validation, resolution and approval stay
downstream exactly as for every other implementer. Its relation-first sibling,
`synirmos.extraction.gliner_relex.GlinerRelexExtractor`, is described in
[GLiNER-relex below](#gliner-relex-the-relation-first-sibling).

- Adapter module: `src/synirmos/extraction/gliner.py` (never imports torch at
  import time; the checkpoint backend is loaded lazily and injectable).
- Tests: `tests/test_gliner_extractor.py` and
  `tests/test_gliner_relex_extractor.py` (offline stub backends by default;
  real checkpoints opt-in, CPU-pinned).
- Multi-chunk benchmark:
  [examples/onto_kg/extraction_benchmark/README.md](../examples/onto_kg/extraction_benchmark/README.md)
  compares `lexical`, `gliner2.5-small-v1`, `gliner2.5-multi-v1`,
  `gliner-relex-base-v1.0` (across thresholds), and JERE (`strata-qwen`,
  `gpt-4.1`) on the 4-chapter Aurora field report with accuracy, latency, and
  pipeline loss diagnostics.
- Notebook: `examples/onto_kg/notebooks/08_gliner_extractor.ipynb` runs the
  real 74M checkpoint on CPU. In environments without the extra (the offline
  notebook gate), the cells detect the missing package and print installation
  guidance instead of simulating a model run.
- Flagship example: `uv run python examples/drammar_sherlock/pipeline.py` makes
  the CPU-pinned checkpoint the default extraction flow — proposing over 14
  scene chunks of the pinned Conan Doyle novel and publishing reviewed model
  claims under their own `resolution:gliner-cpu` source instance through the
  same validation seam; `--fixture` overrides with the deterministic
  hard-coded walkthrough that needs no model.

## Installing

```bash
uv sync --extra gliner        # adds gliner2[local] (pulls PyTorch)
```

The default environment does not install PyTorch. The `gliner` extra can
resolve a large CUDA-enabled PyTorch build on Linux. To select a CPU-only wheel,
configure a PyTorch CPU index and resolve the environment with that setting:

```toml
# pyproject.toml — only if you want the CPU-only torch build resolved
[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[tool.uv.sources]
torch = { index = "pytorch-cpu" }
```

(`uv sync` itself does not accept `--torch-backend`; that flag is uv-pip only.)

## Model family and default

All GLiNER2.5 checkpoints share the `AutoExtractor` API the adapter targets.

| Checkpoint | Parameters | Encoder | Notes |
| --- | --- | --- | --- |
| `fastino/gliner2.5-small-v1` | 74M | DeBERTa-v3-xsmall | fast CPU extraction; the test pin |
| `fastino/gliner2.5-base-v1` | 194M | DeBERTa-v3-base | English default |
| `fastino/gliner2.5-multi-v1` | 287M | mDeBERTa-v3-base | adapter default; multilingual |

`DEFAULT_MODEL_ID` is the multilingual checkpoint;
`CPU_TEST_MODEL_ID` pins the small one for CPU checks. Checkpoints are
downloaded from Hugging Face on first load unless already cached.
Apache-2.0 licensed; see the model cards.

## Device and quantization policy

- `device="cpu"` never touches an accelerator; `device="auto"` (the default)
  probes CUDA then MPS and falls back to CPU.
- `quantize=True` (fp16) is rejected unless the device is `cuda`/`auto`:
  it is the intended GPU deployment setting, not a CPU feature.
- `model_spec` fingerprints device, quantize, compile and word splitter, so a
  CPU-run cache key never silently matches a GPU run (and vice versa).

Automated model checks verify CPU execution, not GPU quality or performance.
Validate GPU placement, throughput, and confidence thresholds on the target
device before deployment; fp16 and batching can shift scores.

## Mapping rules (closed vocabulary, byte grounding)

1. **Vocabulary projection.** The caller's `ExtractionSchema` is the closed
   vocabulary. Ontology IDs become natural GLiNER labels
   (`onto:works_for` → `works_for`) through `derive_label`, with explicit
   `class_labels`/`predicate_labels` overrides. If two IDs project to the same
   label the constructor raises instead of guessing. Optional
   `label_descriptions` (classes) and `predicate_descriptions` (predicates)
   condition the checkpoint's open-vocabulary schema through gliner2's
   entity/relation descriptions; `gliner_for_release` supplies both
   automatically from the release's class and property definitions. This is
   soft inference guidance only — domain/range adjudication stays in
   closed-world validation, and gliner2 has no head/tail type constraints at
   inference.
2. **Closed output.** Any backend label outside the schema is dropped
   (`dropped_off_schema`), never mapped into the graph.
3. **Byte grounding.** GLiNER returns character offsets into the subject text.
   The adapter re-encodes prefixes through the subject's declared encoding, so
   evidence spans are exact **byte** spans of the captured original (Unicode
   verified). Items whose claimed text does not match their offsets, or whose
   offsets fall outside the text, are discarded as ungrounded.
4. **Decoupled confidence thresholds.** Backend confidences below `threshold`
   are dropped on entities; relations are gated by `relation_threshold` (falling
   back to `threshold` when omitted). For GLiNER2.5, the backend is queried at
   `min(threshold, relation_threshold)` so keeping entity precision high
   (`threshold=0.5`) while recovering lower-scoring relations
   (`relation_threshold=0.30`) does not introduce spurious entity spans.
5. **Dedup, span-overlap endpoints, sentence gating, and schema pre-filtering.**
   Repeated mentions of one surface form merge into a single candidate carrying
   every occurrence as its own evidence span. Relation endpoints bind to
   already-proposed candidates by exact character span, unique exact text match,
   unique containment overlap (e.g. `"the Aurora method"` covering
   `"Aurora method"`), or unique article-stripped casefolded text match;
   otherwise the relation is dropped as dangling — endpoints are never invented.
   Optional `max_sentence_distance` bounds endpoint sentence distance across
   co-occurring mentions (`dropped_distant_sentence`), and optional
   `enforce_schema_endpoints=True` pre-filters raw relations against the
   compiled `ExtractionSchema` domain/range rules (`dropped_schema_mismatch`).
   Relation evidence is the covering span between endpoints, capped at
   `max_relation_evidence_chars`.
6. **Ontology-grounded post-extraction correction (`synirmos.extraction.correction`).**
   Wrap any `Extractor` with `CorrectingExtractor(extractor, schema, policy=correction_policy_for_release(release), known_entities=...)`
   to deterministically align recurring entity classes to unambiguous approved
   KG priors, fold declared non-contextualizing inverses (e.g. `onto:employs` →
   `onto:works_for`) while preserving all verbatim evidence spans, and
   optionally repair reversed endpoints (`repair_reversed_endpoints=True`) or
   prune unrepairable pairs before closed-world validation.
7. **Long subjects.** Text above `long_above_chars` uses the checkpoint's
   `extract_long` chunking helper (overlapping windows, globally remapped
   offsets). Relations whose endpoints land in different chunks may be missed.
   This is bounded best-effort, not a whole-document guarantee.

## Abstention and budgets

`propose` performs zero backend calls and abstains (empty candidates, reason in
`extractor.report`) when the subject text is blank, the schema vocabulary is
empty, `max_model_calls < 1`, both candidate limits are zero, or the subject's
estimated tokens (≈4 characters/token, an estimate, never a hard model limit)
exceed `max_input_tokens`. Partial guessing is never a fallback. Entity and
relation limits truncate deterministically (sorted by class/key then offset),
and the shared `max_evidence_spans` budget is consumed in the same deterministic
order.

## Testing policy

- Default test runs are offline: a GLiNER-shaped stub backend pins the whole
  translation path (projection, byte mapping, dedup, budgets, specs) without
  torch or downloads; the relex tests add stub v1 models for the flat-payload
  translation and windowing.
- The real-checkpoint tests are marked `model` and only run with
  `SYNIRMOS_MODEL_TESTS=1`; they are pinned to `device="cpu"` with the 74M
  GLiNER2.5 small and 225M relex base checkpoints. On machines with busy or
  absent GPUs, also set `CUDA_VISIBLE_DEVICES=""`.
- Passing the model test shows the API integration and byte grounding work end
  to end on one sentence. It is **not** a benchmark of extraction quality on
  real corpora; no such claim is made here.

## GLiNER-relex: the relation-first sibling

`synirmos.extraction.gliner_relex.GlinerRelexExtractor` subclasses
`GlinerExtractor` and swaps only the checkpoint family and payload translation:
[Knowledgator GLiNER-relex](https://huggingface.co/collections/knowledgator/gliner-relex)
checkpoints score entity spans, entity-pair adjacency and relation types
**jointly** in one forward pass (paper:
[arXiv 2605.10108](https://arxiv.org/abs/2605.10108); evaluated on CoNLL04,
DocRED, FewRel and CrossRE). Mapping rules, grounding, budgets, abstention
and device policy are the parent's verbatim; profile identity stays distinct
(task spec `synirmos:extraction/gliner-relex`, model spec qualified by the
`gliner` v1 distribution version).

| Checkpoint | Parameters | Notes |
| --- | --- | --- |
| `knowledgator/gliner-relex-base-v1.0` | ~225M verified | adapter default; token-level spans (no 12-token cap), DeBERTa-v3-base, CPU-realistic |
| `knowledgator/gliner-relex-large-v1.0` | larger | same task shape; slower on CPU |
| `knowledgator/gliner-relex-multi-v1.0` | multilingual | same task shape |

Differences from the GLiNER2.5 adapter:

- Runs on the original `gliner` package (v1 API), installed via the separate
  `uv sync --extra gliner-relex` extra; the import stays lazy and both extras
  coexist.
- Relation labels are conditioned as **bare labels** — v1 has no
  relation-description head, so `predicate_descriptions` remain soft guidance
  recorded in the task fingerprint but are not sent to the model. Entity
  label descriptions are supported exactly as in gliner2.
- `relation_threshold` / `adjacency_threshold` gate the relation stages
  separately from entity typing; `None` reuses `threshold` (the v1 default).
- Long subjects are windowed by the adapter itself (`extract_long` with
  globally remapped spans), because the v1 processor silently truncates past
  the checkpoint's 1024-word window.
- `quantize=True` maps to v1 dynamic int8 (the parent's fp16-on-CUDA setting
  has no v1 equivalent).

Measured A/B on the flagship example's 14 scene chunks against the 42 curated
gold relations (CPU, identical name+definition conditioning; probe harness was
throwaway, findings reproducible via the model-gated tests):

| Model | threshold | raw relations | published | gold exact-pair hits |
| --- | --- | --- | --- | --- |
| `fastino/gliner2.5-small-v1` (74M) | 0.3 | 0 | 0 | 0 |
| `fastino/gliner2.5-small-v1` (74M) | 0.1 | 8 (conf ≤0.13) | 2 | 0 |
| `knowledgator/gliner-relex-base-v1.0` | 0.3 | 25 (conf 0.31–0.59) | 8 | 0 |
| `knowledgator/gliner-relex-base-v1.0` | 0.1 | 815 | 102 | 0 |

relex activates the whole schema vocabulary — at 0.1 it fires `siblingOf` at
0.59–0.68 on the real sibling pair plus `protects`, `deceives`, `boundTo`,
`hasGoal`, `motivatesPlan`, ... which the 74M GLiNER2.5 pin never emits.
Gold exact-pair recall stays 0 for **both** models for endpoint-identity
reasons no span model can fix: 31/42 gold endpoints are curated abstract
names that exist as no surface text, and concrete pairs ground the correct
relation onto alias/coreferent spans (e.g. `locatedAt 'black-bearded spy' →
'Hall'` for Barrymore→Hall). Relation capability is no longer the binding
constraint; span selection and mention resolution are — that is the
JERE/LLM and resolution layer's job, not a bigger span model's.

## Related

[Extraction boundary](EXTRACTION_BOUNDARY.md),
[contracts](EXTRACTION_CONTRACTS.md), [validation/staging](GUIDED_EXTRACTION.md),
[chat extractor example](../examples/onto_kg/notebooks/07_jere_to_kg.ipynb).
