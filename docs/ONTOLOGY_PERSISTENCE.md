# Exact ontology persistence

**#3 is still open:** exact persistence is repaired; native logical compilation
and end-to-end approved-policy linkage remain required. Run
`examples/onto_kg/notebooks/01_ontology_in_graph.ipynb` offline on a disposable
store. Green tests are not completion of all ontology acceptance.

## Breaking storage/profile v2

The mapper validates the release fingerprint/references before yielding writes.
All identities are source- and release-qualified; classes/properties/hierarchy
edges from different releases never share a mutable current identity.

Publication order through the existing bounded neutral writer is:

1. An immutable `OntologyArtifact`: exact release payload (including creator,
   introduction metadata and supersession) and every member ID/kind/payload hash.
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

This replaces the old global-member/retired-supersession implementation;
`retract_removed` is removed. Existing v1 data is neither rewritten nor silently
loaded as v2. Rebuild trusted original release artifacts into a separately
selected v2 store, then verify exact round trips before switching consumers.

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

## Compilation boundary still active

`compile_schema` validates exact releases and emits immutable v2 closed
constraints with subclass and inherited-property conformance.
`NativeOntologyCompiler` now compiles the selected logical subset through
GestaltDB and returns an exact application/schema/native binding; see
`ONTOLOGY_COMPILATION.md`. **Durable binding publication/activation remains an
active #3 gate**; returning a native plan is not proof it was persisted or used
by retrieval. Multiple allowed domains/ranges remain extraction alternatives,
not multiple conjunctive native axioms. Native entailment never approves an
extraction or physical entity merge. Full OWL/SHACL and scale certification are
not goals of this checkpoint.
