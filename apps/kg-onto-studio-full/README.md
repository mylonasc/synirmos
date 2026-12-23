# KG Onto Studio Full

An interactive, document-first Synirmos demo. Unlike the original
[KG Studio](../kg-studio/README.md), it builds and maintains a persistent graph.
It is a separate FastAPI app with a browser UI; it does not share the original
app’s port, files, or configuration. No JavaScript build or model download is
needed.

## Start

On Linux/macOS, from this directory:

```sh
uv sync --locked
CUDA_VISIBLE_DEVICES="" uv run --locked kg-onto-studio-full
```

Open <http://127.0.0.1:8776>. To use a fresh workspace, pass `--data
/path/to/another-directory`; to change the port, use `--port`. By default,
`.workspace/` holds the GestaltDB graph and its history, original text and UI
catalog (SQLite), staging journal, local agent cache, and ontology artifacts.
Restart with the same path to reopen the workspace. Use a new directory for a
clean demo; do not point the app at an existing Synirmos or KG Studio store.

## Walkthrough: North Observatory

1. **Ontology.** Preview and publish the prefilled Turtle `v1` draft. Inspect the mapped JSON and compiled
   schema and download the canonical Turtle/policy pair. `works for` accepts
   Person → Organization and has `employs` as its declared inverse. Changing
   the draft requires a new version; existing activations stay selectable.
2. **Sources.** Capture **Observatory roster**. The selected sample appears immediately,
   with its revision ID and UTF-8 byte offsets. You can also paste or open your own Markdown or plain text.
3. **Extract & review.** Stage the roster with **JERE · scripted model**.
   Open the proposer report to see the tool call and the approved context it
   could use. Approve with a rationale, then publish. **Observatory bulletin**
   (after the roster is published) demonstrates reusing previously exposed
   individuals and adding independent support for the same statement. Publish
   **Field directory** to introduce `A. Vale` as a separate individual. Try
   **Rejected draft** to see a reversed endpoint pair excluded by schema
   validation and explicitly reject the remaining proposal. The lexical
   fixture, not the scripted model, works on pasted text.
4. **Graph & search.** Inspect the statements and their individual supports.
   Save a snapshot. Search `Ada Vale works for` with declared inference on;
   the inverse is listed under *derived*, not as an observed support. Quotes
   cite source revisions and half-open byte spans. Use the read-point picker
   to compare the current view with the exact saved commit, release and clocks.
5. **Evolve ontology.** On **Research note**, `v1` can propose the method but
   cannot express its date relation. In **Evolve ontology**, stage `Date`
   and `proposed in`, inspect their quotes, decide both terms, and publish
   `v2`. Rerun extraction on the same note using `v2`; use the old `v1` pin to
   confirm that the original release stays unchanged.
6. **Maintain.** Review `Ada Vale` and `A. Vale` as the same individual and
   evaluate the resulting equivalence class. Undo the exact decision and see
   that the class disappears without rewriting observed supports. Retract one
   roster/bulletin support, not the whole statement. Compare the current
   graph (two supports) with the saved graph (three). You can evaluate
   inference at either read point.

### Optional indexed retrieval

Run `uv sync --locked --extra indexed`, then start with
`CUDA_VISIBLE_DEVICES="" uv run --locked --extra indexed kg-onto-studio-full`.
On **Graph & search**, save and select a snapshot, then build its index
explicitly. Compare exact-phrase reference search, indexed BM25, and hybrid
ranking. The vectors are deterministic **hash fixtures**, not semantic
embeddings. The sidecar is scoped to the saved pin and cannot be reused with a
different pin; queries never silently rebuild the index or read current data.

## Verification

```sh
CUDA_VISIBLE_DEVICES="" uv run --locked --extra indexed pytest -q
```

For the opt-in Chromium smoke test, start the app with a fresh disposable
`--data` directory and run, from this directory:

```sh
uv run --with playwright playwright install chromium
CUDA_VISIBLE_DEVICES="" uv run --with playwright python tests/browser_smoke.py http://127.0.0.1:8776
```

The smoke test changes that workspace. Set `KG_ONTO_CHROMIUM` to use a
compatible existing Chromium executable. CI installs the indexed extra and
runs the API integration suite; the browser smoke is a separate executable
walkthrough.

## Boundaries

- JERE uses the real proposal runner and read-only tools; JERE replies, ontology
  induction suggestions and embeddings are deterministic fixtures, not model
  quality evaluations. The app does not call remote services or enable tracing.
- The host issues a fixed local approved read grant. Proposals and ontology
  changes require separate review; there is no autonomous approval or Git/URL
  capture. Keep it loopback-only. There is no hosted authentication or tenancy.
- This is a bounded single-user demo. The catalog, staging journal and graph
  are separate stores; do not assume cross-store crash atomicity or production
  recovery. Synthesis, resumable batch jobs, and live provider configuration
  are not exposed here. See the [workflow notebooks](../../examples/onto_kg/README.md)
  for broader library examples.
