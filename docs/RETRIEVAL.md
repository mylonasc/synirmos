# Same-pin ontology-driven reference retrieval

The small-corpus reference uses approved policy, persisted native compilation
bindings and source evidence. Run
`examples/onto_kg/notebooks/05_dynamic_retrieval.ipynb`. Its synthetic annotations
are explicitly human-curated; this is not extraction/model quality evidence or
the final public-document demo.

The optional [LanceDB sidecar and graph bridge](LLM_HYBRID_RAG.md) add hybrid
candidate ranking for approved pinned corpora, with hits resolved to graph
records and evidence. They do not replace this reference's policy traversal or
citation checks.

## Authority and composition

The trusted runtime selects an `OntologyContextProvider` and borrowed reader;
agents/caller data do not select providers, grants or releases. Use:

```python
retrieve(query, scope, reader=session.reader, ontology=provider,
         expected_release_id=mapper.release_id(version))
```

The provider selects policy; the API does not accept a `release=` override.
An optional expected qualified activation ID is a guard, never authorization. Scope must be the
borrowed reader's exact scope/pin and **approved-only**, granting the domain,
ontology and evidence sources/collections together. Missing ontology authority,
future/unapproved releases, changed pins or unexpected activation fail explicitly.

The neutral port/value live in `processing.ontology.context`, without storage
or native framework imports. `GraphOntologyContextProvider` is the concrete
runtime-configured adapter: it reads once through that borrowed reader, requires
COMPLETE output, verifies exact artifact/membership/activation and recomputes the
persisted native binding. It never opens another reader, changes scope or repairs
indexes. Model-supplied `ApprovedOntologyContext` objects are not authenticated
merely by constructing/deserializing them; host provider/reader selection remains
the trust boundary, as for `ScopeGrant`.

## One admitted context, not a false indexed-work guarantee

The provider returns the same complete context it verified. The bounded reference
does lexical matching/top-k, MENTIONS seeding and active contextualizing-predicate
traversal over that one admitted selection. It never ranks a continuation prefix
as complete or repeats whole-scope reads per hop. Hops/fanout bound traversal;
record/output-byte ceilings bound admitted corpus output. Native physical work
remains unknown and requested candidate/read-byte/RSS/deadline guarantees are
refused before session work. These limits do not certify physical work, model
tokens, RSS, latency or larger-corpus indexing. Scopes too large for complete
admission fail instead of returning incomplete recall as ordinary top-k.

Metrics include the whole admitted context's usage (including ontology/evidence),
with unknown counters preserved. Result metadata binds its scope/snapshot,
admitted-context fingerprint, activation and exact compilation artifact. This
is not a model exposure receipt; a host must account for what it actually sends.

## Citations, not entity IDs disguised as proof

Citations contain scoped approved evidence ID/native version, original source
span/content digest, quote and source instance. Citation assembly requires a
complete mapped span/quote with matching encoded length. It relies on the trusted
publication path to have verified the quote against captured bytes; it performs
no hidden source acquisition. The curated notebook/tests explicitly verify
returned quotes against original immutable bytes. Changing the ontology tag
changes traversal without changing retrieval code; reopening an old pin keeps
the previous traversal.

Selected records without usable evidence produce PARTIAL/gaps and explicit
`uncited_record_ids`; chunk/entity IDs are never substituted as citations.
Manually seeded records without evidence remain partial. Native entailment does
not approve a fact.

## Open work and evidence

**#7 remains open:** recall@k/context-precision/cost logging and indexed retrieval.
Model/index/snapshot/access/deletion strategy remains #4/#7/#29 acceptance, not a
waiver of correctness. Shared runtime budget recovery is #16; published-fact
retraction is #6. No SLO or semantic-retrieval quality is claimed here.

Tests: `tests/test_retrieval.py`, `tests/test_retrieval_policy.py`.
The approved extraction-to-citation vertical is exercised in
`tests/test_publication.py` and `tests/test_final_demo.py`.
