# Bundled demo assets

## `drammar.ttl` + `drammar.policy.json`

The canonical Turtle + policy-manifest interchange pair for the **Drammar
narrative ontology** preset in the Ontology pane. Drammar (Lombardo, Damiano,
& Pizzo) models storytelling as intentional BDI agents with plans, goals,
beliefs, values and clues; this Synirmos-native `drammar-sherlock-v2` mapping
(22 classes, 33 properties, transitive/symmetric/inverse entailments, the
`onto:intends_plan` property chain, and 3 typed datatype attributes) is defined
in [`examples/drammar_sherlock/drammar_ontology.py`](../../../../../examples/drammar_sherlock/drammar_ontology.py)
and used end-to-end by the [Drammar + Sherlock
example](../../../../../examples/drammar_sherlock/README.md). Modeling notes:
[`DESIGN.md`](../../../../../examples/drammar_sherlock/DESIGN.md). These files
are exports of the repository's mapping under [Apache 2.0](../../../../../LICENSE),
not a redistribution of an upstream Drammar ontology file.

Do not hand-edit these files. They are the exported pair; regenerate them from
the example builders (the drift test in `tests/test_drammar_template.py` fails
when they differ):

```python
# from the repository root, with the synirmos package importable
from datetime import UTC, datetime
from synirmos.governance import Synirmos
import sys; sys.path.insert(0, "examples/drammar_sherlock")
from drammar_ontology import build_drammar_document

with Synirmos.open("tmp-store", run_id="export") as kg:
    _, onto_doc = build_drammar_document(at=datetime(1889, 5, 1, tzinfo=UTC))
    kg.ontologies.export(onto_doc, "apps/kg-onto-studio-full/src/kg_onto_studio_full/assets", "drammar")
```

The pinned authoring instant (`1889-05-01T00:00:00+00:00`, matching the example's
`ONTOLOGY_AT`) keeps the export deterministic. The pair round-trips
member-exactly through the app's strict importer: chains and multi-class
domain/range alternatives are manifest-only and are restored from
`drammar.policy.json`, together with Synirmos-only settings such as the
`contextualizing` traversal flags.
