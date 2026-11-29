# Guided extraction and staging

Slice 5 minimal checkpoint (#5): `compile_schema` output becomes the closed
vocabulary for any `Extractor` port implementer via the neutral seam in
`extraction/profiles.py`: `allowlist_for_schema` derives the exact flat
proposer allow-list (classes/predicates verbatim; domain/range alternatives
stay downstream), `profile_for_schema` binds the schema fingerprint plus the
ontology release into the operation profile, and `propose_and_validate` runs
any proposer — deterministic `CapitalizedMentionFake` today, JERE provider
tomorrow — through the same validation boundary. Entity/relation
domain/range are validated before proposing, and violations/out-of-ontology
claims are never proposed. Conforming `PROPOSED` candidates plus explicit gaps persist to a
file-backed v2 `StagingStore` with operation/payload identity (run lineage merged, never duplicated), bounded paging, record-integrity checks and durable approve/reject/retract reviews; nothing auto-publishes to the graph. Run
`examples/onto_kg/notebooks/03_guided_extraction.ipynb` offline (no model,
agent, Git or network).

## Guarantees kept

Byte-verified evidence within the subject, retry-stable operation identity, bounded limits, ontology-release binding and rejected-never-written behavior are enforced by construction. `validate_proposal` rechecks schema admissibility and exact evidence bytes at the trust boundary; violations become explicit gaps, byte mismatches fail closed. Staging is Observe/Suggest: Guarded/Policy modes
are parsed but refuse to auto-publish. Entity resolution, physical merges,
vector signals and approval UX remain later slices (#6, #7, #9).
