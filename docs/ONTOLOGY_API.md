# Use an ontology without administering a release

S1B #156 provides `Ontology` as a directly usable, immutable definition. Opening a
database, approving a release, writing a manifest, and exporting/reloading Turtle
are **not** prerequisites. The existing compiler still supplies the semantics.

```python
from synirmos import Ontology

ontology = Ontology.from_dict({
    "entities": {
        "SoftwareComponent": {"definition": "A part of a software system."},
        "Service": {"parents": "SoftwareComponent", "aliases": ["API"]},
    },
    "relations": {
        "dependsOn": {"domain": "SoftwareComponent", "range": "SoftwareComponent"},
    },
})
print(ontology.vocabulary.entity_labels())
print(ontology.schema.domains.to_dict())
```

Run `uv run python -m examples.onto_kg.simple_ontology` offline. No model is loaded.

## What changed?

| Earlier authoring path | Direct path |
| --- | --- |
| Construct `OntologyRegistry`, register classes/properties with times | Supply a dictionary or local file |
| Export/load an `OntologyDocument` and its policy manifest | No artifact round trip |
| Obtain an `OntologyRelease` before compiling a schema | Read `ontology.schema` |
| Construct model label dictionaries separately | Read `ontology.vocabulary.extractor_options()` |
| Supply compilation metadata and invoke native compiler | Read cached `ontology.compiled.native` |

The internal immutable snapshot is an implementation detail, not a publication
decision. Old authoring/governance interfaces remain for their existing consumers
until migration; this is not a new store format or a substitute for host grants.

## Dictionary input

- `entities` accepts a sequence of names or a mapping from name/ID to definition.
  `relations` maps name/ID to definition. Unknown fields fail rather than vanish.
- A simple name becomes a canonical local ID: `SoftwareComponent` →
  `onto:software_component`, `dependsOn` → `onto:depends_on`. A supplied `onto:`
  ID is kept and must satisfy the existing lowercase ID grammar. Names are labels,
  not canonical identities of extracted individuals. Ambiguous normalizations fail.
- Class definitions accept existing class fields, including `name`, `definition`,
  `aliases` and `parent_ids`. Convenience `parents` accepts names or local IDs.
  Choose `parents` or canonical `parent_ids`, not both.
- Relation definitions accept existing property fields. Convenience `domain` and
  `range` accept a name or sequence of names; canonical `domains`, `ranges` and
  nested constraints use `onto:` IDs. Multiple choices are alternatives. Example:
  `"entailment": {"inverse_of": "onto:supported_by"}` references a declared
  predicate. Dangling references and alias collisions fail.

Changing definitions, constraints or aliases creates a different ontology
fingerprint. Input dictionary order does not. The original input and returned
label/alias maps can be mutated without changing the definition. Schema identity
can remain unchanged for an alias-only edit; linking caches must additionally use
the ontology fingerprint. Already compiled definitions never change in place.

## Local file input

```python
ontology = Ontology.load("software.json")  # same dictionary format
ontology = Ontology.load("software.ttl", base_iri="https://example.test/software/")
```

Supported: JSON, Turtle (`.ttl`) and N-Triples (`.nt`). Reads are bounded by
`max_bytes` (default 1 MiB); RDF additionally uses the existing 10,000-triple
admission check. These are not process memory/time limits. Only a local file is
read. RDF uses the existing strict supported subset: no remote import resolution,
blank-node expressions or silent loss of unsupported axioms. `base_iri` defaults
to `urn:synirmos:ontology:` and maps its local terms to `onto:` IDs. Set it
explicitly for another namespace. This is not unrestricted OWL ingestion.

## Extractor and reasoning views

```python
from synirmos.extraction.gliner import GlinerExtractor

extractor = GlinerExtractor(
    ontology.schema,
    **ontology.vocabulary.extractor_options(descriptions=False),
)
```

The same options work with `GlinerRelexExtractor`. Labels use the existing
natural-phrase projection and collision checks; setting `projected=False` retains
raw names. Descriptions are enabled by default and can be disabled per configured
extractor without changing the ontology. Actual model options affect extraction
fingerprints. This example configures an adapter; inference is an explicit action
requiring the appropriate model extra. JERE continues to take the canonical schema
IDs; it does not receive GLiNER-specific labels as identifiers.

`ontology.compiled.native` is a GestaltDB compiled program, not a set of materialized
edges. Evaluate it explicitly on scoped facts. Type inference does not establish
that a model's extracted endpoints were admissible or grounded. Extraction
constraints remain in `ontology.schema`. Alternatives do not compile as multiple
conjunctive domain/range axioms.

`KnowledgeBase.open(path, ontology=ontology)` binds the definition to new
structural observations without publishing or approving it. Built-in structural
enrichments share the same `Ontology` abstraction via `Ontology.structural("document", "code", "git")`
(including `CodeSymbol` / `Artifact` hierarchies and typed `DatatypeProperty`
metadata such as `language`, `path`, `blob_oid`, `qualname` and `line`) and can
be merged cleanly with any domain ontology via `Ontology.compose(Ontology.structural(), domain)`.
`ontology.native_labels()` and `ontology.native_predicates()` provide collision-checked
canonical `onto:` ↔ native Cypher mappings. Inspect the saved version with
`kb.observation(source_instance, revision_id, at=...)`. See the
[structural graph guide](STRUCTURAL_GRAPH.md#bind-parser-and-ontology-provenance).
This does not enable unreviewed facts in governed reads or replace the
ontology-aware extraction pipeline, which is a separate S3 checkpoint.
