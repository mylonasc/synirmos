# Repository intelligence: `tf_gnns`

Give an agent three local tools: **search** code and docs, **follow** typed graph
edges, and **read** the exact lines behind a result. The CLI returns JSON and
uses lexical ranking and bounded graph traversal. It does not need `tf_gnns`
installed, a GPU, a model service, or GitHub credentials for the public clone.

Prefer a browser? Open the same snapshot in the standalone
[Repository Intelligence app](../../apps/repo_intelligence/README.md).

## Build one snapshot

From the Synirmos checkout, with Git, `uv`, and `jq`:

```bash
demo=$(mktemp -d "${TMPDIR:-/tmp}/synirmos-tf-gnns.XXXXXX")
git clone --depth=1 --no-checkout https://github.com/mylonasc/tf_gnns.git "$demo/repo"
snapshot="$demo/index"
repo_demo() { uv run --extra rag python -m examples.onto_kg.repo_demo "$@"; }
repo_demo build "$demo/repo" "$snapshot" --ref HEAD
```

The build prints the resolved SHA, coverage gaps, and node/edge/passage counts.
Pass `--progress` to stream structured per-file and index-sync progress lines to
`stderr` while keeping `stdout` valid JSON (in Python, pass `on_progress=` to
`build(...)`, `kb.ingest_many(...)`, `kb.ingest(...)`, or `kb.sync_index(...)`;
see [progress reporting](../../docs/PROGRESS_REPORTING.md)).
The verified `main` snapshot was [`86e3c0db`](https://github.com/mylonasc/tf_gnns/commit/86e3c0db83fa290d25169817423b9fd308ba058c):
90 selected files and 632 passages, with no selected-file gaps. Newer commits
may move the lines or change the graph. Keep the clone to render citations and
read pinned blobs; changing its checked-out files does not affect the results.

## Try three agent calls

1. **Which implementation files does the Sphinx model reference cover?** Find
   the heading, then follow its documented edges. Unlike a text match, each edge
   has evidence at the directive and lands on the exact target file version.

   ```bash
   repo_demo search "$snapshot" 'High-level models' --kind docs --path docs/api/models.rst > "$demo/docs.json"
   section=$(jq -er '.entities[] | select(.name == "High-level models") | .id' "$demo/docs.json")
   repo_demo related "$snapshot" "$section" --predicate DOCUMENTS | jq '
     [.relations[] | select(.predicate == "DOCUMENTS")] as $links
     | [$links[].citation_ids[]] as $ids
     | {modules: [$links[].properties.module],
        citations: [.citations[] | select(.evidence_id as $id | $ids | index($id)) | .source]}'
   '
   ```

   At the verified SHA this finds `tf_gnns.models.graphnet` and
   `tf_gnns.models.gcn`, grounded at `docs/api/models.rst:4` and `:9`. An agent
   can take a returned file ID and call `related --predicate DEFINES` to explore its symbols.

2. **Where is the GCN degree normalization implemented?** Search for an
   identifier used in a function body, not just the name of a documented symbol.

   ```bash
   repo_demo search "$snapshot" inverse_sqrt --kind code --path tf_gnns/models/gcn.py > "$demo/code.json"
   jq '.passages[] | select(.metadata.kind == "code-body") | {text, citation_ids}' "$demo/code.json"
   ```

3. **Check a source window before answering or editing.** Open an inclusive
   line range by `path`, `start_line`, and `end_line` from a citation (at most 80
   lines per call). For example, inspect the region around the normalization:

   ```bash
   repo_demo read "$snapshot" tf_gnns/models/gcn.py 34 47
   ```

## What runs underneath

- `GitHistory` reads a selected Git tree without checking out or executing its
  contents. Only supported, non-hidden UTF-8 files are selected. The demo
  reports selected paths it could not parse or read; unsupported paths are counted.
- `ParserRegistry` reuses the built-in Markdown and JS/TS parsers. The custom
  Python adapter keeps AST structure and adds ordered, byte-grounded body
  chunks using `LangChainChunker`. The small RST parser recognizes underlined
  headings and literal, unambiguous root-relative `automodule` declarations;
  it does not run Sphinx or resolve general imports.
- New builds link explicit Markdown/RST symbol tags to unique definitions via
  `MENTIONS_SYMBOL`. Ambiguous names remain unlinked; qualified tags can resolve
  them. Code symbols carry their path, language, start line and qualified name;
  link edges retain the tag, document path, target path and byte evidence.
- `KnowledgeBase` persists explicit file versions, definitions, sections, and
  `DOCUMENTS` edges. Synirmos ranks and traverses bounded results; the demo maps
  existing byte spans to GitHub line links and marks budget cuts in diagnostics.
- This replaces hand-assembled capture dictionaries for this example, not the
  generic [multi-language example](multilang_repository.py). Build a new
  directory for each commit. Shared-workspace ref scoping is [#214](https://github.com/mylonasc/synirmos/issues/214);
  PRs/issues, notebook indexing, and general module resolution are not included.

## Agentic QA from the terminal

Build a new snapshot for symbol linking and the guarded Cypher tool; existing
snapshots remain browsable. With an OpenAI-compatible chat provider configured
as in the [app README](../../apps/repo_intelligence/README.md), run:

```bash
uv run --locked --extra rag --extra openai python -m examples.onto_kg.repo_demo_qa \
  "$snapshot" 'Where is GraphNetMLP implemented and documented?' \
  | jq '{answer, tools: [.tool_calls[] | {name, arguments, status}]}'
```

The agent can use filtered LanceDB hybrid search, exact symbol or docs-link
queries compiled to parameterized read-only Cypher, a cited graph neighborhood,
and a pinned source reader. Text-to-Cypher supports three query shapes, not
arbitrary Cypher. To use semantic dense vectors, pass `--embedding-model` at
build time; the default local hash vectors require no embedding credentials.
