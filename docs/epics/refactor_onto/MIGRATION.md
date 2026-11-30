# ONTO-KG migration guide (Stages 0–6)

How to move consumers and stores to the consolidated ontology path. Nothing
below converts user data destructively; old formats stay readable.

## API migration

| Before | After | Notes |
| --- | --- | --- |
| Hand-built store setup (`GraphSettings` + index tuples + `create`) | `Synirmos.open(path, run_id=...)` or `open_graph_store(path, profile, run_id)` | Indexes derive from the profile. |
| Manual `WriteContext` + batch loop + `prepare_reads` | `publish_items(store, items, mapper, policy, run_id, capture_id)` | Same retry keys and idempotence. |
| Manual pin + `ScopeGrant` + `restrict` + `open` | `scoped_session(store, grant, request)` or `KnowledgeStore.session(...)` | The host still issues the grant and pin; the request only narrows. |
| `OntologyMapper` (v3 member layout) for new publication | `OntologyBundleMapper` + `publish_bundle_release` | v3 stays readable; do not publish new v3 releases. |
| Programmatic seed builder | `seed_document_ontology()` (resource-backed loader, same signature) | Removed in Stage 2 after fingerprint-pinned equivalence. |
| Raw `retrieve(...)` with hand-built scope | `session.retrieve(text, ...)` | Same-pin policy, expected activation ID bound. |
| Ad-hoc RDF handling | `OntologyDocument` pair + `import_ontology_document` | Canonical Turtle + policy manifest with hash binding. |
| Custom snapshot export | `retrieval.snapshots.export_snapshot` / `import_snapshot` | Imports land PROPOSED; approval stays manual. |

The v3 mapper, legacy loader, registry authoring API, seed loader, pins,
policies, and readers remain importable and supported. They are frozen, not
deprecated-by-removal: existing stores and notebooks keep working.

## Data migration (v3 → v4)

1. Load the exact v3 release at a pin: `load_active_release(store, scope)`.
2. Republish through the bundle layout in the same store:
   `migrate_release_to_bundle(store, release, mapper=..., policy=..., run_id=...)`.
   The v4 activation supersedes the v3 one in place when both verify to the
   identical release; genuinely divergent content fails closed.
3. Verify: load at the same pins/scopes and compare releases (`==`).
4. No index rebuild or data conversion is needed; member records stay in
   history and remain readable through the frozen v3 path.

## Compatibility policy (S6-07)

- **Frozen (supported, unchanged):** v3 member layout + loader, `OntologyRegistry`
  authoring API, seed loader, pins/grants/policies, readers, native compiler
  subset. Covered by the conformance, bundle, RDF, and composition suites.
- **Superseded (do not use for new work):** v3 publication for new releases,
  manual batch/scope assembly where a helper exists, programmatic seed
  construction (already removed).
- **Removed:** nothing else in Stages 0–6. A removal requires migrated
  in-tree consumers, an entry here, and a green full gate; silent deletion
  is not practiced in this repo.

## Verification

After migrating, run the fast gates (`ruff check`, `ruff format --check`,
`pytest tests/ -q`) and the full gate (`python scripts/check.py`), then
compare a pinned v3 load against the migrated v4 load for equality.
