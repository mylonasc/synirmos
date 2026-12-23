# KG Onto Studio Full

An interactive, document-first Synirmos demo. Unlike the original
[KG Studio](../kg-studio/README.md), it builds and maintains a persistent graph.
It is a separate FastAPI app with a browser UI; it does not share the original
app’s port, files, or configuration. No JavaScript build is needed. The offline
walkthrough needs no models; real CPU backends are optional.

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

Use the **Workflow map** to open any of the six stages and see their status.
The map distinguishes processing handoffs, settings, and feedback. JERE can
read approved individuals directly from the graph with consent. Search citations
can guide manual passage selection for re-extraction or ontology suggestions.
A reviewed ontology release then supplies the compiled extraction schema.
Building or querying a LanceDB index does not trigger any of those actions.

### Four-chapter demo: the Aurora field report

1. Publish the bundled Turtle template. If your workspace already has an older
   release, publish the updated template under a new version rather than editing
   that release. It adds `Dataset` and predicates for development, validation,
   publication, dataset use, and collaboration.
2. In **Sources**, select **Aurora field report (4 chapters)**. The parser and
   section-aligned chunker record the chapter for each chunk, its original byte
   span, and its previous/next passage. These records already exist before
   extraction as `Document`, `Section`, `Chunk`, `PART_OF` and `NEXT_CHUNK`.
   Newly captured Markdown uses section alignment; saved revisions are unchanged.
3. Select **JERE · scripted sample**, then stage, review and publish chapters
   1–4 in order. The offline fixture yields seven individuals and twelve domain
   supports in a fresh workspace. Or choose CPU GLiNER, GLiNER-Relex or local
   Ollama JERE to make actual predictions from the same chapter text. None of
   those models generates the structural tags. Live results vary and require review.
   **Stage every chapter** stages all four passages as separate proposals in one
   bounded run from a single read point. Staging is only a shortcut: each chapter
   still needs its own review and publication, and because nothing is published
   inside the run, a chapter staged there cannot reuse individuals staged by
   another chapter. For fixture reuse, stage, publish, then move to the next
   chapter.
4. In **Graph & search**, inspect **Document structure and cross-chapter links**.
   Approved `MENTIONS` edges link passages to the same graph individual. For
   example, *Aurora method* links chapters 2–4. JERE can propose reuse of exposed
   individuals; GLiNER mentions don't automatically resolve across chapters.
   Review apparent duplicates in **Maintain**. A reviewed equality decision is
   visible there but does not rewrite the direct `MENTIONS` links shown here.
5. Search for `first field season`. With the demo facts published, the first
   chapter is the search seed; traversal through *Ada Vale* can cite her work
   on the Aurora method in chapter 2. Chapter labels on citations come from
   their byte spans. This is shared-entity traversal, not automatic `NEXT_CHUNK`
   expansion, same-name merging, or synthesis of a new fact across chapters.

## Walkthrough: North Observatory

1. **Ontology.** Preview and publish the prefilled Turtle `v1` draft. Inspect the mapped JSON and compiled
   schema and download the canonical Turtle/policy pair. `works for` accepts
   Person → Organization and has `employs` as its declared inverse. Changing
   the draft requires a new version; existing activations stay selectable.
2. **Sources.** Click **Observatory roster** to capture it and fill the editor.
   Switch samples using the demo buttons or the **Captured source** picker.
   Reopening a saved source does not create another revision. The preview shows
   its revision ID and UTF-8 byte offsets. You can also paste or open your own
   Markdown or plain text.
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
   evaluate the resulting equivalence class. The pane groups individuals under
   approved equality decisions and labels each option with its full entity id,
   so same-name duplicates stay unambiguous. While a pair already has a
   decision, the pane shows that record and version and the button becomes
   **Revise approved identity decision**: resubmitting replaces that exact
   version instead of failing with a stale-version error, and the superseded
   version stays in history. Undo the exact decision and see that the class
   disappears without rewriting observed supports; a later fresh decision needs
   no revision target. Retract one roster/bulletin support, not the whole
   statement. Compare the current graph (two supports) with the saved graph
   (three). You can evaluate inference at either read point.

## Use your own ontology and documents

1. **Ontology:** paste or open a local `.ttl` file in the highlighted editor.
   Set its term namespace and release version, then **Preview mapped JSON** to
   see the resulting classes, properties, constraints and import diagnostics.
   The strict importer accepts the supported named RDFS/OWL subset in one term
   namespace, rejects unsupported triples, and never fetches imports. A
   matching exported policy manifest restores Synirmos-only settings. To edit
   independently, clear that manifest first and recheck the defaults; the
   original released pair is never altered. Use **Traversal predicate IDs**
   for predicates the app should follow during cited retrieval. Publishing is
   a separate action from preview.
2. **Sources:** paste or open a local UTF-8 `.txt` or `.md` file and capture it.
   Unedited files retain their line-ending bytes. Select the captured source
   and a chunk under **Extract & review**.
