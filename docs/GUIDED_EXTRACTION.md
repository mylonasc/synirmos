# Guided extraction, validation and staging

The neutral seam in `synirmos.extraction.profiles` connects an approved compiled
schema to any `Extractor`, without importing agents, storage or model frameworks.

| Function | Responsibility |
| --- | --- |
| `allowlist_for_schema(schema)` | Exact class/predicate tuples, verbatim; no predicate folding or domain/range engine |
| `profile_for_schema(...)` | Schema fingerprint, nonblank ontology release and task/model/prompt/tool/limit binding |
| `propose_and_validate(...)` | Invoke the proposer, check returned lineage, then schema/byte validation; no publication |

The host verifies bytes, access and approved schema before dispatch. The
proposer may return an invalid claim; **downstream validation**, not a fabricated
success, decides what survives. `validate_proposal` excludes unknown classes/
predicates, incompatible domain/range claims and dependent relations, returning
explicit `extraction-schema-violation` gaps. Evidence byte mismatches fail closed
with `ContentMismatchError`, not silent gaps. Byte equality and schema conformity
are necessary, not proof of factual support.

## Durable staging and review

`StagingStore` v2 persists validated `PROPOSED` candidates and gaps:

- Identity binds operation/payload, excluding incidental run ID. Exact retries
  return the same row and merge run lineage instead of duplicating proposals.
- Bounded paging, record-integrity checks, symlink refusal and atomic rewrites
  protect the local store.
- Durable guarded transitions are proposed→approved/rejected,
  approved→retracted and rejected→approved; duplicate/illegal decisions fail.
- Observe/Suggest never publishes automatically. Guarded/Policy modes refuse
  unattended publication. A staged retraction is **not** retraction of graph facts.

The full operation retains ontology release/profile/exposure identity.
Between validation and staging, hosts can run the pluggable
[pipeline entity linking](RESOLUTION.md#pipeline-entity-linking) stage
(`synirmos.resolution.linking`) to propose `reuse_entity_id` links against
already-approved entities in the same pinned scope so reviewers confirm or
override cross-document links before publication.
`publish_approved` rechecks approved review, schema and bytes before mapping
evidence/supports to the graph; see [resolution/publication](RESOLUTION.md).
To withdraw an already published relationship support, use the separate
[reviewed support revision workflow](RESOLUTION.md#reviewed-support-revisions).

## Verification

`tests/test_guided_extraction.py` covers validation, staging, retry identity and
review transitions. `tests/test_extraction_seam.py` covers the generic seam and
import boundary. The offline example
`examples/onto_kg/notebooks/03_guided_extraction.ipynb` validates, stages, replays,
lists and approves without a model/network.

The opt-in `JereExtractor` on `main` implements the same port with a flat,
schema-derived vocabulary. `examples/onto_kg/notebooks/07_jere_to_kg.ipynb` and
`tests/test_jere_publication.py` execute provider → validation → review →
publication offline. That is fixture evidence: it does not establish real-model
extraction quality. See the [extraction boundary](EXTRACTION_BOUNDARY.md) for provider selection.
