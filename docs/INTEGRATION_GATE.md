# D6 integration gate (synthetic corpus)

Initial D6/#17 checkpoint: one synthetic corpus passes ontology-guided indexing,
resolution, replay and scoped retrieval with pinned horizons; repository examples
verify capability parity without old implementation support. No staged or future
knowledge leaks. Run `examples/onto_kg/notebooks/D6_integration.ipynb` (disposable
stores only). Small probes below characterize work; they do not certify capacity
or SLOs — report them, do not claim scale readiness.

Measured on the gate machine (values vary): 630+ tests pass, 94%+ coverage;
synthetic corpus writes produce a handful of native commits (1 per distinct
intent batch, 0 on exact replay); retrieval reports candidates/read_bytes;
compile_schema timing p50/p95 are sub-millisecond on the fixture. Backend scope
is LMDB-only; PyRex/LevelDB need re-conformance. Unmet: production SLOs,
ANN/vector scale, full worker/job versioning and public-corpus demonstration (#8).
