# tf_gnns reference workload

This example analyzes a pinned two-day slice of
[`mylonasc/tf_gnns`](https://github.com/mylonasc/tf_gnns) using the installed
Synirmos library. Its selection, scripts, recordings, and reports are owned by
this directory, not by the library. No `tf_gnns` Python package is required and
target repository code is never executed.

## Setup

Run these commands from the Synirmos project root:

```bash
uv sync --locked --dev
git clone https://github.com/mylonasc/tf_gnns.git data/tf_gnns
uv run pytest examples/tf_gnns/tests
```

The clone is an explicit network operation. Ensure it contains the anchor in
[`config.toml`](config.toml); the example does not fetch history implicitly.
The offline regression test uses only the checked-in GitHub evidence and does
not require this clone, credentials, or network access.

## Inspect the recorded evidence

```bash
uv run python examples/tf_gnns/runbook.py \
  --checkout data/tf_gnns \
  --cache examples/tf_gnns/tests/data \
  --output examples/tf_gnns/output/inspection
```

`--cache` is the directory containing `github/`. The runbook makes no GitHub
or LLM calls. Outputs are written to the supplied directory rather than
overwriting the historical artifacts.

## Interactive viewer export

Build a self-contained offline viewer for the same pinned slice:

```bash
uv run python examples/tf_gnns/build_viewer.py \
  --checkout data/tf_gnns \
  --cache examples/tf_gnns/tests/data \
  --output examples/tf_gnns/output/viewer
```

This reuses the runbook collection pipeline (`pipeline.py`: explicit checkout
plus recorded evidence, no network or model calls) and writes
`viewer.json` (bounded deterministic payload) plus `viewer.html` (pan/zoom,
kind and relation filters, text search, time-window control, click-to-focus
details with evidence and source links; no CDN). Nodes cover commits, files,
snapshots, sections, code symbols, imports, work items, labels, branches,
topics, and the repository root; edges cover structural history, provider and
textual links, and topic assignments. Subject aliases such as
`workitem:github:11` resolve to their canonical work-item node with the alias
recorded on the edge. Truncated categories are reported as omissions in the
payload footer, and historical `artifacts/` are never rewritten.

## Evaluate and resume

```bash
uv run python examples/tf_gnns/evaluate.py \
  --checkout data/tf_gnns \
  --cache examples/tf_gnns/tests/data \
  --output examples/tf_gnns/output/evaluation
```

The default is offline and makes no model calls. Reuse the same output path to
resume checkpointed stages. For an explicitly online run, add `--online` and
use a writable cache such as `data/tf_gnns-cache` rather than changing the
checked-in recordings. `GITHUB_TOKEN` is optional for public data, subject to
rate limits. `--llm` opts into a hosted OpenAI request and requires the `openai`
extra (`uv sync --extra openai`), `OPENAI_API_KEY`, and consent to send the
selected public repository evidence to that provider.

`--config` can select a different configuration; it defaults to this example's
`config.toml`. Checkout, cache, and output paths are command-line inputs, never
hardcoded workspace paths.

The graph stage uses the shared neutral writer in `graph-neutral-v2`, not the
superseded `graph` store. It persists two bounded, fingerprinted
`*-projection-v2.json` captures (16 MiB serialized each). After interruption it
replays that frozen evidence without re-reading mutable branches or API values;
committed prefixes are idempotent. Preserve incomplete/uncheckpointed captures
and start a fresh output directory when requested—nothing is silently converted
or overwritten. See [migration notes](../../docs/STORAGE_PROFILES.md).

## Historical artifacts

[`artifacts/`](artifacts/) contains the original report, SVG, evaluation, and
run manifest. These capture an earlier run and are not rewritten during tests;
their hashes, timestamps, configuration fingerprints, and software versions are
historical provenance, not descriptions of the current checkout. The
[original design](DESIGN.md) retains the initial workload and implementation
tracking references. This bounded workload does not establish full-history
coverage or general model accuracy.
