# INV-04 — Versioned artifact format and content identity

**Status:** complete (specification). **Task:** S0-04 / INV-04.
**Related:** INV-02, INV-05, Stage 1/3.

This specification defines the identities an ontology release must expose, what
each hash covers, and how lifecycle/compiler metadata is bound. It describes the
current v3 behavior honestly and proposes the target format. It does **not**
change the artifact in Stage 0.

## Current identities (v3)

| Identity | Computed by | Covers | Does **not** cover |
| --- | --- | --- | --- |
| `OntologyRelease.fingerprint` | `registry.release` / `_expected_fingerprint` | `version`, active classes, active properties (canonical JSON, sorted) | `created_at`, `created_by`, `supersedes`, original source bytes |
| `release_artifact_fingerprint` | `json_fingerprint(release.model_dump(mode="json"))` in `CompilationBinding` | the full release value including lifecycle fields | source document/bundle bytes |
| artifact record fingerprint | `_record_fingerprint(artifact)` = `json_fingerprint(... exclude intent, version_id)` | persisted `OntologyArtifact` payload (release + members manifest + compilation) | external files |
| member record fingerprint | `_record_fingerprint(member)` | exact class/property/edge payload | other records |
| activation identity | `contract_id("ontology-release-v3", source_instance, version)` | source-qualified version | content |
| native revision | GestaltDB `CompiledOntology.revision_id` | compiled axiom set (structural) | application metadata |
| extraction schema fingerprint | `ExtractionSchema.fingerprint` | closed vocabulary + constraints | release lifecycle |

Canonical JSON: sorted keys, `ensure_ascii=True`, no NaN/infinity, compact
separators (`core/contracts.py::canonical_json`). Digests are SHA-256.

## Gaps identified

1. **No source-byte identity.** The original RDF/TOML/JSON bytes are not hashed
   separately from the semantic projection. Reformatting a file changes the
   bytes but not the release fingerprint, and there is no way to prove which
   exact source produced a release.
2. **No bundle identity.** The document + application policy + compiler config
   are not hashed as one reviewed unit.
3. **Lifecycle fields are outside the semantic fingerprint.** Changing
   `created_by` yields the same `release.fingerprint` but a different
   `release_artifact_fingerprint`; this is intentional but under-documented.
4. **No RDF canonicalization.** If RDF becomes canonical, blank nodes require
   RDFC-1.0 or must be forbidden.
5. **Version IRI vs internal release identity is undefined.** `onto:` IDs and
   `version` strings are not yet bound to ontology IRIs.
6. **Original artifact durability is not specified.** v3 stores the release
   payload inside the artifact, but not the exact original source file.

## Target format (proposed)

A **release bundle** is the reviewed unit:

```text
ontology-release.bundle/
  manifest.json          # format version, identities, hashes, compiler binding
  ontology.ttl           # canonical semantic document (RDF)
  policy.json            # lifecycle + extraction-only + contextualizing policy
  source/                # optional exact original bytes (or a durable reference)
```

### Three hashes, three scopes

| Hash | Name | Covers | Use |
| --- | --- | --- | --- |
| `source_sha256` | source identity | exact original bytes (UTF-8, byte-for-byte) | audit/reproducibility; may be a reference |
| `semantic_sha256` | semantic identity | canonical RDF dataset after RDFC-1.0 (or a documented deterministic serialization) | equivalence of meaning; release fingerprint |
| `bundle_sha256` | bundle identity | `manifest.json` + `ontology.ttl` + `policy.json` (manifest excluded from its own hash or stored as a detached digest) | whole reviewed unit; publication idempotence |

Rules:

- Never infer `semantic_sha256` from a substring or re-serialization without a
  canonicalization step.
- `bundle_sha256` must change if policy, compiler profile or document changes.
- `release.fingerprint` may remain the semantic identity for compatibility;
  add the other two as explicit fields rather than overloading one hash.
- Record `format` (e.g. `synirmos-ontology-bundle-v1`) and reject unknown
  formats.

### Manifest fields (minimum)

```json
{
  "format": "synirmos-ontology-bundle-v1",
  "version": "v1",
  "created_at": "2026-11-30T00:00:00Z",
  "created_by": "reviewer:...",
  "supersedes": null,
  "source_sha256": "sha256:...",
  "semantic_sha256": "sha256:...",
  "bundle_sha256": "sha256:...",
  "rdf": {"format": "turtle", "canonicalization": "RDFC-1.0"},
  "compilation": {
    "extraction_schema_fingerprint": "sha256:...",
    "native_profile": "gestalt-core-v1",
    "native_revision": "sha256:...",
    "mapping": {"implementation": "...", "implementation_version": "...", "config_fingerprint": "sha256:..."}
  },
  "extraction_only_constraints": ["domains:onto:mentions", "ranges:onto:mentions"]
}
```

Lifecycle metadata lives in the manifest/policy, **not** as ad-hoc RDF triples,
so third-party RDF round-trips cannot silently drop it.

## Blank-node policy

- Preferred: **forbid blank nodes** in Synirmos-authored releases; named IRIs are
  stable and hashable.
- If imported ontologies need blank nodes (e.g. `owl:unionOf` collections),
  canonicalize with **W3C RDFC-1.0** and record the canonicalizer version.
- Test: two semantically equal graphs with different blank-node labels must
  produce the same `semantic_sha256`.

## Version IRIs vs internal identity

- `version` (`v1`, `release:one`) is the human/reviewer label.
- Activation identity is source-qualified (`contract_id("ontology-release-v3",
  source_instance, version)`), so the same label in two sources is not the same
  release.
- If an ontology IRI/version IRI is introduced, it is a **manifest field** mapped
  to the internal identity; do not let an external IRI become the storage key.

## Compiler/policy binding

- Bind `implementation`, `implementation_version`, `config_fingerprint`,
  `native_profile`, `native_revision`, `extraction_schema_fingerprint` and
  `extraction_only_constraints` exactly (current `CompilationBinding`).
- A compiler change that alters entailment is a versioned breaking change; the
  old bundle must still load with its recorded binding.
- Cache keys include all of the above, never a bare release version.

## Content-identity test suite (Stage 0 + follow-up)

Current and planned checks:

- [x] JSON/TOML artifact round-trip is exact (`test_ontology_artifact.py`).
- [x] Fingerprint mismatch fails before publication (`test_invalid_fingerprint_fails_before_publication`).
- [x] Member tamper fails exact reconstruction (`test_required_member_mutation_is_not_accepted_as_same_release`).
- [x] Divergent reuse of a source/version is rejected (`test_divergent_source_version_is_rejected_before_members_are_written`).
- [ ] Same semantic graph with different serialization/blank-node labels → same `semantic_sha256`.
- [ ] Changed policy/compiler config → different `bundle_sha256`.
- [ ] Missing/changed original source bytes detected against `source_sha256`.
- [ ] Unknown bundle `format` rejected.

## Open questions

1. Adopt RDFC-1.0 now or keep a deterministic N-Triples serialization until RDF
   is canonical?
2. Store original source bytes durably in the graph, or a content-addressed
   reference to an external artifact store?
3. Does `release.fingerprint` become `semantic_sha256`, or stay a separate
   compatibility field?
4. Is `source_sha256` required when the source is generated from a registry
   rather than an external file?
