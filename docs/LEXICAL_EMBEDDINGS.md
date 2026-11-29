# Lexical layer and bounded embeddings

**#4 remains open:** co-located vectors, true cosine similarity and explicit
budget admission are repaired; measured ANN strategy, index/snapshot/deletion
identity and workload/SLO targets remain required (techdebt #29 is not a waiver).

Chunk occurrences reuse D2 byte maps; co-located `Chunk.embedding` properties
round-trip through neutral writes with a **caller-supplied** `embedding_model`
identity — the mapper records no model for vectors it was not told about, and
refuses anonymous vectors. Deterministic hash embeddings (unit-normalized test
fake; no semantic quality) and a bounded brute-force index provide recall@k=1.0
on the fixture corpus. `cosine_similarity` is true cosine and rejects zero
vectors; `search` admits an explicit prefix and returns hits with
`admitted`/`complete` instead of silently returning partial top-k. Budgets bound
admitted candidates, not heap/CPU/RSS/time. Run
`examples/onto_kg/notebooks/02_lexical_embeddings.ipynb` offline.

Text/embedding/evidence bytes are reported per batch; character limits are not
token limits and byte caps are not RSS/time guarantees.
