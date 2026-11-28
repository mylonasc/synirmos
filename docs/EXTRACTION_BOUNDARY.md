# D4 extraction boundary

Initial D4/#15 checkpoint: neutral schema plus deterministic grounded proposals
with identical APIs for standalone and repository-origin text. Empty, in-memory
and graph contexts are interchangeable for grounding; Person/Organization and
custom predicates are accepted only under a supplied schema. Run
`examples/onto_kg/notebooks/D4_extraction_profiles.ipynb` offline (no model,
agent, Git or network).

## Proposals, not publication

`DeterministicExtractor` implements the `Extractor` port without model calls,
canonical writes or approval. Subjects compose revision, byte span, decoded text
and visibility; the caller retains original bytes for verification. Mentions use
capitalized tokens with first-occurrence evidence; relations link the first two
mentions with the first domain/range-compatible predicate. Classes, predicates
and domain/range alternatives come from `ExtractionSchema`; mismatched schema
fingerprints fail, and unsupported claims are never proposed. All candidates are
`PROPOSED` with operation-bound local keys; reuse requires actually exposed IDs,
and evidence must lie within the subject with matching quotes. Limits truncate
deterministically; retries reuse operation identity with separate run lineage.

## Extension boundary

Schema compilation from an ontology release, staging/review workflows and
entity resolution stay in #5/#6 and D5; the agent prompt/tool factory stays in
#9. This slice proves grounding, cache identity, budget accounting and rejected-
never-written behavior for the PoC corpus. Real-model quality, full formats and
token accounting need concrete adapters, not silent options.
