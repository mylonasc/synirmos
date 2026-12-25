# Persist and query one structural observation

Run `uv run python -m examples.onto_kg.structural_graph`. The offline S0 Git
fixture and a captured Python blob produce separate comparison and syntax
batches. Their `File` identity matches, so a native Cypher pattern can traverse
from a commit to a changed file to the class and its docstring. No model,
publication journal, release, or user-created policy is needed.

```python
from synirmos import KnowledgeBase
from synirmos.parsing.python import enrich_python

with KnowledgeBase.open("./repo-graph") as kb:
    report = kb.ingest(captured_python, parser=enrich_python)
    rows = kb.cypher(
        "MATCH (f:File)-[:DEFINES]->(c:Class) WHERE f.path = $path RETURN c.name",
        params={"path": "src/auth/gateway.py"},
    ).records
```

Native sources provide `source_instance`, `revision_id` and `observed_at` when
calling a parser without a `CapturedDocument`. Pass the original observation
time, not retry time. An already parsed `Enrichment` can go straight to
`kb.ingest(batch, capture=...)` for original-byte passages, or
`kb.ingest(batch, observed_at=...)` for native evidence. No parser runs again.
Exact replay is idempotent; conflicting use of an observation identity fails.

- This first slice admits **one bounded observation** per transaction (default
  256 writes including evidence and ownership, at most 1 MiB native payload).
  A too-large observation is refused; select smaller observations upstream.
  Retained source references or diagnostic output do not imply full coverage.
- Byte provenance is checked against the original capture. A native table or
  cell retains its locator and rendered text separately; PDF byte offsets are
  not invented. Ordinary file and symbol metadata remains queryable.
- `cypher` delegates trusted local reads to the GestaltDB native snapshot path,
  rejects mutations and includes local proposed data. It is **not** authorization,
  ordinary agent context, or a Synirmos historical knowledge cutoff. Do not
  expose it as an unrestricted agent tool. Pinned scoped retrieval is separate.
- Ingestion adds an observation; it does not replace older source support.
  This API does not auto-approve anything. Ontology-aware extraction and larger
  streaming ingress remain in S3; as-of hybrid context is in S4–S7.

## Replace a local note explicitly

```python
with KnowledgeBase.open("./notes") as kb:
    first = kb.ingest_text("Ada uses the alias JSmith.", key="note").document
    report = kb.replace_text("Ada withdrew the alias.", key="note", replacing=first.revision_id)
    assert kb.document("note", at=first.observed_at) == first
```

Run `uv run python -m examples.onto_kg.replace_note`. Only the replacement text
appears in current local Cypher. The previous text and citations remain visible
at their historical cutoff. An independent key holding identical text keeps its
own chunks and evidence. The expected revision ID prevents a stale request
from overwriting a later edit. Replay succeeds if that exact replacement is
still current. The whole replacement must fit one native transaction; an
oversized or incompletely read revision is refused without retiring the old one.
This is limited to local plain text. It does not replace arbitrary parser
observations, change governed append semantics, revise semantic supports or
synchronize a hybrid index.
