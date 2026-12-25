# Persist and query one structural observation

Run `uv run python -m examples.onto_kg.structural_graph` or
`uv run python -m examples.onto_kg.multilang_repository`. Structural parsers emit
a **version-addressed code and document graph** using one language- and
source-agnostic contract: every file capture computes its canonical 40-hex Git
blob OID and emits `FileVersion(path, blob_oid) -[:OF_FILE]-> File(path)`.
Git comparisons, Python AST, TypeScript/JavaScript, and Markdown all land on the
exact same `FileVersion`, so native Cypher can traverse from a commit to the exact
file version modified by that commit without leaking stale symbols across edits or
branches. No model, publication journal, release, or user-created policy is needed.

```python
from synirmos import KnowledgeBase, Ontology
from synirmos.parsing.python import enrich_python

with KnowledgeBase.open("./repo-graph", ontology=Ontology.structural()) as kb:
    report = kb.ingest(captured_python, parser=enrich_python)
    rows = kb.cypher(
        "MATCH (v:FileVersion)-[:OF_FILE]->(f:File) "
        "MATCH (v)-[:DEFINES]->(c:Class) WHERE f.path = $path RETURN c.name, c.language",
        params={"path": "src/auth/gateway.py"},
    ).records
```

For multi-language repositories, use `ParserRegistry` (pre-registered with Python,
TypeScript, JavaScript, and Markdown; extensible via `registry.register(LanguageEnricher(...))`)
with bounded `kb.ingest_many(captures, registry=..., max_observations=...)`. Each
matched document commits atomically as its own observation, reusing unchanged
`FileVersion` nodes via support unioning. Custom parsers may also pass an explicit
`key=` qualifier to `out.relate(...)` when multiple edges between the same endpoints
carry distinct metadata (for example aliased `IMPORTS`), and may emit either native
names (`"FileVersion"`, `"DEFINES"`) or canonical ontology IDs (`"onto:file_version"`,
`"onto:defines"`).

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
  Every native row keeps its approval status in `prov_visibility`; this local
  workspace writes only `PROPOSED`, so candidate and eligible views differ by
  visibility, not by a second graph. Governance-aware selection belongs to the
  scoped readers, never to a raw Cypher handle.
- Ingestion adds an observation; a fact another observation already recorded
  keeps one current row whose distinct supports accumulate (see below). This
  API does not auto-approve anything. Ontology-aware extraction and larger
  streaming ingress remain in S3; as-of hybrid context is in S4–S7.

## Bind parser and ontology provenance

```python
with KnowledgeBase.open("./repo-graph", ontology=ontology) as kb:
    kb.ingest(captured_python, parser=enrich_python)
    observation = kb.observation(
        captured_python.revision.document.key.source_instance,
        captured_python.revision.revision_id,
        at=captured_python.revision.timing.observed_at,
    )
```

See `uv run python -m examples.onto_kg.observation_binding`. Built-in adapters
describe their configuration without another parser call. A caller can supply
`parser_artifact=` for a custom parser or wrapper; unknown identity is recorded
as absent, not guessed. Observation and definition are written atomically. An
existing definition is reused when visible at the observation's cutoff,
including when another observation used it. A late-arriving earlier observation
can add an earlier version of the same definition without redating other facts.

The ontology is optional and binds new structural ingests only. It is not an
activation, approval, new stored-data interpretation, or instruction to reject
structural labels outside the schema. `kb.observation` uses one local pinned view
and resolves the exact definition used, not the workspace's current default.
`at` sets both visibility times; this is not as-of hybrid search. Exact ingest
replay requires the recorded parser and ontology identities. A changed identity
under the same observation key conflicts even if the output is identical; use
a distinct observation for a new configuration. No rewrite of old data is
implied. Older observations lacking either binding remain inspectable. Replaying
a pre-binding batch can use that same batch; reparsing it with a built-in that
now emits provenance is not an exact replay.

## Share supports and withdraw one observation

Run `uv run python -m examples.onto_kg.share_supports`.

