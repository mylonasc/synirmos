# Ontology persistence and compiled schemas

Slice 1 checkpoint (#3): immutable releases persist as `OntologyClass`,
`OntologyProperty` and `OntologyRelease` nodes with `SUBCLASS_OF`/
`SUBPROPERTY_OF` edges through the neutral writer. Horizon reads load the
active release at `ReadPoint` (valid time plus information horizon); future
observations stay invisible with old valid times. Removals persist as retired
supersessions (queryable audit) while deprecations persist as status versions;
`compile_schema` emits only `ACTIVE` elements with domain/range alternatives
preserved, never conjunctive native axioms. Run
`examples/onto_kg/notebooks/01_ontology_in_graph.ipynb` offline (disposable
store only).

## Boundaries

`valid_time` alone never authorizes history; `info_horizon` is enforced with
collection/approval scope and pinned `through_commit` prefixes. No current
searches or neighborhoods substitute for scoped historical reads. Native
domain/range inference is not extraction validation; snapshot equality never
authorizes physical merges. Full OWL/SHACL, native reasoning activation and
large-corpus benchmarks remain later slices.
