# Lexical layer and bounded embeddings

Chunk occurrences reuse source byte maps. The document mapper writes chunk
text and evidence references, not vectors. For real indexing, use the
[hybrid vector graph store](LLM_HYBRID_RAG.md): a generation ID and item ID
link a result to LanceDB independently of the graph record. Earlier document
mapper embedding arguments were removed; existing stored history is unchanged.

The deterministic hash embedding and bounded brute-force index remain an
offline reference, not semantic-quality evidence. Fixture self-lookup has
recall@1=1.0. A partial admission is reported explicitly instead of pretending
its scores are whole-corpus top-k. See
`examples/onto_kg/notebooks/02_lexical_embeddings.ipynb` and
`tests/test_graph_hybrid.py` for the graph/LanceDB integration.
