# D4 extraction boundary

**D4/#15 remains incomplete.** Neutral schema plus a deterministic test proposer
share APIs for standalone and repository-origin text. Empty, in-memory
and graph contexts are interchangeable for grounding; Person/Organization and
custom predicates are accepted only under a supplied schema. Run
`examples/onto_kg/notebooks/D4_extraction_profiles.ipynb` offline (no model,
agent, Git or network).

## Proposals, not publication

`DeterministicExtractor` is a **test fake**, not semantic extraction acceptance.
It implements the `Extractor` port without model calls,
canonical writes or approval. Subjects compose revision, byte span, decoded text
and visibility; the caller retains original bytes for verification. Mentions use
capitalized tokens with first-occurrence evidence; relations link the first two
mentions with the first domain/range-compatible predicate. Classes, predicates
and domain/range alternatives come from `ExtractionSchema`; mismatched schema
fingerprints fail. Capitalization/order do not establish that a quote supports
the proposed type/relation (including negation); the fake must not authorize
publication. All candidates are
`PROPOSED` with operation-bound local keys; reuse requires actually exposed IDs,
and evidence must lie within the subject with matching quotes. Limits truncate
deterministically; retries reuse operation identity with separate run lineage.

## Extension boundary

Schema v2 compilation and actual native logical compilation are described in
`ONTOLOGY_COMPILATION.md`. Staging/review workflows and
entity resolution stay in #5/#6 and D5; the agent prompt/tool factory stays in
#9. Source-verifying semantic validation, persistent review/publication and the
actual cited vertical remain required; fake results, matching quote bytes and
green scaffolding tests do not establish them. Real-model quality, full formats
and token accounting need concrete adapters, not silent options.