```python
with KnowledgeBase.open("./repo-graph") as kb:
    first = kb.ingest("a", parser=enrich_paths, source_instance="repo",
                      revision_id="rev1", observed_at=when)
    second = kb.ingest("b", parser=enrich_paths, source_instance="repo",
                       revision_id="rev2", observed_at=later)
    assert second.supports.supported > 0  # rows reused, not duplicated
    report = kb.withdraw_observation("repo", "rev1")
    assert kb.observation("repo", "rev1") is None
```

Each ingested fact keeps one logical row. Re-observing the same payload adds
the new observation's evidence to the existing row's supports instead of
writing a duplicate; the accumulation is recorded as an unreviewed correction
of the current version. An identical replay of an observation writes nothing
new and reports its supports as already recorded. A different payload under
the same identity stays a competing version, so as-of reads still show what
each observation said. `StructureReport.supports` distinguishes `new`,
`supported` and `recorded` rows.

Support merges are stamped at the moment the workspace learns them, never at
an earlier `observed_at`: an as-of view shows only the supports known then,
and a backdated observation cannot leak its supports into an earlier read.
Withdrawal works the same way. `kb.withdraw_observation` retires that
observation's evidence nodes and its observation record, reinforces with the
remaining supports every fact another observation still supports, and retracts
only the facts left without any support. reads pinned before the withdrawal still see the earlier supports. An unknown or
already-withdrawn observation returns `None`, and both future withdrawals and
backdated withdrawals earlier than any active recorded support are refused.
Nothing outside that observation's supports is rewritten.

Relation identity no longer includes the observation: one
`(source, predicate, target)` (plus optional `Relation.key` qualifier when
distinct metadata edges coexist between the same endpoints) keeps one logical
edge across observations.
This is the `enrichment-v2` mapping (`implementation_version="2"`,
`identity_version="enrichment-v2"`). Workspaces written with the earlier
mapping keep their observation-scoped edges as readable history, but a
re-ingest under v2 creates the shared edge identity instead; the old edges
retire when their last support is withdrawn. No destructive conversion of
existing data is performed.

## Extract semantic facts with `Pipeline`

Run `uv run python -m examples.onto_kg.extract_pipeline`.

```python
from synirmos import KnowledgeBase, Ontology, Pipeline

ontology = Ontology.compose(
    Ontology.structural(),
    Ontology.from_dict({
        "entities": ["Person", "Organization", "Service"],
        "relations": {
            "WORKS_FOR": {"domain": "Person", "range": "Organization"},
            "DEPENDS_ON": {"domain": "Service", "range": "Service"},
        },
    }),
)
with KnowledgeBase.open("./knowledge", ontology=ontology) as kb:
    report = kb.ingest(
        captured_python,
        parser=enrich_python,
        pipeline=Pipeline(extractor=extractor, context="structural", on_schema_error="report"),
    )
```

- `Pipeline.extractor` accepts either any existing Synirmos `Extractor` port
  (`CapitalizedMentionFake`, `GlinerExtractor`, `GlinerRelexExtractor`,
  `JereExtractor`) or a plain callable `fn(passage, schema, context=None)`.
  The standalone `synirmos.extraction.simple.extract(...)` adapter generates
  profiles, subjects and limits internally with no database or host ceremony.
- Structural parsers run once; semantic extraction consumes the already-emitted
  passages and attaches validated `PROPOSED` entities/relations (`origin="extracted"`)
  plus `owner -[:MENTIONS]-> entity` links in the same atomic graph write.
  Distinct observations supporting the same semantic fact union their supports
  and follow `kb.withdraw_observation(...)` identically to structural facts.
- Byte grounding and structural integrity are mandatory and always fail closed
  (`ContentMismatchError` / `ValueError`). Native-rendered passages keep
  `source_span=None` (`text_origin="parser-rendered"`) and are never verified as
  original binary bytes. `on_schema_error="report"` drops schema violations into
  `report.diagnostics` / `report.rejected`; `on_schema_error="strict"` refuses
  the commit before writing anything. `context="graph"` and `context="hybrid"`
  fail explicitly until S6 prior-context reuse ships.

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
