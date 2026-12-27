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

Open <http://127.0.0.1:8776>. To try the new React + TypeScript KB Construction
UI (Epic #204), build `frontend/` once and open <http://127.0.0.1:8776/app>:

```sh
(cd frontend && npm ci && npm run build)
```

For frontend development with hot reload, keep the backend running on port 8776
and start Vite on port 5174 (`cd frontend && npm run dev`).

To use a fresh workspace, pass `--data
/path/to/another-directory`; to change the port, use `--port`. By default,
`.workspace/` holds the GestaltDB graph and its history, original text and UI
catalog (SQLite), staging journal, local agent cache, and ontology artifacts.
Restart with the same path to reopen the workspace. Use **Full reset** in the
header toolbar to wipe all extracted entities, relations, staged proposals,
sources, pins, indexes, and releases while keeping configured LLM providers,
saved API keys, and model settings. Do not point the app at an existing
Synirmos or KG Studio store.

Set `SYNIRMOS_LOG_LEVEL` (`DEBUG`, `INFO`, `WARNING`, or `ERROR`) before
starting the app to control backend log verbosity, or adjust it live in the
collapsible **Backend logs** drawer at the bottom of the page. When
`OPENAI_API_KEY` is present in the startup environment, the app automatically
seeds a configured `openai` provider (for both chat and embeddings, honoring
optional `OPENAI_BASE_URL` / `OPENAI_API_BASE`, `OPENAI_CHAT_MODEL`, and
`OPENAI_EMBEDDING_MODEL`) without writing the environment key to SQLite or
probing the network at startup.

Use the top-level **Simplified workflow** tab for a zero-ceremony local
`KnowledgeBase` walkthrough (`Ontology.from_dict` → `kb.ingest_text` /
`kb.replace_text` / optional Docling PDF conversion via `docling-serve-cpu` →
`kb.sync_index` → `kb.retrieve` & `kb.cypher`) without ontology releases,
staging journals, review approvals, write policies, or job queues. It provides
its own **Simplified workflow map**, visual ontology class/relation chips,
multi-note **Apollo + Hermes** and **Aurora field report (4 chapters)** samples,
the same interactive **Graph + Sources** visualizer (color-coded entities +
synchronized UTF-8 source reader and minimap), filterable retrieval cards with
bounded subclass/inverse reasoning, and tabular Cypher results. It stores its
`proposed` facts in an isolated `simple_kb/` directory inside the workspace and
shares configured LLM providers from **Model settings**.

Use the **Workflow map** in the **Full governed workflow** tab to open any of
the six governed stages and see their status.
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
3. Select **JERE · scripted sample**, then click **Extract & publish every
   chapter** (with **Auto-approve & publish each passage in order** checked by
   default for fast demo iteration). Each passage is validated, entity-linked,
   auto-approved with an explicit audit decision, and published sequentially so
   chapters 2–4 automatically receive progressive graph context and link
   canonical individuals from earlier chapters. The offline fixture yields seven
   individuals and twelve domain supports across all four chapters in a fresh
   workspace. Uncheck **Auto-approve & publish** at any time to inspect, edit
   links, and manually approve/publish each staged proposal individually. Or
   choose CPU GLiNER, GLiNER-Relex, or a configured LLM provider
   (OpenAI-compatible such as local Strata, hosted OpenAI, or Ollama) to make
   actual predictions from the same chapter text. Hover or focus any action
   button in the UI to read a tutorial tooltip explaining what Synirmos does
   under the hood. After *every* extractor runs, Synirmos's local **Entity
   Linking** pipeline (`ExactNameEntityLinker` + `FuzzyNameEntityLinker`)
   automatically proposes canonical links to already-approved entities in scope:
   exact same-class matches (such as *Ada Vale* in chapter 2 → chapter 1) are
   pre-linked, while fuzzy aliases (such as *A. Vale*) surface as **Ambiguous**
   with ranked suggestions so you can confirm or override each entity's link in
   **Extract & review** before approving.
4. In **Graph & search**, explore the interactive **Graph + Sources**
   visualization (color- and shape-coded ontology classes, clickable class
   filter legend, flexible force-directed layout with a **Spread** slider, and
   synchronized UTF-8 source reader + minimap) alongside **Document structure
   and cross-chapter links**. Approved `MENTIONS` edges link passages to the
   same graph individual (for example, *Aurora method* across chapters 2–4).
   Retroactive `ReviewedSameAs` merges recorded in **Maintain** immediately
   surface in **Graph & search**: toggle **Resolved view** to collapse merged
   individuals into one canonical node (aggregating aliases, supports, and
   cross-chapter evidence), or uncheck it for **Observed view** with dashed
   `sameAs` links.
5. Search for `first field season`. With the demo facts published, the first
   chapter is the search seed; traversal through *Ada Vale* can cite her work
   on the Aurora method in chapter 2. Chapter labels on citations come from
   their byte spans. This is shared-entity traversal, not automatic `NEXT_CHUNK`
   expansion, same-name merging, or synthesis of a new fact across chapters.

### Full-length extraction: the Baskerville sample

Sources also offers **Hound of the Baskervilles (15 chapters)**: the complete
public-domain novel (pinned SHA-256; see
`src/kg_onto_studio_full/assets/HOUND.md`) is captured **server-side** as 15
Markdown chapter sources — 430 chunks with exact byte spans (16–47 per
chapter). The capture response returns only chapter IDs, titles and chunk
counts; the reader fetches the selected chapter on demand. Chapter capture needs
the raised server-side capture budget (`TEXT_LIMIT = 48_000` UTF-8 bytes; the
paste editor stays at 24,000 characters) and the proposal catalog now allows
1,024 staged proposals so the whole novel can be staged. These are demo
budgets, not scale claims. Pick any chapter in the **Captured source** picker
and run CPU GLiNER, GLiNER-Relex or a configured LLM over it. The scripted
JERE fixture is available only for the fictional samples.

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
7. **Rules.** Publish an immutable versioned `RulePack` of positive Horn rules
   bound to the working release — either one of the bundled Drammar presets
   (exported verbatim from `examples/drammar_sherlock`; they need a release
   declaring the Drammar predicates) or hand-authored JSON rules. Every rule
   predicate must be a release object property or a reserved `inferred:*`
   name, and republishing a version is rejected like ontology versions.
   Evaluate a pack at the current graph or a saved read point: the response is
   one pinned snapshot replay plus a proof report — each derived fact lists
   its rule steps, the supporting approved records, and verbatim citations with
   byte spans you can jump to in the Sources pane. Tick **Apply reviewed
   identity** to also get the read-time equivalence report. Derived facts stay
   read-time: evaluation never writes to the graph, and packs published after
   a saved pin are refused there instead of silently applied.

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

   **Drammar narrative preset:** the Ontology pane's **Load Drammar narrative
   (Sherlock)** button fills the editor with the bundled canonical Turtle +
   verified manifest pair of the `drammar-sherlock-v2` narrative ontology
   (22 intentional-agent classes, 33 properties with transitive `precedes`,
   symmetric `inConflictWith`, inverse pairs and the `intendsPlan` property
   chain) used by the [Drammar + Sherlock example](../../examples/drammar_sherlock/README.md).
   The manifest also restores the example's traversal (`contextualizing`)
   flags; leave **Traversal predicate IDs** blank to keep them. Preview, then
   publish it like any other release. The assets and their regeneration
   recipe live in `src/kg_onto_studio_full/assets/README.md`.
2. **Sources:** paste or open a local UTF-8 `.txt` or `.md` file and capture it.
   Unedited files retain their line-ending bytes. Select the captured source
   and a chunk under **Extract & review**.
3. **Real extraction & LLM providers:** install the backends you want. To
   enable them all:

   ```sh
   CUDA_VISIBLE_DEVICES="" uv run --locked --extra gliner --extra gliner-relex --extra ollama --extra openai --extra indexed kg-onto-studio-full
   ```

   In **Model settings**, add one or more named **LLM providers** (OpenAI-compatible
   endpoints such as local Strata or hosted OpenAI, or Ollama servers) backed by
   Synirmos's `LLMProviderFactory`. API keys are stored separately from provider
   metadata and are never returned in API responses, manifests, or logs. Use
   **Fetch available models** (either before or after saving) to query
   `GET /models` or `GET /api/tags` and pick chat and embedding models directly
   from the provider catalog without running inference. You can also configure
   GLiNER2.5, GLiNER-Relex, chat decoding options, and **Live JERE proposal
   limits** (default `max_tool_steps=10` dynamically injected into the prompt
   and `request_timeout_seconds=30.0`). When graph context sharing is not
   enabled for a JERE run, graph lookup tools are automatically omitted so the
   model only sees subject grounding tools. Live backends require explicit
   consent and never fall back to fixtures on failure.
4. **Review & entity linking:** inspect proposed entities, relations, and
   automated canonical-link proposals before approving. Use each entity card's
   **Canonical entity link** selector (and **Apply link changes** or submit
   directly on approval) to confirm a suggested link, pick another approved
   individual, or force minting a new entity. Deselect unsupported or incorrect
   candidates before approving (relations need both endpoints selected). For a
   short multi-section document, **Run extraction job over every passage**
   turns the whole source into a durable, resumable job: each run processes at
   most the **Passages per run** budget (1–65), checkpoints after every
    passage, and shows counts, the active stage and elapsed wait. Select any
    job to inspect it, even while another job is running. **Stop** lets the
    in-flight passage finish; **Resume** reuses durable results and retries
    eligible failures within their attempt budget, even after an app restart.
   With a live LLM provider, consent is required for every run and covers all
   its passages, and a proposer failure on one passage never discards
   proposals already staged for the others. Each passage stays a separate
   proposal with its own span, review, and publication. Use **Graph & search** and **Maintain** as in the
   walkthrough, and open the collapsible **Backend logs** drawer at the bottom
   of the page to inspect stage-contextualized execution logs
   (`studio.propose`, `extraction.jere`, `extraction.jere.tool`,
   `resolution.linking`, `publication`, `indexing.lancedb`,
   `retrieval.indexed`) filtered by stage or log level.
5. **Real ontology suggestions:** select a configured chat-capable LLM provider
   (OpenAI-compatible or Ollama), your captured source, and up to eight chunks
   in **Evolve ontology**, add an optional brief, and confirm the call.
   Synirmos checks suggestions against verbatim source evidence. Review every
   term before publishing a new release. An unsupported or ungrounded reply
   does not publish anything. The original namespace and release pins survive
   reviewed evolution.

### Optional indexed retrieval

Start with `CUDA_VISIBLE_DEVICES="" uv run --locked --extra indexed kg-onto-studio-full`,
adding `--extra openai` and/or `--extra ollama` for semantic embeddings. The
index is a derived read path, not part of extraction or publication:

1. Open **Index settings** (from the Workflow map or **Graph & search**). Pick
   an existing saved snapshot or **Current graph (save snapshot & build)** to
   automatically capture a snapshot and index it in one step. Choose **Exact
   cosine** or **Approximate (IVF_FLAT)**, then select offline hash fixture
   vectors (`32D`), a configured OpenAI-compatible or Ollama embedding provider
   from **Model settings**, or the legacy loopback Ollama port. For live
   embedding providers, leave **Vector dimension** blank to auto-detect the
   model's native dimension, or enter an explicit dimension if your model
   supports truncation. Build explicitly. For live embedding providers, confirm
   sharing the snapshot's indexed text with the selected server. A recipe's
   revision/digest and pin bind the generation; changing a recipe builds a new
   generation instead of overwriting the old one.
2. Back in **Graph & search**, pick an index generation and BM25, vector, or
   BM25 + vector (reciprocal-rank fusion). Multi-channel indexed retrieval seeds
   across passages, domain entities, and domain relations (reporting matched
   passages, entities, and relations in the search summary) and bridges active
   `ReviewedSameAs` merges when **Include declared inference** is enabled.
   Expand **Ranking and traversal
   limits** to tune result count, hybrid candidates per leg, hops and fanout.
   BM25 never calls the embedding server; vector and hybrid queries against a
   live embedding generation require separate consent (and verify installed
   digests for Ollama). Reference search remains available without an index.
   ANN can miss matches; exact mode is a better starting point for small demo
   snapshots.

The sidecar cannot be reused with a different pin. Queries never silently
rebuild the index or read current data. Existing default hash indexes remain
selectable without a rebuild or workspace migration.

## Verification

```sh
CUDA_VISIBLE_DEVICES="" uv run --locked --extra indexed --extra ollama --extra openai pytest -q
```

For the opt-in Chromium smoke test, start the app with a fresh disposable
`--data` directory and `--extra openai` to exercise parallel progress against
the test's local fake chat server. Run, from this directory:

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
  fixtures, not model quality evaluations. Real extraction, induction and live
  embeddings (OpenAI-compatible or Ollama) are opt-in and require explicit
  per-action consent. The app disables LangSmith tracing; it only sends
  passages/queries to the provider you explicitly select and consent to.
- The host issues a fixed local approved read grant. Proposals, entity link
  overrides, and ontology changes require separate review; there is no
  autonomous approval or Git/URL capture. Keep the server loopback-only; there
  is no hosted authentication or tenancy.
- This is a bounded single-user demo. The queue, candidate artifacts, catalog,
  staging journal and graph are separate stores; do not assume cross-store
  crash atomicity. Up to **two independent extraction jobs** can compute in
  parallel, with one in-flight passage per job. The graph/ledger writer remains
  serialized and the workspace lock is not held during inference. In explicit
  review mode, each job uses its saved graph pin. In opt-in auto-publication
  mode, a new passage captures a fresh approved scope once, then retries at
  that exact scope. Live resumes require fresh consent; changed extraction
  settings require a new job. The run budget limits passage claims, not time.
  Stop drains the current passage; Abort cancels pending work and gates later
  writes, but does not imply the provider stopped. Previously staged proposals
  stay visible. Old app-local job records are read-only; to continue an old
  unfinished run, submit a new job for its remaining `chunks`.
  **Breaking demo API:** use `POST /api/jobs/extract` instead of
  `POST /api/extract/jobs`; move status and controls to `/api/jobs`. For example,
  submit with `{"source_id": "…", "engine": "lexical", "chunks": [0, 1]}`
  and inspect `GET /api/jobs/{id}` or `GET /api/jobs/{id}/events?after=0`.
  `depends_on` optionally names prerequisite passages in earlier jobs, as in
  `[{"job_id": "…", "chunk": 0, "requires_output": true}]`. Use `POST`
  `/{id}/stop`, `/{id}/resume`, `/{id}/abort` or
  `/{id}/tasks/{task_id}/abort` under `/api/jobs`. Studio currently exposes only
  extraction submission; linking runs as a pipeline stage, not as a separate
  Studio job endpoint. Single-passage `POST /api/proposals` is unchanged.
  Synthesis remains unexposed here. See
  the [workflow notebooks](../../examples/onto_kg/README.md) for broader
  library examples.
- Rule packs (`/api/rules`) are read-time only: evaluation replays one pinned
  snapshot under fixed limits (at most 2,000 derived facts and 16 MiB of
  frozen source bytes) and never writes derived facts to the graph. Packs
  with typed rules (comparisons such as the bundled alibi preset) publish but
  are refused at point evaluation with a clear message until valid-time range
  evaluation is exposed; native epistemic/modal evaluation and synthesis
  remain out of scope here. The bundled preset assets are byte-checked
  against the `examples/drammar_sherlock` builders by regression test.
