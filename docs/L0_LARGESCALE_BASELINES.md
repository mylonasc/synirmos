# L0 Large-Scale Ontologies & KGs — Pre-Refactor Baselines

**Parent Epic:** [#218](https://github.com/mylonasc/synirmos/issues/218) (`docs/epics/EPIC_LARGESCALE_ONTOKG.md`) · **Stage:** L0 ([#219](https://github.com/mylonasc/synirmos/issues/219))  
**Baseline commit:** `ddcdc4a` on `largescale-ontokg` (branched from `main` at `53c3650`, Synirmos 0.6.1, GestaltDB 0.18.1, Python 3.11)  
**Reproduce:**
```bash
# Optional: fetch full Plant Ontology + Wikipedia + PMC OA corpus into git-ignored cache
uv run python -m examples.plant_ontology.fetch_corpus --only all
uv run python -m examples.plant_ontology.fetch_corpus --verify

# Run all L0 baseline probes (offline; includes cached po.obo/po.owl automatically if fetched)
uv run python -m examples.plant_ontology.baselines
```

---

## 1. Plant Ontology Corpus & Deterministic Offline CI Fixture

### 1.1 Locally Fetched Full Benchmark Corpus (`examples/plant_ontology/.cache/`, git-ignored)

Verified live via `examples/plant_ontology/fetch_corpus.py` (`14/14` SHA-256 verified):

| Group | Artifact | Size (bytes) | Notes |
| --- | --- | ---: | --- |
| Ontology | `po.obo` (`purl.obolibrary.org/obo/po.obo`) | 1,338,438 | **1,793** `[Term]` stanzas (**1,659** active, **134** obsolete), **13** `[Typedef]`s, **1,876** `is_a`, **745** `part_of`, **134** `develops_from`, **5,606** synonyms |
| Ontology | `po.owl` (`purl.obolibrary.org/obo/po.owl`) | 5,426,306 | Official OWL/RDF-XML release (> 5× current 1 MiB `Ontology.load()` cap) |
| Wikipedia (8) | `Plant_anatomy`, `Plant_morphology`, `Meristem`, `Vascular_tissue`, `Flower`, `Leaf`, `Root`, `Arabidopsis_thaliana` | 224,211 total | CC BY-SA 4.0 plain-text Markdown + 249–500 outgoing wikilinks per article |
| PMC OA (4) | `PMC3583023` (Cooper et al. 2013), `PMC11062442` (2024 ABC flower dev.), `PMC7216077` (SAM/AM dev.), `PMC11878784` (Arabidopsis root growth) | 220,045 total | EuropePMC Open-Access JATS XML converted to section-headed Markdown |

*(Note: `PMC159928` (1990) lacked OA JATS XML on EuropePMC and was replaced by Open-Access review `PMC11062442` "Reflections on the ABC model of flower development" (2024).)*

### 1.2 Committed Offline CI Fixture (`tests/fixtures/plant_ontology/`)

| File | Contents | Purpose |
| --- | --- | --- |
| `po_slice.json` & `po_slice.obo` | **176** connected Plant Ontology classes + **6** OBO RO properties (`part_of`, `has_part`, `develops_from`, `participates_in`, `adjacent_to`, `preceded_by`) | Deterministic offline ontology & OBO 1.4 parser fixture |
| `excerpts.json` | **12** license-clean plant anatomy & development excerpts | Deterministic extraction & cross-document linking inputs |
| `gold.json` | **60** term-mapping queries (20 exact / 20 synonym / 20 paraphrase), **40** verbatim-quoted relation triples, **30** entity-linking cases (new / exact reuse / alias / intentional ambiguity) | Quantitative L3, L5, L6 & L7 evaluation anchor |

---

## 2. Pre-Refactor Failure Matrix & Scaling Measurements

### 2.1 Ontology Ingestion Failures (Target: **L2 #221**)

| Case | Input Bytes | Succeeded? | Observed Error |
| --- | ---: | :---: | --- |
| `po_slice.obo` (OBO 1.4 CI fixture) | 45,639 | No | `ValueError: Expected .json, .ttl or .nt ontology file` |
| OWL `ObjectSomeValuesFrom` (`po.owl` relation pattern) | 450 | No | `ValueError: blank nodes are not an exchange form: ... owl#Restriction` |
| `oversized.json` (5,200 synthetic classes) | 1,107,852 | No | `ValueError: Ontology exceeds max_bytes` |
| Full `po.obo` (cached) | 1,338,438 | No | `ValueError: Expected .json, .ttl or .nt ontology file` |
| Full `po.owl` (cached) | 5,426,306 | No | `ValueError: Expected .json, .ttl or .nt ontology file` |

### 2.2 Ontology Compilation & Per-Query Reasoning Overhead (Target: **L1 #220**)

| Classes | `from_dict` (ms) | `compile_schema` (ms) | `native_compile` (ms) | Per-query reasoning (ms) | Peak `tracemalloc` (KiB) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | 4.95 | 2.89 | 8.66 | 0.75 | 329.7 |
| 200 | 16.33 | 9.20 | 27.28 | 2.49 | 1,034.4 |
| 1,000 | 78.15 | 57.20 | 141.30 | 12.03 | 4,873.2 |
| 2,000 | 200.35 | 146.39 | 322.13 | **23.81** | 9,818.5 |

- **Root causes confirmed:** `compile_schema()` scales super-linearly (**50×** across 40× class growth) due to repeated `subclasses_of()` calls inside `OntologyRegistry.allowed_classes_for()`, and `resolve_entity_types()` + `compile_reasoning_plan()` re-run `validate_release()` on **every single retrieval call** (**23.81 ms/query** at 2,000 classes before touching GestaltDB).
- **L1 target budget:** `< 1,000 ms` total compile at 10,000 classes; `< 1.0 ms` per-query ontology overhead at 2,000+ classes.

### 2.3 Extractor Window & Prompt Scaling (Targets: **L1 #220**, **L5 #224**, **L6 #225**)

| Classes | `GlinerRelexExtractor.__init__` (ms) | Label Words | % of Relex 1024w Window | JERE System Prompt (chars) | JERE Est. Tokens |
| ---: | ---: | ---: | ---: | ---: | ---: |
| **20 (slice target)** | 0.02 | 91 | **8.9%** | 2,177 | **544** |
| 100 | 0.03 | 411 | 40.1% | 3,457 | 864 |
| 500 | 0.09 | 2,011 | **196.4% (overflow)** | 9,857 | 2,464 |
| **2,000 (PO scale)** | 0.34 | 8,011 | **782.3% (overflow)** | 33,857 | **8,464** |

- **Findings:**
  - At **500+ classes**, GLiNER-Relex labels alone exceed its entire 1,024-word window (`196.4%` — and **`782.3%`** at 2,000 classes) before a single word of passage text is added.
  - Conditioning JERE on a **20-class `OntologySlice`** cuts raw ID schema tokens by **93.6%** (`8,464 → 544` tokens), leaving room for definitions and domain/range hints.

### 2.4 ABox Prior Context, Adjacency Scans & Incremental `sync_index()` (Target: **L4 #223**)

Workload: `N` entities + `N - N/50` `DEVELOPS_FROM` domain edges ingested in 50-entity batches, followed by 1 single-entity delta document + `kb.sync_index()` + `select_prior_context()` + `kb.retrieve(mode="hybrid", hops=1)`:

| Entities | Total Index Rows | 1-Doc `sync_index` (ms) | Rows Rewritten | Embedded Items | `prior(graph)` (ms) | `prior(hybrid)` (ms) | `retrieve(hybrid)` (ms) | `metadata_scans` (edges) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 202 | 244.49 | 202 | 2 | 206.61 | 274.46 | 171.79 | **98** |
| 400 | 802 | 795.00 | 802 | 2 | 719.52 | 738.65 | 425.45 | **392** |
| 1,000 | 2,002 | **2,080.84** | **2,002** | 2 | **1,646.26** | **1,587.17** | **826.09** | **980** |

- **Root causes confirmed:**
  1. Adding **1 document (2 new index items)** still re-projects the entire graph and rewrites all **2,002** rows (`2,080.84 ms` at 1,000 entities).
  2. `ScopedGraphCandidates._ensure_adjacency()` scans **100% of domain edges** (`980 / 980` at 1,000 entities) on every 1-hop retrieval.
  3. `select_prior_context(strategy="graph")` performs an O(graph) full-graph read (`1,646.26 ms`), while `strategy="hybrid"` opens two temporal views and still triggers the full adjacency edge scan (`1,587.17 ms`).
- **L4 target budget:** `< 50 ms p50` unified search at 100k items, **0** full-graph / full-edge scans, and O(changed records) delta sync.
