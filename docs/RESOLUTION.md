# Conservative resolution and idempotent domain writes

Slice 4 minimal checkpoint (#6): exact canonical keys first, normalized
name+class second; ambiguity never auto-merges. Reviewed merges preserve
aliases and unmerge reversibly. Resolved entities publish with
operation-bound intents (canonical, ontology version, operation) and chunk-bound
mentions, never run-bound keys: exact retries add no commits and cannot rewind;
deliberate new analyses add versions. See
`examples/onto_kg/notebooks/04_resolution.ipynb`.

Names and embedding similarity are proposal signals only; qualified keys and
reviewed decisions control merges. Distinct supports/contradictions, alias
history and correction versions are preserved; the current canonical edge is a
projection, not the full claim history.
