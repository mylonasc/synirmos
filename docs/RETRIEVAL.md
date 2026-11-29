# Same-pin ontology-driven reference retrieval

**#7 is not a finished production retriever or the full reviewed vertical.** The
small-corpus reference now exercises actual approved policy, persisted native
compilation bindings and source evidence in
`examples/onto_kg/notebooks/05_dynamic_retrieval.ipynb`. Its synthetic annotations
are explicitly human-curated; this is not extraction/model quality evidence or
the final public-document demo.

## Authority and composition (breaking API)

The trusted runtime selects an `OntologyContextProvider` and borrowed reader;
agents/caller data do not select providers, grants or releases. Use:

```python
retrieve(query, scope, reader=session.reader, ontology=provider,
         expected_release_id=mapper.release_id(version))
```

`release=` is removed, not accepted as policy authority. An optional expected
qualified activation ID is a guard, never authorization. Scope must be the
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
Older manually seeded scaffolds are now explicitly partial rather than passing
a fabricated cited-answer assertion. Native entailment does not approve a fact.

**Still required:** validated extraction and durable review, conservative
canonical resolution, distinct assertion supports/polarity and reversible
publication, recovered shared runtime budgets, genuine competency answers and
the final public-document vertical. Embedding/search and large-corpus behavior
remain active #4/#7 acceptance; optional ANN/scale work is tracked in #29, not a
waiver of correctness. No SLO or semantic-retrieval quality is claimed here.
