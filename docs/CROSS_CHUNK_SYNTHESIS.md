# Reviewed cross-chunk synthesis

A synthesis is a composite reading over already-published records: one claim
whose support is a set of spans drawn from at least two distinct chunk
occurrences, each span citing its own evidence record. It is a reviewed,
persisted, reversible temporal decision — never a rewrite of the records it
interprets. Run
`examples/onto_kg/notebooks/12_reviewed_synthesis.ipynb`; the executable guards
live in `tests/test_reviewed_synthesis.py`.

## Contracts (`core/synthesis.py`)

- `SynthesisSpan` binds one `SourceSpan` (revision ID + content digest + byte
  offsets) to one cited `evidence_id` and one `chunk_occurrence_id`, with a
  quote. `SynthesisSpan.verify(data)` proves the span against the frozen bytes
  of *its own* revision.
- `SynthesisClaim` requires two distinct endpoints, spans from **>= 2 distinct
  chunk occurrences**, distinct span fingerprints and distinct cited evidence.
  Spans are stored in canonical fingerprint order, so the claim ID is
  independent of argument order.
- `verify_synthesis_spans(claim, revisions)` verifies every span against its
  own revision's bytes and re-raises naming the failing revision; a missing
  frozen revision fails closed.
- `SynthesisDecision` is the reviewed endorsement (claim + `ApprovedVersionReview`);
  `SynthesisRetraction` targets one exact published version
  (`PublishedSynthesisRef`) and may only narrow the validity interval.

## Publish and retract (`runtime/synthesis.py`)

`record_reviewed_synthesis` and `retract_reviewed_synthesis` mirror the
reviewed-equality flow: same-pin approved ontology at the **current commit
head**, complete scoped selection, active pinned predicate, and transactional
replay/clock rules in the writer. For every cited span the review checks,
through the same pinned reader:

1. the chunk occurrence is visible, names the span's captured revision, and
   the span lies inside the chunk's recorded window;
2. the chunk actually cites the span's `evidence_id`, and that evidence record
   is admitted at the information cutoff with exactly the span's offsets and
   quote;
3. the evidence's validity overlaps the claim interval and its capture horizon
   is not after the review pin.

Evidence records surface the way scoped readers expose them: attached to the
records that cite them (`ContextResult.evidence`), not as browsable entities.
A review can never be backdated before its pin, a different decision cannot
shadow an existing claim (retract the current version first), and an identical
review replays the same version instead of writing a new one.

## Persistence (`storage/mappings/synthesis.py`)

Profile `synirmos:reviewed-synthesis` v1, source `synthesis:reviewed`. One
decision node per claim (`synthesis_id` is endpoint- and content-derived),
carrying the full audited decision payload and citing exactly its own evidence
IDs. Because synthesis writes pin the exact ontology activation, their
`WriteContext.ontology_release` is the activation ID and the `WritePolicy` must
match it; document/resolved/evidence writes keep the host policy without a
release. Retraction is `WriteOperation.RETRACT` over the exact current version,
retaining the audited payload for history.

Facade entry points: `KnowledgeStore.record_synthesis(session, decision,
revisions)` and `KnowledgeStore.retract_synthesis(session, retraction)`.

## Version and scope decisions

- New capability (GestaltDB 0.18.1, temporal epic T5, #87); no existing API
  changed. Retrieval still returns observed records by default; treating a
  published synthesis as an ordinary assertion is a host decision.
- This is not extraction or model-quality evidence: the claim, its spans and
  its review are host-supplied; the runtime only proves provenance, scope and
  clocks. Automatic synthesis discovery/proposal is out of scope.
