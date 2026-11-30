# Exact ontology persistence

Immutable ontology storage v4 binds the canonical release bundle
(document + policy manifest) to approved activation. Run
`examples/onto_kg/notebooks/01_ontology_in_graph.ipynb` offline on a disposable
store. Bundle tests live in `tests/test_ontology_bundle.py`; the frozen v3
member-based path is pinned by `tests/test_ontology_persistence.py` and
`tests/test_ontology_releases.py`.

## Canonical bundle storage/profile v4

`OntologyBundleMapper` publishes the canonical pair from Stage 2, not
member nodes. Callers pass the original `OntologyDocument` for exact document
publication; without it the pair is reconstructed from the release as an
explicit migration path. Either way the mapper verifies the pair projects to
exactly the advertised release before yielding any record, so a release that
cannot round-trip never publishes.

1. Content-addressed chunk records (only when the canonical document exceeds
   `max_chunk_bytes`, default 256 KiB), each with index and SHA-256.
2. One immutable `OntologyBundle`: format, version, created_at, created_by,
   supersedes, base IRI, the full policy manifest, the document (inline) or
   the ordered chunk list, the compiler mapping identity, native revision and
   native profile, and the release fingerprint.
3. An immutable `OntologyRelease` activation referencing the bundle ID and the
   bundle/document/manifest fingerprints, published last.

The loader verifies the activation → bundle → chunk hash chain, reassembles
the canonical document, checks it against the manifest binding, and projects
the release through the canonical import (which re-validates). Selection
recompiles deterministically and rejects a persisted compilation binding that
drifts from fresh compilation. Conflicting same-version reuse fails at write
time; idempotent replay writes nothing new; prefixes without activation stay
invisible; missing/mutated chunks, bundles or activations fail integrity.
A v3 activation superseded in place by its identical v4 bundle resolves to
the bundle; genuinely divergent coincident content — including identical
vocabulary with different release metadata — fails closed. Cross-source ties
still require an exact activation pin; unknown formats are rejected
explicitly, never reinterpreted.

Larger releases are chunked, not silently split: the 500/500 fixture
publishes under default 1 MiB write limits in v4 (v3 raised
`BatchPackingError` there). See `docs/epics/refactor_onto/STAGE3.md` for the
measured comparison.

## Legacy storage/profile v3 (frozen compat reader)

The mapper validates the release fingerprint/references before yielding writes.
All identities are source- and release-qualified; classes/properties/hierarchy
edges from different releases never share a mutable current identity.

Publication order through the existing bounded neutral writer is:

1. An immutable `OntologyArtifact`: exact release payload (including creator,
   introduction metadata and supersession) and every member ID/kind/payload hash.
   It also retains the exact application/schema/native compilation binding,
   including explicit extraction-only alternatives and mapping identity.
   Its fixed source/version retry key rejects divergent reuse before members.
2. Every immutable class/property node, then hierarchy edges with already
   published endpoints. A hierarchy removed in v2 is simply not a v2 member;
   the v1 hierarchy remains intact for historical/pinned queries.
3. An immutable `OntologyRelease` activation, referencing the exact artifact and
   its complete payload fingerprint. Interrupted publication without activation
   cannot become the active release. Replaying the same frozen operation/run
   lineage is idempotent; changed content under the same version conflicts.

There is no second transaction engine or implicit graph/file atomicity. Several
native batches can publish one release; the loader verifies completeness even
if a caller bypassed ordering and published a premature activation. The artifact
is one whole record and must fit writer record/byte admission. Larger releases
are explicitly unsupported by that budget, not silently split or scale-certified.

This replaces the old global-member/retired-supersession implementation and the
interim unmerged v2 format without persisted compilation. `retract_removed` is
removed. Existing v1/v2 data is neither rewritten nor silently loaded as v3;
v3 uses distinct qualified identities/retry keys. Rebuild trusted original
release artifacts into a separately selected v3 store, then verify exact round
trips/compilation before switching consumers. Scoped loading never upgrades data.

## Scoped exact loading

`load_active_release(store, scope)` uses the supplied authenticated native pin,
source/collection/approval grant and source-valid/knowledge horizon. It requires
a COMPLETE selection; truncated/gapped output is an explicit error, never an
older or mixed fallback. Only approved activations are eligible. A tied active
time across sources/releases is ambiguous unless explicitly selected.

An explicit `snapshot.ontology_release` is the **qualified activation ID** from
`mapper.release_id(version)`. It is not a display version, caller-supplied policy
or bare vocabulary fingerprint. Capture it with `factory.pin(...,
ontology_release=mapper.release_id(version))` before constructing the grant.

The loader verifies activation → artifact, validates the release's fingerprint,
reconstructs its exact manifest/member payloads and checks every required visible
node/edge. Unrelated or orphan members cannot enter the release. Missing,
mutated, wrong-format or unavailable members fail integrity; creator and original
introduction metadata are preserved. Reusing the same database/release pin after
later publication still returns the old exact release.

## Compilation boundary

`compile_schema` validates exact releases and emits immutable v2 closed
constraints with subclass and inherited-property conformance.
`NativeOntologyCompiler` compiles the selected logical subset through GestaltDB.
The v4 bundle carries the compiler mapping identity and native revision; the
concrete same-pin ontology context provider re-derives/checks the binding
before retrieval uses policy. See
`ONTOLOGY_COMPILATION.md` and `RETRIEVAL.md`. Multiple allowed domains/ranges remain extraction alternatives,
not multiple conjunctive native axioms. Native entailment never approves an
extraction or physical entity merge. Full OWL/SHACL and scale certification are
not supported guarantees.