3. **Real extraction:** install the backends you want. To enable them all:

   ```sh
   CUDA_VISIBLE_DEVICES="" uv run --locked --extra gliner --extra gliner-relex --extra ollama --extra indexed kg-onto-studio-full
   ```

   In **Model settings**, configure GLiNER2.5 (small, multilingual, or a
   compatible checkpoint), GLiNER-Relex, or a tool-capable chat model already
   installed on your loopback Ollama server. Change thresholds, long-text
   windows, evidence limits and CPU compilation for GLiNER, or configure
   Ollama decoding and JERE proposal limits. The published ontology supplies
   the vocabulary. GLiNER2.5 uses class and predicate descriptions; Relex v1
   uses class descriptions and records predicate descriptions without feeding
   them to the model. Only select compatible checkpoints from repositories
   you trust. Run your Ollama server with cloud features disabled
   (`OLLAMA_NO_CLOUD=1`).
   **List installed models** is a metadata check, not inference. GLiNER runs in
   process on CPU and can download weights on first use. Ollama requests pin
   `num_gpu=0` and require explicit consent to share the selected passage. An
   independent switch exposes up to 16 approved individuals to JERE's read-only
   tools. Live backends do not fall back to fixtures on failure.
4. **Review:** deselect unsupported or incorrect candidates before approving.
   Relations need both endpoints selected. The subset is staged with its source
   proposal recorded; only the approved selection can be published. For a short
   multi-section document, **Stage every chapter** runs the selected proposer
   over up to eight passages in one bounded, explicit run — with Ollama, one
   consent covers every listed passage, and a proposer failure on one passage
   never discards proposals already staged for the others. Each passage stays a
   separate proposal with its own span, review and publication. Use
   **Graph & search** and **Maintain** as in the walkthrough.
5. **Real ontology suggestions:** select your captured source and up to eight
   chunks in **Evolve ontology**, add an optional brief, and confirm the Ollama
   call. Synirmos checks suggestions against verbatim source evidence. Review
   every term before publishing a new release. An unsupported or ungrounded
   reply does not publish anything. The original namespace and release pins
   survive reviewed evolution.

### Optional indexed retrieval

Start with `CUDA_VISIBLE_DEVICES="" uv run --locked --extra indexed kg-onto-studio-full`,
adding `--extra ollama` for semantic embeddings. The index is a derived read
path, not part of extraction or publication:

1. In **Graph & search**, save a snapshot of approved records.
2. Open **Index settings**. Pick that snapshot and **Exact cosine** or
   **Approximate (IVF_FLAT)**. Choose offline hash fixture vectors or an
   installed local Ollama embedding model and compatible vector dimension.
   Build explicitly. For Ollama, confirm sharing the snapshot's indexed text
   with your local server. A recipe's digest and pin bind the generation;
   changing a recipe builds a new generation instead of overwriting the old one.
3. Back in **Graph & search**, pick an index generation and BM25, vector, or
   BM25 + vector (reciprocal-rank fusion). Expand **Ranking and traversal
   limits** to tune result count, hybrid candidates per leg, hops and fanout.
   BM25 never calls the embedding server; vector and hybrid queries against an
   Ollama generation require separate consent and verify the installed digest.
   Reference search remains available without an index. ANN can miss matches;
   exact mode is a better starting point for small demo snapshots.

The sidecar cannot be reused with a different pin. Queries never silently
rebuild the index or read current data. Existing default hash indexes remain
selectable without a rebuild or workspace migration.

## Verification

```sh
CUDA_VISIBLE_DEVICES="" uv run --locked --extra indexed --extra ollama pytest -q
```

For the opt-in Chromium smoke test, start the app with a fresh disposable
`--data` directory and run, from this directory:

```sh
uv run --with playwright playwright install chromium
CUDA_VISIBLE_DEVICES="" uv run --with playwright python tests/browser_smoke.py http://127.0.0.1:8776
```

The smoke test changes that workspace. Set `KG_ONTO_CHROMIUM` to use a
compatible existing Chromium executable. CI tests indexed retrieval and the
Ollama adapter against a disposable loopback test server; no real model is
required in CI. The browser smoke is a separate executable walkthrough.

## Boundaries

- Demo JERE replies, demo ontology suggestions and hash embeddings are labeled
  fixtures, not model quality evaluations. Real extraction, induction and
  Ollama embeddings are opt-in. The app disables external tracing; it does
  not forward document text to hosted providers.
- The host issues a fixed local approved read grant. Proposals and ontology
  changes require separate review; there is no autonomous approval or Git/URL
  capture. Keep it loopback-only. There is no hosted authentication or tenancy.
- This is a bounded single-user demo. The catalog, staging journal and graph
  are separate stores; do not assume cross-store crash atomicity or production
  recovery. Batch staging is one bounded synchronous run (at most eight
  passages, one read point); it is not a resumable background job and applies
  no approvals. Synthesis, resumable job queues and hosted models are not
  exposed here. See the [workflow notebooks](../../examples/onto_kg/README.md)
  for broader library examples.
