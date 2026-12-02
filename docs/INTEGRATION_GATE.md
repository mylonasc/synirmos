# Synthetic integration and release-readiness gate

The synthetic gate composes ontology-guided indexing, qualified resolution,
idempotent replay and scoped cited retrieval. It checks staged/proposed/future
exclusion, repository capability parity, installed-wheel imports and notebook
execution. It is not the [final public-document demonstration](FINAL_DEMO.md)
or a real-model quality evaluation.

## Run the evidence

```bash
uv run pytest tests/test_integration.py -q
uv run pytest examples/onto_kg/tests -q
uv run python scripts/check.py
```

`examples/onto_kg/notebooks/D6_integration.ipynb` executes synthetic indexing,
resolution, exact replay and cited retrieval on a disposable store.
Notebook 05 covers policy-tag change and old-pin replay; notebook 06 covers
the public CC0 vertical. Native/scoped backend verification is **LMDB-only**;
other backends require conformance and workload measurements.

## Acceptance (#17)

Verify that indexed and lexical retrieval compose with synthetic indexing,
resolution, and idempotent publication replay. Require positive controls for
scoped retrieval, exclusion of proposed and future knowledge, and citations
that trace to original evidence or explicit gaps when evidence is unavailable.
Verify repository regressions, notebooks, and installed-wheel imports.

Shared crash recovery is deferred to #16 under technical debt #73. Performance
testing is separate (#71); output limits are not physical-work guarantees.
