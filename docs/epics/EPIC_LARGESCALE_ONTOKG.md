# Epic: Large-Scale Ontologies, Hybrid TBox+ABox Search & Agentic Extraction Loops

**Parent:** [#218](https://github.com/mylonasc/synirmos/issues/218) · `epic` · `area:architecture` · `onto`  
**Integration branch:** `largescale-ontokg` (branched from `main` at `53c3650`, following merged [#154](../EPIC_PRIORITY_ARCH_SIMPLIFICATION.md))  
**Running domain benchmark:** [Plant Ontology (Planteome/plant-ontology)](https://github.com/Planteome/plant-ontology) (~2,027 classes) + open-access plant biology literature (PMC + Wikipedia)

---

## 1. Problem Statement & Core Constraints

Synirmos's `#154` / `#241` architecture centers on a single embedded workflow (`KnowledgeBase`, `Ontology`, `Pipeline`, `RetrievalContext`) with opt-in lifecycle staging (`kb.staging`, `synirmos.staging`). However, **large open-world ontologies (1,000s–50,000+ classes/properties)** and **large ingested knowledge graphs (100,000+ entities/relations/passages)** expose hard structural bottlenecks across four layers:

| Layer | Current Bottleneck | Affected Files |
| --- | --- | --- |
| **Ontology ingestion & storage** | `Ontology.load()` caps at 1 MiB / 10k triples; `RDF` rejects OWL existential restrictions (`ObjectSomeValuesFrom`) used by OBO/OWL ontologies; no OBO 1.4 parser; `LocalOntologyDefinition` packs the full release JSON into one node | `ontology.py`, `processing/ontology/rdf.py`, `storage/mappings/local_ontology.py` |
| **Compilation & retrieval overhead** | `OntologyRegistry.allowed_classes_for()` recomputes `subclasses_of()` per property; `retrieval/reasoning.py` re-runs full `validate_release()` on every query | `processing/ontology/registry.py`, `processing/ontology/compiler.py`, `retrieval/reasoning.py` |
| **Monolithic extractor binding** | `Pipeline` passes the entire `ExtractionSchema` per passage; `GlinerExtractor`/`GlinerRelexExtractor` bind all labels in `__init__` (swamping the 1024-word window); `JereExtractor` flattens all class/predicate IDs into the system prompt with no definitions and zero ontology tools; `validate_proposal()` / `publish_approved()` tie admissibility strictly to one monolithic `schema_fingerprint` | `pipeline.py`, `extraction/gliner.py`, `extraction/gliner_relex.py`, `extraction/validation.py`, `processing/agentic/jere_extractor.py`, `processing/agentic/prompts.py`, `runtime/publication.py` |
| **Large-graph ABox & hybrid index limits** | `LanceDBHybridIndex` hardcodes ABox-only `ItemKind` (`entity`/`relation`/`chunk`) and `_MAX_ITEMS = 100_000`; `graph_hybrid.py` excludes all `Ontology*` nodes; `prior_context.py` (`context="graph"`) does full-graph reads; `ScopedGraphCandidates._ensure_adjacency()` loads all `relation_metadata()` into Python dicts; `run_incremental_sync()` re-projects the full graph via `indexer.prepare()` | `embeddings/hybrid.py`, `integrations/lancedb.py`, `retrieval/graph_hybrid.py`, `extraction/prior_context.py`, `storage/hybrid.py`, `storage/index_sync.py` |

### Binding Design Principles

All changes preserve the core Synirmos invariants in `AGENTS.md`:

1. **Prioritize architectural decoupling first:** Fix blocking contracts (authoritative schema vs. working vocabulary, weight-sharing extractors, generalized hybrid index, non-scanning ABox reads) before building agentic loops on top.
2. **Reuse what exists; avoid parallel pipelines (`#177`):** Reuse `LanceDBHybridIndex` (BM25 + dense vector + RRF + IVF_FLAT ANN), `GestaltDB`, `GlinerExtractor`, `GlinerRelexExtractor`, and `ExtractionCandidates` / `validate_proposal`. Retire superseded one-off scaffolding once replacements reach parity.
3. **Strict separation of TBox vs. ABox authority:** The ontology index is an immutable, rebuildable sidecar keyed by `(ontology.fingerprint, embedding_fingerprint, projection_spec)` — usable standalone without GestaltDB commits. The ABox index remains commit- and scope-pinned. Neither LanceDB index is authoritative identity or approval.
4. **Deterministic structure & ontology first:** Parser-emitted structure (`Enricher`), exact glossary/CURIE hits, and prior-linked entity classes seed search and constrain loops before spending LLM or encoder tokens.
5. **Simple, bounded LangChain agentic loops:** Replace monolithic single-shot extraction + separate post-hoc linking with small, bounded LangChain (`langchain` / `langgraph` `>=1.0,<2`) loops over a unified hybrid + graph search tool. Agents propose and link conservatively (`ApprovalStatus.PROPOSED`); byte grounding, full-ontology schema validation, and governed publication remain deterministic downstream gates.
6. **Zero overhead for small local workflows:** Default `FullOntologySelector` and model-free deterministic ingestion remain unchanged — no embeddings or ontology index required unless opted in.

---

## 2. Target Architecture

```mermaid
flowchart TD
    subgraph TBox["Ontology Layer (Immutable per ontology.fingerprint)"]
        O["Ontology (OBO 1.4 / OWL-RDF / JSON / Dict)"] --> AUTH["Authoritative Schema & Cached TBox Graph / Reasoning Index"]
        O --> TIDX["Optional OntologyHybridIndex (LanceDB: BM25 + Dense + TBox Facets)"]
    end

    subgraph ABox["Knowledge Graph Layer (Commit- & Scope-Pinned)"]
        G[("GestaltDB (Authoritative Graph + Delta Cursor)")] --> GIDX["ABox LanceDB Index (Incremental Delta Sync + ANN)"]
    end

    subgraph Unified["Unified Hybrid + Graph Search API (Read-Only + Exposure Receipts)"]
        TIDX --> UAPI["KnowledgeSearchService"]
        AUTH --> UAPI
        GIDX --> UAPI
        G --> UAPI
    end

    subgraph Ingestion["Acquisition & Agentic Extraction / Linking"]
        SRC["Sources (Docs, PMC Papers, Wiki, Code)"] --> ENR["Enricher (Deterministic Structure + Hints)"]
        ENR --> SEL["OntologySelector (Deterministic Seeds + Hybrid TBox Search + Closure)"]
        UAPI --> SEL
        SEL -->|"OntologySlice (bounded sub-schema + vocab)"| FAST["GLiNER / GLiNER-Relex (.with_vocabulary, shared weights)"]
        ENR --> LOOP["LangChain Agentic Loop (Extract + Map Ontology + Disambiguate/Link)"]
        FAST -.->|"Optional fast span proposals"| LOOP
        UAPI <-->|"search_ontology / get_ontology_term / search_graph / get_graph_entity"| LOOP
        LOOP -->|"ExtractionCandidates + LinkSuggestions"| VAL["Deterministic Gate: Byte Grounding + Full Authoritative Schema + Exposure Check"]
        AUTH --> VAL
        VAL -->|"Repair feedback (bounded retries)"| LOOP
        VAL -->|"Admitted PROPOSED facts + supports"| G
    end
```

### Unified Hybrid + Graph Search API Contract

Both **ontology mapping** (TBox) and **entity disambiguation / linking** (ABox) consume one coherent, read-only search service — directly usable in Python and exposed verbatim as bounded LangChain `StructuredTool`s:

| Method / Tool | Target | Mechanism | Returns |
| --- | --- | --- | --- |
| `search_ontology(query, *, mode="hybrid", term_kinds=..., branches=..., hops=1, relations=("is_a","part_of","develops_from"), top_k=10)` | TBox | BM25 (name, synonyms, natural phrases) + Cosine vector (definitions, hierarchy) + bounded TBox graph expansion | Ranked ontology terms (canonical ID, CURIE/xref, name, synonyms, definition) + TBox neighborhood + optional self-consistent `OntologySlice` |
| `get_ontology_term(term_id, *, ancestors=True, children=False, relations=True)` | TBox | O(1) indexed lookup on `Ontology` / TBox graph | Exact term record, hierarchy path, domain/range/attributes, and OBO/RO links |
| `search_graph(query, *, mode="hybrid", entity_types=..., include_subclasses=True, filters=..., hops=1, top_k=10)` | ABox | Pinned LanceDB hybrid search + SQL filter pushdown + bounded native/indexed adjacency expansion + ID hydration | Scoped ABox entities, relations, passages, aliases, and citations |
| `get_graph_entity(entity_id, *, hops=1, predicates=...)` | ABox | Exact pinned ID read + bounded neighbor lookup | Entity properties, aliases, types, supporting citations, and local neighborhood for disambiguation |
| `search_context(query, *, ontology_top_k=10, graph_top_k=5, ...)` | Both | Computes **one** query embedding, searches TBox + ABox in parallel, cross-seeds TBox with retrieved ABox entity classes | Joint `UnifiedSearchResult` + explicit `ExposureReceipt` (TBox slice + ABox versions) |

---

## 3. Running Example & Benchmark: Plant Ontology + Plant Biology Corpus

To validate real-world scale (~2,000+ ontology classes, deep hierarchies, synonym richness, and cross-document entity/term disambiguation), every stage from L0 onward builds against one concrete benchmark under `examples/plant_ontology/`:

### 3.1 Ontology Source
- **Repository:** [https://github.com/Planteome/plant-ontology](https://github.com/Planteome/plant-ontology)
- **Official Release PURLs (pinned by release tag + SHA-256 in the fetch script):**
  - Primary (OBO 1.4): `http://purl.obolibrary.org/obo/po.obo` (~2,027 classes across *Plant Anatomical Entity* and *Plant Structure Development Stage*, rich `EXACT`/`RELATED`/`NARROW`/`BROAD` synonyms, definitions, and OBO RO relations: `is_a`, `part_of` [`BFO:0000050`], `develops_from` [`RO:0002202`], `has_part`, `participates_in`, `adjacent_to`)
  - Parity target (OWL): `http://purl.obolibrary.org/obo/po.owl`
  - Compact subset: `http://purl.obolibrary.org/obo/po/subsets/po-basic.obo`
- **Synthetic Scale Extension (Stress Probe):** Programmatic composition of PO + deterministic synthetic branches at **25,000–50,000 classes** to prove O(log N) / sub-linear indexing, loading, and search behavior beyond PO's ~2k terms.

### 3.2 Document Corpus (Explicit Fetch, Offline-Cacheable, Never Hidden Crawling)
An explicit acquisition script (`examples/plant_ontology/fetch_corpus.py`) downloads pinned snapshots into a local `.cache/` directory (ignored by Git), while a compact, license-clean frozen subset lives in `tests/fixtures/plant_ontology/` for deterministic offline CI:

1. **Tier 1 — Wikipedia Articles (CC BY-SA 4.0, Markdown + internal wikilinks for structural enrichment):**
   - `Plant_anatomy`, `Plant_morphology`, `Meristem`, `Vascular_tissue`, `Flower`, `Leaf`, `Root`, `Arabidopsis_thaliana`
   - Tests deterministic section/wikilink structure alongside prose containing ambiguous anatomical terms (*floral meristem* vs. *inflorescence meristem*, *vascular cambium* vs. *procambium*, *pericarp* / *endocarp* / *carpel* `part_of` *flower*).
2. **Tier 2 — Open-Access PubMed Central Papers (PMC OA full text / JATS XML / PDF via Docling):**
   - **`PMC3583023`** — Cooper et al. (2013), *"The Plant Ontology as a Tool for Comparative Plant Anatomy and Genomic Analyses"*, *Plant and Cell Physiology* (DOI `10.1093/pcp/pcs163`) — gold-standard PO term-mapping anchor across species and developmental stages.
   - **`PMC11062442`** — *"Reflections on the ABC model of flower development"* (2024, PMC Open Access JATS XML) — floral meristem identity, sepal/petal/stamen/carpel whorls, and `develops_from` / `part_of` progressions (replacing scanned 1990 `PMC159928` which lacks OA JATS XML).
   - **`PMC7216077`** — *"Regulation of Shoot Apical Meristem and Axillary Meristem Development in Plants"* — dense gene/hormone/meristem relations testing cross-entity disambiguation.
   - **`PMC11878784`** — *"Modeling Arabidopsis root growth and development"* — fine-grained root apical meristem zoning (*quiescent center*, *meristematic*, *elongation*, *differentiation* zones).

---

## 4. Stage Dependencies & Delivery Roadmap

Stages are ordered **architecture-first**: unblock contracts and large-scale storage/indexing before adding search tools and agentic loops. Each stage ships focused tests, measurable evidence, and an incremental update to the Plant Ontology running example.

| Stage | Prerequisites | Focus | Primary Deliverable |
| --- | --- | --- | --- |
| **L0** [#219](https://github.com/mylonasc/synirmos/issues/219) | None | Plant Ontology corpus, gold fixtures & scale baselines | `examples/plant_ontology/fetch_corpus.py`, CI fixture subset, baseline failure & cost report |
| **L1** [#220](https://github.com/mylonasc/synirmos/issues/220) | L0 ([#219](https://github.com/mylonasc/synirmos/issues/219)) | **Architectural decouplings** (contracts, caching, storage, extractor weights) | Decoupled `OntologySlice` vs. authoritative schema, O(N) compiler/cached reasoning, chunked local ontology store, weight-sharing `.with_vocabulary()` |
| **L2** [#221](https://github.com/mylonasc/synirmos/issues/221) | L1 ([#220](https://github.com/mylonasc/synirmos/issues/220)) | **Large-ontology ingestion** (OBO 1.4 + streaming OWL/RDF) | `processing/ontology/obo.py`, OWL existential relation extraction, full `po.obo` / `po.owl` ingestion into `Ontology` & `KnowledgeBase` |
| **L3** [#222](https://github.com/mylonasc/synirmos/issues/222) | L1 ([#220](https://github.com/mylonasc/synirmos/issues/220)), L2 ([#221](https://github.com/mylonasc/synirmos/issues/221)) | **Generalized LanceDB engine & `OntologyHybridIndex`** | Multi-profile `LanceDBHybridIndex`, standalone content-addressed TBox hybrid index over Plant Ontology |
| **L4** [#223](https://github.com/mylonasc/synirmos/issues/223) | L3 ([#222](https://github.com/mylonasc/synirmos/issues/222)) | **Unified TBox+ABox Hybrid+Graph Search API & ABox scale fixes** | `KnowledgeSearchService` (TBox+ABox), delta-based ABox `sync_index()`, indexed adjacency & non-scanning prior context |
| **L5** [#224](https://github.com/mylonasc/synirmos/issues/224) | L3 ([#222](https://github.com/mylonasc/synirmos/issues/222)), L4 ([#223](https://github.com/mylonasc/synirmos/issues/223)) | **`OntologySelector` seam & sliced GLiNER / GLiNER-Relex** | `HybridOntologySelector` in `Pipeline`, per-passage sliced GLiNER/Relex on Plant Ontology corpus |
| **L6** [#225](https://github.com/mylonasc/synirmos/issues/225) | L4 ([#223](https://github.com/mylonasc/synirmos/issues/223)), L5 ([#224](https://github.com/mylonasc/synirmos/issues/224)) | **Simple LangChain agentic loops** (extraction + ontology mapping + linking) | Composable LangChain/LangGraph loop over unified search tools + optional GLiNER pre-pass + deterministic validate/repair gate |
| **L7** [#226](https://github.com/mylonasc/synirmos/issues/226) | L6 ([#225](https://github.com/mylonasc/synirmos/issues/225)) | **End-to-end Plant Ontology showcase, scale gates & `#177` cleanup** | Runnable notebook/CLI demo, 25k-TBox / 100k-ABox stress suite, retire superseded monolithic paths |

---

## 5. Detailed Stage Plans & Measurable Milestones

### L0 — Plant Ontology Corpus, Gold Set & Scale Baselines

**Goal:** Establish reproducible offline + full-scale Plant Ontology benchmarks and record current failure modes before modifying architecture.

**Work items:**
- [x] Write explicit acquisition script `examples/plant_ontology/fetch_corpus.py` downloading pinned `po.obo`, `po.owl`, the 8 Wikipedia articles (via MediaWiki API / Markdown), and the 4 PMC OA papers (via EuropePMC OA JATS XML API) with SHA-256 verification into a git-ignored local cache.
- [x] Curate a compact deterministic offline CI fixture (`tests/fixtures/plant_ontology/`):
  - 176-term connected Plant Ontology slice (`po_slice.json` & `po_slice.obo`) + 12 annotated excerpts (`excerpts.json`) with ground truth (`gold.json`):
    1. **Ontology term mapping gold:** 60 mention → `PO:*` mappings (20 exact, 20 synonym, 20 paraphrased).
    2. **Relation extraction gold:** 40 grounded `(subject, predicate, object)` triples (`part_of`, `develops_from`, `participates_in`, `adjacent_to`) with verbatim quotes.
    3. **Cross-document entity linking gold:** 30 mentions across excerpts testing new, exact reuse, alias linking, and intentional ambiguity preservation.
- [x] Record baseline measurements in `docs/L0_LARGESCALE_BASELINES.md` (with historical L0–L6 review notebooks consolidated into [examples/onto_kg/notebooks/15_plant_ontology_end_to_end.ipynb](../../examples/onto_kg/notebooks/15_plant_ontology_end_to_end.ipynb) after merge):
  - `Ontology.load(po.obo / po.owl)` failure modes + OWL `ObjectSomeValuesFrom` rejection + `>1 MiB` refusal.
  - Compilation time & memory + per-query reasoning overhead at 50 / 200 / 1,000 / 2,000 classes.
  - GLiNER-Relex window saturation (8.9% → 782.3%) and JERE prompt blowup (544 → 8,464 est. tokens) at 20 / 100 / 500 / 2,000 classes.
  - ABox `prior_context` (`graph` vs. `hybrid`), `ScopedGraphCandidates` full edge scans, and 1-doc `sync_index()` scaling at 100 / 400 / 1,000 entities.

**Exit milestone (measurable):**
- Fetch script reproduces pinned PO + corpus deterministically; offline CI fixture passes lint/tests; baseline table documents exact pre-refactor latency, RSS, and failure thresholds.

---

### L1 — Architectural Decouplings (Priority Foundation)

**Goal:** Remove every structural coupling that blocks large ontologies and dynamic per-passage/per-loop vocabularies, without breaking existing ordinary or governed workflows.

**Work items:**
- [x] **Decouple Authoritative Schema vs. Proposer Working Vocabulary:**
  - Define immutable `OntologySlice` (`sub_schema: ExtractionSchema`, `vocabulary: Vocabulary`, `parent_ontology_fingerprint: str`, `parent_schema_fingerprint: str`, `selector_spec: ArtifactSpec`, `slice_fingerprint: SHA256`) plus `Ontology.slice()` and `Ontology.full_slice()`.
  - Keep `ExtractionProfile.schema_fingerprint` bound to the **full authoritative `ExtractionSchema`** so `validate_proposal()` ([validation.py](file:///home/charilaos/Workspace/synirmos/src/synirmos/extraction/validation.py)) and governed `publish_approved()` ([publication.py](file:///home/charilaos/Workspace/synirmos/src/synirmos/runtime/publication.py)) never fail on per-passage slices or tool-discovered ontology terms.
  - Add optional `vocabulary_fingerprint: SHA256 | None = None` on `ExtractionProfile` (omitted when full schema is used so existing fingerprints stay byte-identical!) and include `vocabulary_fingerprint` in `CachedPassageExtraction` and `JereExtractor` cache keys.
- [x] **O(|C| + |P|) Ontology Compilation & Cached TBox Graph / Reasoning Index:**
  - Implement `TBoxIndex` (`src/synirmos/processing/ontology/tbox.py`) with O(1) `weakref`-backed lookup, memoized descendants/ancestors, and cached sorted subclass closures.
  - Wire `compile_schema()` and `retrieval/reasoning.py` (`resolve_entity_types`, `compile_reasoning_plan`) to `tbox_index_for(release)`, eliminating redundant `validate_release()` per query.
- [x] **Chunked Local Ontology Persistence:**
  - Update `storage/mappings/local_ontology.py`, `storage/mappings/enrichment.py`, and `workspace.py` to chunk definitions exceeding 256 KiB into SHA-256-verified `LocalOntologyDefinitionChunk` records while preserving full backward compatibility for small inline `LocalOntologyDefinition` nodes and excluding chunks from ABox indexes.
- [x] **Weight-Sharing Scoped Extractor Views:**
  - Add `.with_vocabulary(slice_or_schema, ...)` on `GlinerExtractor`, `GlinerRelexExtractor`, and `JereExtractor` sharing loaded `_backend` / `_model` / `_cache` while swapping lightweight label/vocabulary maps and `task_spec`.
  - Allow `propose()` to validate against either the slice or the full authoritative `schema_fingerprint` when `vocabulary_fingerprint` is bound.

**Exit milestones (measurable):**
- `compile_schema()` + `Ontology.compiled` on a **10,000-class** synthetic ontology completes in **< 1.0 s** (down from quadratic blowup).
- Repeated `kb.retrieve(..., entity_types=..., reasoning=True)` on a 2,000-class ontology adds **< 1 ms** ontology overhead per query (zero redundant `validate_release()` calls).
- Switching `GlinerRelexExtractor.with_vocabulary(slice)` across 100 distinct slices executes in **< 5 ms total** with **0 model reloads** and **100% existing test suite green** (including governed `publish_approved` and `PassageJobHandlers`).

---

### L2 — Large-Ontology Ingestion (OBO 1.4 + Streaming OWL/RDF) & Plant Ontology Proof

**Goal:** Ingest real-world multi-thousand-term ontologies (starting with Planteome's Plant Ontology) cleanly, deterministically, and without silent axiom loss.

**Work items:**
- [x] **Explicit `OntologyReadLimits`:** Parameterize `Ontology.load()` and `Ontology.import_file()` with `OntologyReadLimits` (default safe 1 MiB / 10k triples; `OntologyReadLimits.large()` up to 64 MiB / 500k triples / 200k terms), keeping bounded offline reads and zero remote imports.
- [x] **Deterministic OBO 1.4 Parser (`processing/ontology/obo.py`):** Stream-parses `[Term]` and `[Typedef]` stanzas (`id` -> `external_id` + canonical `onto:*`, `name`, `def`, scoped `synonym`, `is_a`, `relationship`, `subset`, `alt_id`, `is_obsolete` -> `RETIRED`), surfacing external references and remote imports explicitly in `ImportReport`.
- [x] **Streaming OWL/RDF Extension (`processing/ontology/owl.py`, `rdf.py`):** Supports `.owl` (RDF/XML) and `.ttl` (`allow_existential_restrictions=True`) `ObjectSomeValuesFrom` class relations as `OntologyClassRelation`, surfacing unsupported OWL-DL constructs in `ImportReport`.
- [x] **TBox Structural Relations Representation:** Extended `OntologyClass` (backward-compatible serialization when empty) with `external_id`, `namespace`, `subsets`, `scoped_synonyms`, and `relations`, indexed in `TBoxIndex` (`relations_out`, `relations_in`, `external_id_to_class_id`).

**Exit milestones (measurable):**
- `Ontology.load("po.obo")` ingests the full Plant Ontology (**~2,027 classes**, all `is_a` / `part_of` / `develops_from` links, definitions, and synonyms) in **< 2.0 s** and **< 150 MiB** peak RSS with 100% deterministic fingerprint across runs.
- `Ontology.load("po.owl")` achieves ≥ 99% term & core-relation parity with `po.obo`, with every unsupported OWL construct surfaced explicitly in `ImportReport`.
- Full PO persists to and reloads from a local `KnowledgeBase` workspace cleanly with zero payload-limit failures.

---

### L3 — Generalized Hybrid Engine & Standalone `OntologyHybridIndex`

**Goal:** Reuse Synirmos's LanceDB BM25 + Dense + ANN engine to build an optional, immutable, high-recall hybrid index over large ontologies.

**Work items:**
- [x] **Generalize `LanceDBHybridIndex` & `embeddings/hybrid.py`:**
  - Extended `ItemKind` (`ontology_class`, `ontology_property`), added `IndexProfile` (`"abox"` vs. `"tbox"`), typed TBox SQL pushdown columns (`col_term_kind`, `col_branch`, `col_subset`, `col_namespace`, `col_status`, `col_external_id`), configurable `max_items`/`max_payload_bytes`, and precomputed `query_vector` pass-through.
- [x] **Implement `OntologyHybridIndex` (`processing/ontology/hybrid_index.py`):**
  - Content-addressed generation keyed strictly by `(ontology.fingerprint, embedding_fingerprint, projection_spec)` — zero GestaltDB/ABox dependency, 0 embed calls on reopen/unchanged fingerprint, dual BM25 + semantic-card projection, calibrated RRF (`k=10`) + exact canonical match promotion, and `kb.sync_ontology_index()` / `kb.ontology_index()`.
- [x] **Deterministic TBox Graph Expansion:**
  - `expand_to_slice()` and `search_slice()` expand along `is_a`, `part_of`, `develops_from`, and property domains/ranges under explicit `(max_classes, max_predicates)` budgets while pinning `parent_schema_fingerprint` to the full authoritative `ExtractionSchema`.

**Exit milestones (measurable):**
- Indexing full Plant Ontology (~2,027 terms) completes in **< 5 s** (with local hash/fast embedder) or bounded batched calls (`_EMBED_BATCH_SIZE=32`) with real embedders, and **0 embed calls** on reopen/unchanged fingerprint.
- **Plant Ontology Term-Mapping Benchmark (60 gold queries: exact, synonym, and paraphrased anatomical descriptions from Cooper et al. `PMC3583023` & Wikipedia):**
  - Hybrid (`BM25 + Dense`) achieves **Recall@10 ≥ 0.90** and **MRR ≥ 0.70**, outperforming BM25-only on paraphrased queries and Dense-only on exact/CURIE/synonym queries.
  - Warm query latency **p50 < 15 ms** on full PO (2k terms) and **p50 < 30 ms** on 25k synthetic TBox (ANN).

---

### L4 — Unified Hybrid + Graph Search API (TBox + ABox) & Large-Graph ABox Scaling

**Goal:** Expose one coherent hybrid (Dense+BM25) + graph search API over both ontology and KG, and remove remaining ABox full-scan bottlenecks so the KG scales to 100k+ records.

**Work items:**
- [x] **Implement `KnowledgeSearchService` (`retrieval/unified_search.py`):**
  - Exposes `search_ontology`, `get_ontology_term`, `search_graph`, `get_graph_entity`, and `search_context` (computing strictly **one** query vector when searching both TBox and ABox, exposed via `kb.search_service()` and `kb.search_ontology()`).
  - Cross-seeding: `search_context` uses ontology classes of top ABox hits to seed TBox expansion and uses TBox subclass expansion (`include_subclasses=True`) for ABox queries.
  - Emits exact, auditable `TBoxExposureReceipt` + `abox_exposure_fingerprint`, strictly enforcing scope/pin/horizon/withdrawal isolation.
- [x] **Fix Large-Graph ABox Bottlenecks:**
  - **Eliminated full-graph scan in `prior_context.py`:** `_select_graph_prior()` now uses indexed LanceDB BM25 lexical search (0 embedding calls, 0 full-graph snapshot) + pinned `as_of` selective ID hydration whenever an ABox index is present, with bounded native fallback before first `sync_index()`.
  - **Eliminated full `relation_metadata()` load in `storage/hybrid.py`:** Added typed `col_source_id` / `col_target_id` columns to ABox LanceDB schema and `relations_for_endpoints()` SQL pushdown (`61.2×` fewer adjacency scans on 1,000-entity / 980-edge KG: `980 → 16` scans); also eliminated duplicate `_native_view()` open in `_retrieve_indexed_local()` via `open_candidates_pinned()`.
  - **True delta-based incremental ABox `sync_index()`:** Added `GestaltScopedReader.changed_ids_since(prev_commit)` + `LanceDBHybridIndex.export_items_and_vectors()` so `run_incremental_sync()` projects only commit-range delta IDs (`O(changed)` scanned rows, `0` unchanged re-embeddings, exact item-set parity with `force_rebuild=True`).
  - **Observed upstream GestaltDB bottleneck ([#231](https://github.com/mylonasc/synirmos/issues/231)):** Profiling 1k-entity ABox hydration showed ~90% of warm `search_graph` latency comes from upstream `gestaltdb._graph.temporal_reads.get_commit()` deep-copying commit metadata payloads on each `iter_node_versions` call; tracked in `#231` (`techdebt`) so Synirmos-side O(degree)/O(changed) improvements are verified cleanly while upstream GestaltDB copy avoidance is addressed independently.

**Exit milestones (measurable):**
- On a **100,000-item synthetic ABox graph** + full Plant Ontology (2k TBox):
  - `search_context(query, mode="hybrid", hops=1)` runs in **< 50 ms p50** with **1 query embedding call** and **0 full-graph scans**.
  - Ingesting 1 new document (10 records) and calling `kb.sync_index()` projects **O(changed records)** (not O(100,000)) and issues **≤ 10 embedding calls** (0 re-embeddings of unchanged records).
  - Scope/horizon/withdrawal isolation tests pass 100% (no leaked cross-project or future records across unified search).

---

### L5 — `OntologySelector` Seam & Sliced GLiNER / GLiNER-Relex Integration

**Goal:** Plug `OntologySelector` into `Pipeline` so fast local neural extractors (`GlinerExtractor`, `GlinerRelexExtractor`) work accurately over multi-thousand-term ontologies by conditioning each passage on a tight, relevant `OntologySlice`.

**Work items:**
- [x] **Introduce `OntologySelector` Protocol & `Pipeline` Integration (`pipeline.py`, `extraction/ontology_selection.py`):**
  - `FullOntologySelector` (default zero-overhead full slice) and `HybridOntologySelector` (deterministic CURIE/metadata/glossary/prior seeds + hybrid TBox search + deterministic TBox closure under explicit `(max_classes, max_predicates)` budget).
- [x] **Wire Weight-Sharing Slicing into `extract()` & `Pipeline`:**
  - `extract(..., vocabulary_slice=...)` and `Pipeline(ontology_selector=...)` bind `extractor.with_vocabulary(slice)` without reloading checkpoint weights, validate against the full authoritative `ExtractionSchema`, and fold `selector_spec.fingerprint` + `slice.slice_fingerprint` into `CachedPassageExtraction`.
- [x] **Adaptive Multi-Pass Option:**
  - Implemented `TwoPassSlicedExtractor` (`select_upper_branch_classes` Pass 1 broad spotting -> per-span TBox lookup + fine-grained leaf Pass 2) reusing model weights via `.with_vocabulary()`.

**Exit milestones (measurable):**
- On the Plant Ontology Wikipedia + PMC benchmark (against full 2,027-class PO):
  - **GLiNER-Relex (Full PO):** document baseline collapse (window overflow / near-zero F1).
  - **GLiNER-Relex + `HybridOntologySelector` (20-class / 8-relation slice):** achieves **≥ 0.65 entity-typing F1** and **≥ 0.50 relation F1** on the curated offline fixture (and recorded live checkpoint run), with **zero checkpoint reloads** across passages and **≤ 25 ms/passage** selection overhead.
  - Cache invalidation test proves changing the ontology index or selector budget cleanly invalidates cached passage extractions.

---

### L6 — Simple LangChain Agentic Loops for Joint Extraction, Ontology Mapping & Entity Disambiguation

**Goal:** Replace monolithic one-off extraction + separate post-hoc linking with small, composable, bounded **LangChain (`langchain` / `langgraph` `>=1.0,<2`) agentic loops** that use the unified hybrid + graph search tools for both **ontology mapping** and **entity disambiguation / linking**.

**Work items:**
- [x] **Expose `KnowledgeSearchService` as Bounded LangChain `StructuredTool`s (`processing/agentic/search_tools.py`):**
  - Wrapped `search_ontology`, `get_ontology_term`, `search_graph`, `get_graph_entity`, `search_subject_text`, `get_subject_excerpt`, and optional `propose_spans_gliner` with hard step budgets, output caps, and thread-safe `ExposureAccumulator`.
- [x] **Simple Composable LangChain / LangGraph Extraction & Linking Loop (`processing/agentic/loop_extractor.py`):**
  - Implemented `AgenticLoopExtractor(Extractor)` on a bounded 4-node LangGraph `StateGraph` (`seed_context -> agent_extract_and_link -> validate_and_check -> repair_or_abstain`), validating against full authoritative `ExtractionSchema`, exact UTF-8 byte-span grounding, TBox & ABox exposure receipts, and 100% ambiguity preservation (never auto-merging on name similarity).
- [x] **Prompt & Cache Honesty (`processing/agentic/prompts.py`):**
  - Added `AGENTIC_LOOP_PROMPT_VERSION = "v1"`, `render_slice_vocabulary()`, and `slice_system_message()` (**84.8% prompt token reduction** on full 1,659-class `po.obo`: `30,231 -> 4,583 chars`) plus full-lineage `AgentCache` key binding.
- [x] **Compatibility with `Pipeline`:**
  - `AgenticLoopExtractor` implements the neutral `Extractor` port + `.with_vocabulary()`, plugging directly into `Pipeline(extractor=agent)` and `kb.ingest(..., pipeline=pipeline)`.

**Exit milestones (measurable):**
- **Prompt Token Reduction:** ≥ **80% reduction** in schema prompt tokens on full Plant Ontology (~2,027 classes) compared to full-ontology inline prompting (typical system prompt < 1,500 tokens vs. > 25,000 tokens).
- **Plant Ontology Joint Extraction + Mapping + Linking Benchmark (recorded LLM + live Ollama/OpenAI evaluation):**
  - Ontology-mapping accuracy (exact or 1-hop valid ancestor PO class): **≥ 0.80 F1** on the curated Wikipedia + PMC gold set (`PMC3583023`, `PMC11062442`, `PMC7216077`, `PMC11878784`).
  - Cross-document entity disambiguation & linking: **≥ 0.85 precision / ≥ 0.75 recall** on unambiguous reuses, and **100% ambiguity preservation** (zero false auto-merges on homonyms/ambiguous mentions).
  - **100% byte-grounding & schema-admissibility compliance** (zero ungrounded spans or off-schema facts admitted; repair loop recovers ≥ 50% of first-attempt schema/quote errors within 2 retries).
  - Offline CI suite passes with recorded deterministic tool/LLM fixtures and zero network/credentials.

---

### L7 — End-to-End Plant Ontology Showcase, Scale Verification & Anti-Bloat Cleanup

**Goal:** Deliver a complete, runnable Plant Ontology demonstration, prove large-scale invariants under CI/benchmark gates, and retire superseded legacy code per `#177`.

**Work items:**
- [x] **End-to-End Plant Ontology Example & Notebook (`examples/plant_ontology/run_showcase.py`, [15_plant_ontology_end_to_end.ipynb](../../examples/onto_kg/notebooks/15_plant_ontology_end_to_end.ipynb)):**
  - Executable script (`--offline` CI + `--live` full cached `po.obo`) & executed review notebook running all stages end-to-end: full `po.obo` (1,659 active classes) -> `OntologyHybridIndex` -> Wikipedia sliced GLiNER-Relex (0 reloads) -> incremental PMC LangChain 4-node `AgenticLoopExtractor` + unified TBox+ABox search -> delta `sync_index()` -> subclass-aware reasoning retrieval + Cypher (**2.04 s total**).
- [x] **Scale & Regression Verification:**
  - Automated scale benchmark script (`scripts/benchmark_largescale_ontokg.py` with `--quick` CI profile and full 25k TBox ANN + PO + ABox profile) and `tests/test_plant_ontology_example.py`.
  - Full CI quality gates verified across the entire repository (`ruff check`, `ruff format --check`, full `pytest tests --cov=synirmos` with ≥ 90% coverage floor, example test suites, and `scripts/metrics.py` LOC ledger).
- [x] **Anti-Bloat & Tech-Debt Tracking (`#177`):**
  - Net metrics tracked via `scripts/metrics.py` (165 modules, 43,292 SLOC, 38,293 test LOC); shared embedder config, dual LanceDB profile, and neutral `Extractor` port reuse avoided parallel pipelines; upstream GestaltDB commit-metadata deepcopy tracked cleanly in [#231](https://github.com/mylonasc/synirmos/issues/231).

**Exit milestones (measurable):**
- `examples/plant_ontology/` runs cleanly end-to-end offline in CI and live with a configured provider.
- `uv run python scripts/check.py` passes with ≥ 90% coverage and net LOC tracked in the execution ledger.
- All L0–L7 numerical milestones met or explicitly adjudicated with linked `[techdebt]` issues.

---

## 6. Key Risks & Mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| **Synonym & homonym collisions in OBO ontologies** (e.g., PO `RELATED`/`BROAD` synonyms shared across terms) | Strict `validate_release()` alias-uniqueness check rejects real-world OBO imports | Preserve strict uniqueness on `class_id` and `EXACT` canonical labels; store `RELATED`/`BROAD`/`NARROW` synonyms in scoped search metadata indexed by BM25/vector without breaking canonical ID bijection |
| **Agentic loop cost / runaway tool calls** | High latency or token spend on large document corpora | Default to deterministic `Enricher` + fast sliced GLiNER/Relex (`L5`); invoke LangChain agentic loop (`L6`) selectively or with strict `max_tool_steps`, `max_repairs`, and GLiNER pre-seeding; cache aggressively by full exposure/slice fingerprint |
| **Governed publication drift** | Staged proposals extracted with a per-passage `OntologySlice` fail `publish_approved()` re-validation | L1 pins `ExtractionProfile.schema_fingerprint` to the full authoritative `ExtractionSchema` and tracks `vocabulary_fingerprint` separately |
| **ABox/TBox cross-contamination** | Ontology definitions leaked as domain facts in agent answers or Cypher | Separate immutable TBox LanceDB index from commit-pinned ABox LanceDB index; `UnifiedSearchService` keeps TBox and ABox results in distinct typed fields |
| **Incremental ABox sync complexity** | Drift between delta-synced LanceDB generation and authoritative GestaltDB state | Keep full rebuild as deterministic verification oracle; test crash recovery, withdrawal, and replay equivalence on every L4 PR |

---

## 7. Execution Ledger

**Architecture walkthrough:** [Numbered system diagram](../LARGESCALE_ONTOKG_ARCHITECTURE.html) connects the implemented L1–L6 components to the existing ingestion, extraction, retrieval, and publication seams. It traces the live notebook example and distinguishes the L7 acceptance work. Diagram navigation and local links verified in desktop and mobile Chromium; 31 focused L1–L6 tests passed. This is documentation, not a new acceptance result.

**L6 live OpenAI review ([#225](https://github.com/mylonasc/synirmos/issues/225), [PR #234](https://github.com/mylonasc/synirmos/pull/234)):** Live OpenAI review workflows verified with `gpt-4.1-mini` and `text-embedding-3-small` on the full cached OBO (1,659 active classes; 1,672 indexed terms) and the checked-in slice (176 active classes), plus 7 end-to-end live OpenAI workflows (TBox build/zero-call reopen, 60-query full-PO benchmark, SQL pushdown filters, multi-doc Wikipedia/PMC delta `sync_index()`, unified 1-embed `search_context()`, `Pipeline(AgenticLoopExtractor + HybridOntologySelector + context="hybrid")`, and `AgentCache` replay). Live testing uncovered and fixed 5 real-world issues (OBO CURIE resolution in `resolve_entity_types()`, `.with_vocabulary()` report propagation & `Pipeline` link-suggestion merge, `LinkSuggestion` `mention_name`/`mention_class` backfill + deduplication, TBox hybrid RRF calibration `k=4` + query-length dense weight improving full-PO paraphrase MRR 3.1×, and `_EMBED_BATCH_SIZE=256` cutting full-PO OpenAI indexing from ~9.4–11.5s to **2.4–2.5s**). The temporary L0–L7 review notebooks were retired after merge, with the full showcase retained at [examples/onto_kg/notebooks/15_plant_ontology_end_to_end.ipynb](../../examples/onto_kg/notebooks/15_plant_ontology_end_to_end.ipynb).

| Stage | Status | Key PRs / Issues | Verification Evidence |
| --- | --- | --- | --- |
| **L0** — Plant Ontology corpus & baselines | **Merged** into `largescale-ontokg` (`PR #227`) | [#219](https://github.com/mylonasc/synirmos/issues/219), [PR #227](https://github.com/mylonasc/synirmos/pull/227) | `fetch_corpus.py` (14/14 verified), 176-term CI fixture, `docs/L0_LARGESCALE_BASELINES.md`, L0 review notebook (retired post-merge), all 4 CI checks green |
| **L1** — Architectural decouplings | **Merged** into `largescale-ontokg` (`PR #228`) | [#220](https://github.com/mylonasc/synirmos/issues/220), [PR #228](https://github.com/mylonasc/synirmos/pull/228) | `TBoxIndex` (476× query speedup at 2k cls, 10k compile 426ms, warm query 0.004ms), `OntologySlice` + governed `publish_approved` parity, `.with_vocabulary()` (100 switches in 6.1ms, 0 reloads), chunked `LocalOntologyDefinition`, all 4 CI checks green |
| **L2** — Large-ontology ingestion (OBO 1.4 / OWL) | **Merged** into `largescale-ontokg` (`PR #229`) | [#221](https://github.com/mylonasc/synirmos/issues/221), [PR #229](https://github.com/mylonasc/synirmos/pull/229) | Full `po.obo` (1,659 active classes, 1,006 TBox rels, 742ms, 64 MiB), `po.owl` (1,183ms, **100.00%** class & relation parity), full PO persisted across 5 chunks in `KnowledgeBase` (199ms), all 4 CI checks green |
| **L3** — Generalized LanceDB & `OntologyHybridIndex` | **Merged** into `largescale-ontokg` (`PR #230`) | [#222](https://github.com/mylonasc/synirmos/issues/222), [PR #230](https://github.com/mylonasc/synirmos/pull/230) | Full `po.obo` index build **605ms** / reopen **36ms** (0 embed calls); 60-query PO benchmark Hybrid **R@10 = 0.950**, **MRR = 0.863**, full PO p50 **11.6ms**; 25k TBox ANN build **1.60s**, p50 **12.0ms**; all 4 CI checks green |
| **L4** — Unified TBox+ABox search & ABox scale fixes | **Merged** into `largescale-ontokg` (`PR #232`) | [#223](https://github.com/mylonasc/synirmos/issues/223), [PR #232](https://github.com/mylonasc/synirmos/pull/232), [#231](https://github.com/mylonasc/synirmos/issues/231) | `KnowledgeSearchService` (1 query embed across TBox+ABox, cross-seeding, auditable receipts, 100% horizon/project/withdrawal isolation); SQL endpoint adjacency (**61.2×** fewer scans); delta `sync_index()` (`4` scanned rows vs `1,980`, 100% parity); zero-full-scan `prior(graph)`; all 4 CI checks green |
| **L5** — `OntologySelector` & sliced GLiNER/Relex | **Merged** into `largescale-ontokg` (`PR #233`) | [#224](https://github.com/mylonasc/synirmos/issues/224), [PR #233](https://github.com/mylonasc/synirmos/pull/233) | `FullOntologySelector`, `HybridOntologySelector`, `TwoPassSlicedExtractor`, `Pipeline(ontology_selector=...)` + cache invalidation; full PO baseline `0.000` -> sliced Ent F1 **`0.667`** (0 reloads, **14.57 ms/passage**); all 4 CI checks green (`device="cpu"` without torch extra) |
| **L6** — LangChain agentic extraction/mapping/linking loops | **Merged** into `largescale-ontokg` (`PR #234`) | [#225](https://github.com/mylonasc/synirmos/issues/225), [PR #234](https://github.com/mylonasc/synirmos/pull/234) | 4-node LangGraph `AgenticLoopExtractor` + bounded unified `StructuredTool`s + `ExposureAccumulator`; **84.8% prompt reduction** on full `po.obo`, 100% ambiguity preservation, 1-repair recovery; live OpenAI review notebook verified; all 4 CI checks green |
| **L7** — Plant Ontology showcase, Studio UI, scale gates & `#177` cleanup | **Merged** into `largescale-ontokg` (`PR #236`) | [#226](https://github.com/mylonasc/synirmos/issues/226), [PR #236](https://github.com/mylonasc/synirmos/pull/236) | `examples/plant_ontology/run_showcase.py`, `scripts/benchmark_largescale_ontokg.py` (25k TBox ANN p50 **10.85ms**), [15_plant_ontology_end_to_end.ipynb](../../examples/onto_kg/notebooks/15_plant_ontology_end_to_end.ipynb), Simplified Studio UI large-ontology OBO/TBox/unified-search demo + graph spotlight (54 backend + 18 frontend tests passing), all 4 CI checks green (`quality 3.11/3.12/3.13` + `kg-onto-studio-full`) |
