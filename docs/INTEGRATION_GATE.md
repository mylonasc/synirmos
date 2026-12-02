# Synthetic integration and release-readiness gate

The synthetic gate composes ontology-guided indexing, qualified resolution,
idempotent replay and scoped cited retrieval. It checks staged/proposed/future
exclusion, repository capability parity, installed-wheel imports and notebook
execution. It is not the [final public-document demonstration](FINAL_DEMO.md)
or a real-model quality evaluation.

## Run the evidence

```bash
uv run --locked --extra rag pytest tests/test_integration.py -q
uv run --locked --extra rag --extra openai --extra ollama python scripts/check.py
```

`examples/onto_kg/notebooks/D6_integration.ipynb` executes synthetic indexing,
resolution, exact replay and cited retrieval on a disposable store.
Notebook 05 covers policy-tag change and old-pin replay; notebook 06 covers
the public CC0 vertical. Native/scoped backend verification is **LMDB-only**;
other backends require conformance and workload measurements.

## Functional evidence (#17)

The integration tests run both lexical and indexed retrieval against a native
graph. One case exercises resolution and exact replay, and verifies an explicit
gap when records lack evidence. A second starts from a reviewed, published
claim and checks its citation against the original source bytes. Two stored
passages match the same query but must be excluded: one is proposed and the
other was not yet known at the selected horizon. A control read verifies that
both exist in the same commit prefix. A separate pending claim exists only in
staging. The full gate also runs repository regressions, notebooks, and an
installed-wheel import check. The gate passes 1,047 library tests (one skipped,
93.19% coverage), 22 ontology example and notebook tests, and 7 TensorFlow
example tests. No API, storage-format, or configuration change is introduced,
so existing stores and callers need no migration.

Shared crash recovery is deferred to #16 under technical debt #73. Performance
testing is separate (#71); output limits are not physical-work guarantees.
