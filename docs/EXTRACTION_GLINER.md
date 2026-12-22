# GLiNER2.5 extraction backend

`synirmos.extraction.gliner.GlinerExtractor` implements the neutral
[`Extractor` interface](EXTRACTION_BOUNDARY.md) with a local, non-generative
model. It runs an
open-weight [GLiNER2.5](https://github.com/fastino-ai/GLiNER2) boundary
checkpoint locally: no external API, no prompt and no tool loop. One backend
call per non-abstained `propose`; validation, resolution and approval stay
downstream exactly as for every other implementer.

- Adapter module: `src/synirmos/extraction/gliner.py` (never imports torch at
  import time; the checkpoint backend is loaded lazily and injectable).
- Tests: `tests/test_gliner_extractor.py` (offline stub backend by default;
  real checkpoint opt-in, CPU-pinned).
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
4. **Confidence.** Backend confidences below `threshold` are dropped on
   entities, relation endpoints and the relation itself.
5. **Dedup and endpoints.** Repeated mentions of one surface form merge into a
   single candidate carrying every occurrence as its own evidence span.
   Relation endpoints bind to already-proposed candidates by exact character
   span, falling back only to a unique text match; otherwise the relation is
   dropped as dangling — endpoints are never invented. Relation evidence is
   the covering span between endpoints, capped at `max_relation_evidence_chars`.
6. **Long subjects.** Text above `long_above_chars` uses the checkpoint's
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
  torch or downloads.
- The real-checkpoint test is marked `model` and only runs with
  `SYNIRMOS_MODEL_TESTS=1`; it is pinned to `device="cpu"` with the 74M small
  checkpoint. On machines with busy or absent GPUs, also set
  `CUDA_VISIBLE_DEVICES=""`.
- Passing the model test shows the API integration and byte grounding work end
  to end on one sentence. It is **not** a benchmark of extraction quality on
  real corpora; no such claim is made here.

## Related

[Extraction boundary](EXTRACTION_BOUNDARY.md),
[contracts](EXTRACTION_CONTRACTS.md), [validation/staging](GUIDED_EXTRACTION.md),
[chat extractor example](../examples/onto_kg/notebooks/07_jere_to_kg.ipynb).
