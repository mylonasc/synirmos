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

## Open acceptance (#17)

Current timings/commit counts are small-fixture characterization, not SLOs.
Complete the workload matrix from
[decoupling section 8](epics/EPIC_DECOUPLING.md#8-slice-acceptance):

- Cold/warm reads, total commits and versions/entity.
- Degree skew, source/collection/approval selectivity and concurrent writes.
- Batch sizes, text/vector/evidence bytes and long-lived snapshot retention.
- p50/p95/p99, throughput, candidates/KV work, RSS and disk/index size.
- Rebuild/recovery cost and retrieval quality against declared workload targets.

Record unknown measurements and unmet targets explicitly. Output/serialization
caps do not establish hard work, RSS or latency bounds. #17 depends on #16 shared
runtime recovery and #7 retrieval acceptance; do not close it from green notebook
execution alone. ANN/index strategy remains #4/#7/#29.
