# EPIC: Repository source adapters and language parsers

This roadmap covers provider-neutral repository analysis, remote-authoritative
Git and language-parser extensions. The document-first delivery track lives in
[EPIC_DECOUPLING.md](EPIC_DECOUPLING.md); its execution status is authoritative
for ONTO-KG. Completing document seams does not complete this wider roadmap.

## Current implementation

| Area | Available | Still planned |
| --- | --- | --- |
| Platform ports | Deployment-qualified identities, repository bindings, bounded raw evidence pages and platform envelopes in `platform_integrations/{models,interfaces}.py` | Typed cross-provider work-item events and downstream consumer migration (#20) |
| Hosting adapters | Operational GitHub capture in `sources/github.py` | GitHub migration behind the new ports; GitLab/Jira are explicit failing placeholders, not supported providers |
| Git | Explicit history selection and immutable-object analysis in `sources/git.py` | Separate remote capture authority from object reading; owned cache/drift policy and `repository_history/` extraction (#19) |
| Documents | Neutral capture, shared Markdown/plain-text parser, deterministic byte-mapped chunking, language-agnostic `ParserRegistry`/`LanguageEnricher`, version-addressed `FileVersion` graph, Python + TypeScript/JavaScript + Markdown enrichers, and unified structural `Ontology` packs | Optional Tree-sitter grammar plugins on top of `LanguageEnricher` |
| Graph | One neutral profile/mapper/writer path; repository mappings outside the backend | Provider-neutral identity/projection migration for remaining repository consumers (#20) |
| Linking/reporting | Neutral link values/scoring; explicit repository specializations and configurable predicates | Remove remaining GitHub DTO assumptions from consumers |
| Model/search adapters | [OpenAI and Ollama constructors, local hybrid index and bounded scoped graph bridge](../LLM_HYBRID_RAG.md) | Host revocation/retention; workload evaluation (#71). Selective reads shipped under #7. |

Old APIs may be removed once a more general replacement preserves capabilities.
Do not maintain parallel legacy implementations or compatibility-only shims.
Version changes are explicit; no silent reinterpretation or destructive
conversion of existing user stores is authorized.

## Responsibility boundaries

- **Core:** domain values, qualified identities, evidence, temporal semantics and
  small ports. No HTTP/Git/parser/backend imports.
- **Platform integrations:** endpoint behavior, credentials, request planning,
  captured responses and pure normalization. Never Git traversal.
- **Repository history (target):** remote capture and immutable commit/tree/blob
  reads. Never hosting work-item DTOs or PR/MR URL assumptions.
- **Parsing:** bytes and metadata to typed structures/source maps. No fetching,
  graph storage, target-code execution or arbitrary neighboring-file reads.
- **Processing:** normalized values and borrowed read ports. Storage owns graph
  mappings; provider-specific reference rules stay explicit specializations.
- **Runtime:** selects adapters, policy, clocks, budgets and resource lifetimes.
  **Reporting:** consumes read projections, never transport clients.

Create modules only when responsibilities move, not an empty directory tree.
The intended homes are `core/`, `platform_integrations/<provider>/`,
`repository_history/`, `parsing/`, `processing/`, `storage/mappings/`, `runtime/`
and `reporting/`. These are ownership directions, not guaranteed imports.

## Platform contracts

### Identity and associations

- A platform instance identifies a deployment/tenant, not a repository.
  External identity includes platform, scope, kind and string native ID.
- Repository identity is independent of client, checkout, branch or display URL.
  Repository/tracker associations are explicit; a Jira issue can relate to
  multiple repositories without changing identity or being duplicated.
- Preserve nested/self-hosted scopes and native project IDs. Renames keep
  identity; equal numbers across deployments or item kinds do not collide.
- PR/MR normalizes to one `ChangeRequest`, a specialized work item. Coalesce
  GitHub issue/PR endpoints; keep GitLab issue IID and MR IID distinct.
- Preserve native types/states, source timestamps, observation horizons, raw
  evidence and unavailable history. Missing edit history is not empty history.

### Capture and normalization

```text
explicit selection -> adapter request plan -> bounded fetcher
  -> immutable raw evidence -> pure normalizer -> typed domain records
  -> versioned event mapping -> replay/analysis/persistence
```

Existing small ports are `EvidenceFetcher.fetch_page`,
`PayloadNormalizer.normalize`, `PlatformIntegration` and
`GitHostingPlatform.resolve_repository`. Current envelopes do not yet make
all downstream event payloads portable.

Normalization performs no I/O, pagination or hidden parent/commit lookups.
Runtime owns total request/item/page/byte/retry budgets and checkpoints;
continuations are opaque and replay retains request/continuation context.
Distinguish denied, unavailable, unsupported, budget-limited and empty outcomes.

Keep credentials out of IDs/logs/evidence/cache keys. Separate identity URLs
from request URLs; validate origins/redirects before forwarding credentials.
Rate-limit and endpoint semantics stay adapter-owned even when transport is shared.

Reference codecs are independent of transport: GitHub `#123`, GitLab `!123`,
Jira keys and source links resolve only against known in-scope identities.
Bare references require an explicit scope; forks remain distinct repositories.
Textual references do not prove undiscovered objects or resolution intent.

## Remote-authoritative Git target (#19)

The current local-checkout path is not yet this target. Standalone local text
capture is a separate source, not a repository-authority fallback.

1. Resolve permitted repository bindings and capture selected remote ref targets
   to full object IDs, with source, observation time, completeness and budget state.
2. Fetch selected/reachable objects into a tool-owned bare cache with bounded
   deepening. Verify arrival; repository hooks/config/filters are not executable
   trusted configuration.
3. Re-observe refs as required to detect movement. Retry within the same budget
   or fail strict capture; pin analysis to the accepted immutable capture.
4. Select ancestry, boundary trees, blobs and diffs without hidden fetches.
   Missing/shallow history remains explicit coverage, never an expanded selection.
5. Capture hosted work-item/review observations separately. Git and hosting APIs
   have no shared atomic snapshot; retain capture intervals and mismatches.

If accepting a checkout as a cache, verify it against remote capture. Reject
ahead/behind/divergent refs, dirty state and missing mappings in strict mode;
never stash/reset/clean the user's work. Local branches, `HEAD`, worktrees and
cached-but-unselected objects are not remote truth. Scratch worktrees are only
derived execution resources pinned to selected IDs.

Offline replay is dated captured evidence, not a current remote observation.
Incomplete ref listings do not establish deletion; current complete absence
does not establish a historical deletion timestamp. Branch containment is
reachability from captured tips, not universal past branch reconstruction.

Keep capture, object-read and selection ports separate. Avoid new fixed SHA-1
assumptions: carry object-format metadata. Test roots, merges, renames,
submodules, LFS/binary inputs, forks and missing objects explicitly.

## Parser extension target

**S2B/C adapter path (#157):** `synirmos.parsing.python.enrich_python` emits
`File → DEFINES → Class/Function/Method` structure, scoped syntactic import
references and UTF-8 docstring literal spans on a single captured AST. The old
repository report shares the AST decoder/byte-coordinate helpers. Imports are
not resolved by loading modules. `parsing.structural` accepts explicit relative
path listings, captured Markdown and selected rows (unresolved foreign keys are
reported). `parsing.git.enrich_git_changes` accepts captured comparison records;
it never fetches or diffs again. `first-parent`, `other-parent`, `explicit-base`
and `root-empty-tree` describe comparison kind; the actual parent SHA is kept.
The S0 merge fixture exercises the renamed Python file and the independent
deletion. Package branches, tags and GitHub capture contracts are unchanged.

### S2A: contribute known structure without storage mappings

For structure-aware formats prefer a **joint parser-enricher**. Call
`parse_enriched(source, parser, source_instance=..., revision_id=...)` from
`synirmos.enrichment`. The callable `parser(source, out)` gets the original object
and emits entities, relations and optional passages as it reads. A Git comparison,
cursor or listing needs no text or document. The caller selects, bounds and owns
the source, supplies stable observation keys (including parent for a comparison)
and closes any resources. The runner does not materialize or retry the input.
The callable returns `None`; the runner returns the batch.

For a `CapturedDocument` use `parse_enriched(captured, parser)`; its identity
comes from the verified revision and `source.data` supplies the original bytes.
A plain text parser can still use `ParsedDocument`.
`uv run python -m examples.onto_kg.joint_parser` demonstrates one traversal of a
synthetic PDF layout. `out.native_passage` keeps rendered table text with its
item locator and metadata, including page, bounds and coordinate origin. It does
not claim the rendered string occurs in the PDF bytes. A Docling adapter can
perform its conversion once inside this callable. Native evidence remains distinct
from exact original byte spans. Joint parsing is independent of the legacy
`ingest_document(parser=...)` interface; direct persistence is S3.

An independent collector remains available for non-parser inputs. Try
`uv run python -m examples.onto_kg.custom_enrichment` for a native listing.
For a captured document, call `Enricher.for_document(revision, data)` and use
original `SourceSpan` values as evidence and for `passage(span, owner=...)`.
For native records pass the stable source and observation IDs to the constructor
and native evidence keys to `entity` and `relate`. Evidence keys identify records
within that observation; the caller owns their authenticity and retention.

Declare owners and endpoints first. Entity keys are qualified by source and
label; use document-qualified keys for local symbols. Edge IDs identify supports
within an observation. Identical contributions are idempotent; conflicting values
fail. `finish()` snapshots detached metadata and contributions in admission order.
`parse_enriched` returns the admitted prefix with diagnostics on output exhaustion.
Standalone collectors raise `EnrichmentLimit`; call `finish()` for the prefix. Never
infer deletion from a partial batch. Limits bound admitted rows and their summed
JSON byte lengths, not input bytes, peak memory or CPU. No persistence, approval
or change to existing mapper IDs is implied. S2B/C produce adapter outputs and
S3 maps contributions to the graph.

Shared document parsing is implemented; Python AST extraction remains repository
specialized. The wider target separates detection, pure parsing, parse caching
and snapshot assembly.

- Input: captured bytes/digest, path/media/encoding/language hints and limits,
  not a repository/HTTP client or DB handle.
- Descriptor: parser/backend/config version, supported dialects and explicit
  symbol/import/section/reference capabilities. Detection does not imply support.
- Output: typed structures, diagnostics/coverage and half-open original-byte spans;
  transformed or embedded text needs explicit source maps.
- Cache: content, dialect, parser/backend/config and limits. Reuse parsed content
  without losing commit/path provenance or accepting an invalid truncated result.
- Selection: explicit ordered registration; ambiguous matches/missing plugins
  fail clearly, never depend on import order or auto-execute installed plugins.
- Safety: no imports/builds/execution of indexed code; native parser crashes and
  hard time/RSS guarantees require process isolation.

Extract existing Python/Markdown capabilities first; prove extensibility with
one optional second-language adapter (TypeScript/JavaScript is a candidate),
not many shallow stubs. Document chunking uses the existing bounded LangChain
adapter; core contracts never expose framework types.

## Phases and acceptance

| Phase | Delivery | Depends on | Gate |
| --- | --- | --- | --- |
| P0 | Platform interfaces/envelopes and unsupported-provider markers (implemented) | — | Qualified IDs, URL hygiene, bounded requests, explicit placeholder failures |
| P1 | Neutral domain records, associations, config/selection and capability/error contracts | P0 | Cross-host/kind collisions ruled out; multi-repository tracker identity; explicit persisted-ID decisions |
| P2 | GitHub transport/DTO/fetcher/normalizer/reference split | P1 | Recorded offline replay; model-free adapter contracts; normalization has no I/O; retry budgets preserved |
| P3 | Remote capture and `repository_history` | P1 | Movement/stale refs/missing objects/drift and offline semantics tested with synthetic remotes |
| P4 | Neutral mapping/linking/labeling/inspection/orchestration consumers | P2, P3 | No provider DTOs/hardcoded provider IDs; evidence/horizons and tested identity migration |
| P5 | Parser contracts, detector/cache and Python/Markdown/snapshot split | P3 | Capability goldens, pure no-Git/HTTP/DB tests, mixed routing/cache invalidation |
| P6 | One optional second-language adapter | P5 | Installs/registers without changes to runtime, Git, provider, storage or reporting |
| P7 | GitLab MR/work-item adapter | P4 | Shared contracts, nested/self-hosted scopes, no downstream provider edits |
| P8 | Separately scope Jira association/discovery | P4 | Tenant/project identity and requirements agreed before implementing |

P2/P3 can proceed independently after P1. Document-first subsets of P1/P4/P5
do not wait for this entire sequence or establish its completion. GitLab/Jira
implementation is not current ONTO-KG scope.

## Migration and quality gates

Version config/events/IDs/parser caches/jobs independently. Re-normalize captured
raw evidence into a new stream; do not rewrite journals or reference artifacts
to hide drift. Recapture/reproject to separately selected stores with explicit
manifests and diagnostics for unsupported versions; no compatibility-only engine.

Use synthetic domain/collision fixtures, fake transports/recorded payloads,
temporary Git remotes, pure parser goldens and real adapter contract suites.
Test permissions, pagination, limits, Unicode maps, missing history, corrections,
duplicate delivery, restart budgets, resource cleanup and installed-wheel imports.
Live services remain opt-in. Enforce dependency rules recursively.

`uv run python scripts/check.py` remains the shared gate: Ruff, 90% combined
coverage, example/notebook checks, recursive metrics, build and wheel smoke.
Complexity ceiling is 30 for existing functions, with smaller new units preferred.
Follow the [GestaltDB scale review](../GESTALTDB_SCALE_REVIEW.md) for native reuse
and physical-limit boundaries; capability presence is not integrated behavior
or a measured deployment SLO.
