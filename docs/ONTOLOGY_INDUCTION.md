# Corpus-level ontology induction

[Issue #46](https://github.com/mylonasc/synirmos/issues/46) changes who can suggest
vocabulary, not who can activate it. Existing extraction, ontology bundles and
historical pins require no migration. A normal extractor still cannot invent IDs.

Open the [scripted notebook](../examples/onto_kg/notebooks/09_ontology_induction.ipynb)
to compare old and new extraction pins after publishing to a temporary store.
Or run the shorter scripted walkthrough from the checkout:

```sh
uv run python examples/onto_kg/ontology_induction.py
uv run pytest tests/test_ontology_induction.py -q
```

## Host workflow

1. Capture an ordered corpus sample. Supply `CorpusPassage` values, a trusted
   `GraphScope` with an exact ontology pin, and the matching approved release.
   For a native store, resolve it through the scoped ontology reader. The runner
   checks source scope and original bytes before model dispatch; these checks
   do not authenticate a grant deserialized from an untrusted caller.
2. Invoke `run_induction` with a configured model and prompt identity. Use the
   scripted callback for reproducibility, or wrap a configured LangChain chat
   model with `induction_chat_backend`. Configure provider token limits, deadline
   and retries explicitly. The runner admits one invocation and records
   request/reply bytes; it does not enforce transport latency or measure tokens.
   Optionally borrow a same-scope `KnowledgeReader` and provide a nonempty query.
   Incomplete or oversized graph results abstain; no current-data fallback.
   The response is grounded only in corpus passages, not in retrieved facts.
3. Use `stage_induction` to validate drafts against the full base release. It
   does not change the active ontology. Save the returned stage via
   `write_induction_artifact` in a private audit directory. A trusted reviewer
   explicitly approves or rejects each draft and supplies a rationale. A property
   cannot depend on a rejected class. Persist all-rejected reviews with
   `write_induction_artifact` as well. Resubmit corrected drafts as a new stage.
4. Under the authorized ontology writer's serialization boundary, capture a
   fresh current scope at the release time on both clocks, without an ontology
   override. Call `publish_induced_release` with that scope, the stage and review,
   a new version, the approved bundle mapper and write policy, and a private
   audit path. The audit is saved before the bundle write: its existence alone
   does not prove activation. Look up activation in the store. Do not accept
   review decisions from the model or a caller without review authority.
5. Keep the reviewed audit with the release. It records the exact base and new
   release, context receipt, evidence, model/prompt and review. Use `bind_task`
   to carry the audit identity into extraction profiles built from that
   release. Use `compile_schema` or `gliner_for_release` for the new vocabulary;
   existing extraction operations remain tied to their old pins.

This is an explicitly invoked bounded reference path. Its graph byte cap is a
prompt-admission limit, not a physical backend work limit. Release-qualified term
indexing, selective index-first graph hydration, and scale validation remain
tracked under #7/#29 and #17. Recurring scheduling and bulk external ontology
onboarding are not introduced here.
