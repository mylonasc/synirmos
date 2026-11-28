# Lexical layer and bounded embeddings

Slice 4 checkpoint (#4): chunk occurrences reuse D2 byte maps; co-located
`Chunk.embedding` (+`embedding_model`) properties round-trip through neutral
writes; deterministic hash embeddings and a bounded brute-force index provide
recall@k=1.0 on the fixture corpus with budget caps. ANN/large-corpus scale
remains future work behind the same ports. Run
`examples/onto_kg/notebooks/02_lexical_embeddings.ipynb` offline.

Text/embedding/evidence bytes are reported per batch; character limits are not
token limits and byte caps are not RSS/time guarantees.
