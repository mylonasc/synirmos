# Neutral extraction boundary

`synirmos.core.ports.extraction.Extractor` exposes
`propose(operation, *, run_id) -> ExtractionCandidates`. Standalone and
repository-origin text use the same subject/profile/context contracts.
The port supplies no canonical writer or approval authority.

## Composition

1. Compose a subject with `extraction.subjects.subject_for_span`: immutable
   revision, original-byte span, decoded text, visibility and optional chunk
   occurrence. The host retains and verifies original bytes/access.
2. Compile the approved ontology to `ExtractionSchema` and use
   `profile_for_schema` to bind schema/release plus task/model/prompt/tool/limits.
3. Deliver scoped context and retain exact exposure receipts. Empty, in-memory
   and graph-backed contexts are interchangeable at this boundary.
4. Run the proposer through `propose_and_validate`. It checks returned operation/
   run lineage and validates schema admissibility and original evidence bytes.
   Hosts must check approved schema/source/access before model dispatch; the
   runner is not authorization or a durable attempt/budget ledger.
5. Stage candidates/gaps for review; publication and resolution are separate.

Candidates have operation-local keys and `PROPOSED` status. Reuse is limited to
actually exposed canonical IDs; relations reference declared local endpoints and
retain full predicates/polarity. Evidence must lie inside the subject and match
original bytes. Retry identity excludes incidental run IDs. These structural
checks do not prove the claim is true.

## Implementations and limits

- **Deterministic fixture:** `extraction.fakes.CapitalizedMentionFake` is a
  deterministic test fixture. It assigns classes by mention order and chooses
  compatible relations; capitalization, a compatible predicate and matching quote
  bytes are not semantic grounding. Saved match coordinates preserve evidence
  offsets even with repeated/overlapping names, Unicode, BOM and CRLF.
- **Opt-in agent (#9):** `BasicJereProvider` implements the same port using
  LangChain `create_agent` and `StructuredTool`, supplied vocabulary and
  exposure-backed context. It mints no canonical IDs and folds no predicates. It
  is constructed explicitly; the default pipeline does not invoke it.
  `tests/test_jere_publication.py` and `examples/onto_kg/notebooks/07_jere_to_kg.ipynb`
  execute provider → validation → review → publication offline with a scripted
  model. This is integration fixture evidence, not real-model quality.
- **Model-free local checkpoint:** `extraction.gliner.GlinerExtractor` runs a
  local GLiNER2.5 boundary checkpoint (optional `gliner` extra) through the
  same port: one backend call per operation, closed-vocabulary label
  projection and byte-grounded spans. See
  [the GLiNER backend guide](EXTRACTION_GLINER.md) for device, budget and
  testing policy; offline evidence is
  `tests/test_gliner_extractor.py` and `notebooks/08_gliner_extractor.ipynb`.

The former `DeterministicExtractor` module/name is removed without aliases.
Use `extraction.subjects` for neutral subject composition. Extraction-schema v1
must be explicitly recompiled to v2; do not reinterpret persisted policy.

## Evidence and related guides

Tests: `tests/test_extraction.py`, `tests/test_extraction_seam.py`,
`tests/test_fake_evidence_offsets.py`, `tests/test_gliner_extractor.py` and
`tests/test_knowledge_contracts.py`.
Offline example: `examples/onto_kg/notebooks/D4_extraction_profiles.ipynb`.

See [contracts](EXTRACTION_CONTRACTS.md), [compilation](ONTOLOGY_COMPILATION.md),
[validation/staging](GUIDED_EXTRACTION.md) and [publication](RESOLUTION.md).
Live-model quality, agent evaluation and runtime wiring remain #9 work;
composed budget recovery remains #16.
