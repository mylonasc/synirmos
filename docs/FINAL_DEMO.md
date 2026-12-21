# Final demonstration (Slice 6, #8)

The offline question is **which connections to Ada can the graph cite?**
On `actors.md` (79 bytes), two chunks yielded two validated fixture relations:
Actors → Ada and Beta → Ada. The positional fake incorrectly types Ada as an
organization. The demo checks evidence and traversal, not factual accuracy.
Empty, chunk-only and graph contexts exposed 0, 2 and 15 nodes at one pin.
Reviewed replay reduced six domain entities to five, preserving both relations.
Traversal returned two edges and ten citations; after the policy change it
returned zero edges and eight citations. Timings are local observations only.

The reproducible CC0 corpus (`examples/onto_kg/corpus/`,
`manifest.json` pins SHA-256/bytes/capture/license) runs offline through
capture, shared parsing, chunking, compiled-schema extraction, byte-verified
validation, operation-identity staging with durable approve reviews,
qualified-identity resolution (two same-spelled Adas stay distinct until a
reviewed `ReviewDecision` merge redirects publication onto one survivor, with
the merge demoed as a refused same-store re-publish and a fresh-store replay),
chunk-evidence linkage, support-preserving
publication and tag-driven cited retrieval. Each chunk proposal is staged and
approved; every published entity, mention and domain relation carries evidence
IDs, review provenance and assertion identity; chunk nodes cite minted
chunk-span evidence. Old pins replay the previous traversal after the policy
flip; new pins traverse nothing once `contextualizing` is off. Compare
empty/collection/graph contexts; rejected staging and future/proposed records
never leak into scoped answers. Real-model reruns are opt-in with consent/cost
limits; scripted replies and hash embeddings do not establish real quality.
See `examples/onto_kg/notebooks/06_final_demo.ipynb` (a staged, explained
walkthrough of the full path on a disposable store, closing with three GestaltDB
views of the approved pinned read — the reviewed facts, the document/chunk/
mention layer that supports them, and the one-Ada result of the reviewed
identity merge) and `tests/test_final_demo.py`.

Recorded findings: cited answers carry byte-verified chunk/entity quotes with
source spans; policy flips are data-driven; exact replays add no commits;
serialization caps are not RSS/time guarantees; ANN/vector scale (#71) and
governance UI remain future work. The separate offline
[reviewed support workflow](RESOLUTION.md#reviewed-support-revisions)
demonstrates published support retraction and correction (#81).
