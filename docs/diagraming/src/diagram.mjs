// Edit titles, copy, references, layout and tour steps here. Both renderers use this file.
const stages = {
  sources: {
    tag: '01 / Capture', tone: 'blue', title: 'Captured sources',
    lines: ['Git, code, text & PDFs', 'Stable revisions and locators'],
    info: 'Capture is explicit and bounded. Synirmos keeps source and revision identity; text evidence can be tied to original byte spans. Native records can instead use stable locators.',
    api: 'CapturedDocument · SourceKey · DocumentRevision',
    path: 'src/synirmos/sources',
  },
  parse: {
    tag: '02 / Describe', tone: 'blue', title: 'Enriched parsers',
    lines: ['Deterministic structure,', 'metadata and passages'],
    info: 'Python, TypeScript/JavaScript, Markdown, Git, and custom parsers can emit graph-ready entities and relationships as well as passages. Docling can supply layout and passages for documents. Structural facts do not have to go through a model.',
    api: 'Enricher · parse_enriched · ParserRegistry',
    path: 'src/synirmos/parsing/enrichment.py',
  },
  ontology: {
    tag: 'Vocabulary & rules', tone: 'violet', title: 'Ontology (TBox)',
    lines: ['Classes and predicates', 'Domain / range rules'],
    info: 'The ontology governs which classes and predicates can be proposed and provides domain/range alternatives for validation. The compiled extraction schema is distinct from native entailment rules. A per-passage slice can narrow proposer vocabulary without weakening full-schema validation.',
    api: 'Ontology · ExtractionSchema · OntologySelector',
    path: 'src/synirmos/ontology.py',
  },
  extract: {
    tag: 'Optional / Propose', tone: 'violet', title: 'Extractors',
    lines: ['GLiNER / relex or agent', 'Grounded candidates'],
    info: 'GLiNER, GLiNER-relex, JERE and the tool-using LangGraph loop share the Extractor task port. Given a bounded operation with a subject and profile, they return candidate entities and relationships. They do not commit graph facts.',
    api: 'Extractor.propose(operation, run_id=…) → ExtractionCandidates',
    path: 'src/synirmos/core/ports/extraction.py',
  },
  validate: {
    tag: 'Check / Resolve', tone: 'violet', title: 'Validate & link',
    lines: ['Check schema and evidence', 'Optionally link or abstain'],
    info: 'Validate ontology identifiers, relationship endpoints and source evidence before persistence. Linking may suggest or reuse a grounded identity; it is not a reviewed identity merge. Normalization and scoring are not evidence of identity by themselves.',
    api: 'propose_and_validate · EntityLinker · LinkingReport',
    path: 'src/synirmos/extraction/profiles.py',
  },
  write: {
    tag: '03 / Commit', tone: 'amber', title: 'KnowledgeBase writes',
    lines: ['Project graph records', 'Commit with source evidence'],
    info: 'KnowledgeBase owns writes. Deterministic enrichment can go straight to ingestion; optional extraction first produces validated proposals. The opt-in staging workflow commits approved changes via an explicit apply, not via ordinary ingestion. Mappers preserve source identity and evidence.',
    api: 'KnowledgeBase.ingest · KnowledgeStaging.apply · GraphWriter',
    path: 'src/synirmos/workspace/ingest.py',
  },
  graph: {
    tag: 'Source of truth', tone: 'amber', title: 'GestaltDB',
    lines: ['Embedded knowledge graph', 'Versioned facts & evidence'],
    info: 'The graph is authoritative. Temporal reads pin the dataset, source-valid time and information cutoff; graph traversal and hydration verify records and evidence at that view. Graph-only queries do not require an embedding model or LanceDB.',
    api: 'ReadView · KnowledgeReader · KnowledgeBase.cypher',
    path: 'src/synirmos/storage/backends/gestaltdb.py',
  },
  index: {
    tag: 'Optional / Derived', tone: 'teal', title: 'LanceDB index',
    lines: ['BM25 + dense vectors', 'Rebuildable ABox sidecar'],
    info: 'ABox search can use a derived LanceDB generation bound to a graph view and index recipe. Explicit synchronization can reuse unchanged vectors. Ranked hits are candidates, not authoritative graph records or citations.',
    api: 'KnowledgeBase.sync_index · EmbeddingModel · HybridIndex',
    path: 'src/synirmos/storage/index_sync.py',
  },
  tbox: {
    tag: 'Optional / Derived', tone: 'teal', title: 'TBox search index',
    lines: ['Search ontology terms', 'Hierarchy, BM25 & vectors'],
    info: 'The ontology term index locates classes and properties and supports hierarchy lookup. It is independent of the ABox instance index. A term definition can guide extraction, but is not evidence for an instance claim.',
    api: 'OntologyHybridIndex · KnowledgeBase.sync_ontology_index',
    path: 'src/synirmos/processing/ontology/hybrid_index.py',
  },
  retrieve: {
    tag: '04 / Read', tone: 'teal', title: 'Cited retrieval',
    lines: ['Graph traversal or hybrid search', 'TBox + ABox kept distinct'],
    info: 'KnowledgeBase supports graph-only reads, indexed lexical, vector and hybrid routes, and optional bounded reasoning. KnowledgeSearchService exposes ontology term and graph instance search together without mixing their evidence. Results and citations go to people, apps or read-only agent tools.',
    api: 'KnowledgeBase.retrieve · KnowledgeSearchService · RetrievalContext',
    path: 'src/synirmos/retrieval/unified_search.py',
  },
  context: {
    tag: 'Optional / Feedback', tone: 'violet', title: 'Read-only context',
    lines: ['Bounded prior graph context', 'Or agent TBox + ABox tools'],
    info: 'A pipeline can use structural context, or opt into prior graph or hybrid context. A tool-using extractor may search TBox terms and ABox instances through a configured search service. Captured context is bounded and pinned; it never writes back by itself.',
    api: 'Pipeline.context · ExposureSet · KnowledgeSearchService',
    path: 'src/synirmos/processing/agentic/search_tools.py',
  },
  staging: {
    tag: 'Optional / Review', tone: 'violet', title: 'Stage & review',
    lines: ['Inspect proposed changes', 'Apply an explicit decision'],
    info: 'Use a staging journal only when you want a review step. Staged changes remain outside the committed graph until explicitly applied. Ordinary ingestion needs no staging journal, authorization policy or job queue.',
    api: 'KnowledgeBase.staging · KnowledgeStaging · ReviewDecision',
    path: 'src/synirmos/staging/workflow.py',
  },
};

// Node placement: [stage ID, x, y, width, height, optional copy override].
// Edge options: `via` is a list of absolute waypoints; `label` is [text, x, y].
export const diagrams = {
  overview: {
    title: 'Architecture at a glance',
    subtitle: 'Build an embedded knowledge graph from evidence. Add models and indexes only when useful.',
    size: [1090, 426],
    placements: [
      ['sources', 28, 72, 184, 106, { lines: ['Git, code, text & PDFs', 'Stable source evidence'] }],
      ['parse', 259, 72, 210, 106],
      ['write', 519, 72, 224, 106, { title: 'KnowledgeBase ingest' }],
      ['graph', 793, 72, 269, 106],
      ['ontology', 28, 248, 184, 106],
      ['extract', 259, 248, 210, 106],
      ['index', 519, 248, 224, 106],
      ['retrieve', 793, 248, 269, 106],
    ],
    edges: [
      ['capture', 'sources', 'e', 'parse', 'w'],
      ['direct', 'parse', 'e', 'write', 'w', { label: ['Direct · no model', 494, 52] }],
      ['commit', 'write', 'e', 'graph', 'w'],
      ['passages', 'parse', 's', 'extract', 'n', { optional: true }],
      ['schema', 'ontology', 'e', 'extract', 'w', { optional: true }],
      ['candidates', 'extract', 'e', 'write', 's', { optional: true, via: [[492, 301], [492, 209], [631, 209]], label: ['Validate first', 558, 209] }],
      ['derive', 'graph', 'sw', 'index', 'n', { optional: true, via: [[860.25, 227], [631, 227]] }],
      ['graph-read', 'graph', 's', 'retrieve', 'n'],
      ['rank', 'index', 'e', 'retrieve', 'w', { optional: true }],
      ['feedback', 'retrieve', 's', 'extract', 's', { optional: true, via: [[927.5, 394], [364, 394]], label: ['Read-only context', 642, 394] }],
    ],
    steps: [
      ['Build without a model', 'Captured sources become graph structure and evidence. KnowledgeBase commits the deterministic result.', ['sources', 'parse', 'write', 'graph'], ['capture', 'direct', 'commit']],
      ['Add ontology-guided extraction', 'The optional extractor receives passages and ontology constraints, then returns candidates for validation before ingestion commits them.', ['ontology', 'parse', 'extract', 'write', 'graph'], ['passages', 'schema', 'candidates', 'commit']],
      ['Read and reuse the graph', 'Use graph-only retrieval or a hybrid sidecar. A later extraction can opt into read-only context.', ['graph', 'index', 'retrieve', 'extract'], ['derive', 'graph-read', 'rank', 'feedback']],
    ],
  },
  detailed: {
    title: 'Architecture in detail',
    subtitle: 'Separate parsing, candidate extraction, versioned writes, and pinned retrieval.',
    size: [1370, 797],
    placements: [
      ['sources', 36, 78, 216, 113], ['parse', 314, 78, 232, 113],
      ['write', 649, 78, 244, 113], ['graph', 975, 78, 286, 113],
      ['ontology', 36, 293, 216, 122], ['extract', 314, 293, 232, 122],
      ['validate', 649, 293, 244, 122], ['index', 975, 293, 286, 122],
      ['tbox', 36, 536, 216, 121], ['context', 314, 536, 232, 121],
      ['staging', 649, 536, 244, 121], ['retrieve', 975, 536, 286, 121,
        { lines: ['Graph or hybrid search', 'Optional bounded reasoning'] }],
    ],
    edges: [
      ['capture', 'sources', 'e', 'parse', 'w'],
      ['direct', 'parse', 'e', 'write', 'w', { label: ['Direct structural ingest', 599, 55] }],
      ['commit', 'write', 'e', 'graph', 'w'],
      ['passages', 'parse', 's', 'extract', 'n', { optional: true, label: ['Passages + metadata', 430, 242] }],
      ['schema', 'ontology', 'e', 'extract', 'w', { optional: true }],
      ['candidates', 'extract', 'e', 'validate', 'w', { optional: true, label: ['Proposals', 600, 335] }],
      ['validated', 'validate', 'n', 'write', 's', { optional: true, label: ['Validated records', 771, 242] }],
      ['derive', 'graph', 's', 'index', 'n', { optional: true, label: ['Explicit index sync', 1118, 242] }],
      ['graph-read', 'graph', 'e', 'retrieve', 'e', { via: [[1326, 134.5], [1326, 596.5]], label: ['Pinned graph read', 1264, 471] }],
      ['rank', 'index', 's', 'retrieve', 'n', { optional: true, label: ['Ranked candidates', 1118, 472] }],
      ['index-terms', 'ontology', 's', 'tbox', 'n', { optional: true, label: ['Index ontology terms', 144, 472] }],
      ['term-search', 'tbox', 's', 'retrieve', 's', { optional: true, via: [[144, 758], [1118, 758]], label: ['TBox term results stay separate from ABox facts', 629, 758] }],
      ['feedback', 'retrieve', 'w', 'context', 's', { optional: true, via: [[936, 596.5], [936, 708], [430, 708]], label: ['Read-only prior context', 714, 708] }],
      ['use-context', 'context', 'n', 'extract', 's', { optional: true, label: ['Pinned, bounded input', 430, 473] }],
      ['stage', 'validate', 's', 'staging', 'n', { optional: true, label: ['Staged path only', 771, 473] }],
      ['apply', 'staging', 'e', 'write', 'se', { optional: true, via: [[920, 596.5], [920, 219], [832, 219]], label: ['Explicit apply', 920, 478] }],
    ],
    steps: [
      ['Capture and ingest structure', 'Parsers can supply structural enrichment to KnowledgeBase without calling a model. Evidence remains attached to versioned graph records.', ['sources', 'parse', 'write', 'graph'], ['capture', 'direct', 'commit']],
      ['Propose and validate', 'An extractor combines passages and ontology constraints. The pipeline checks its proposed records and evidence; linking may suggest reuse or abstain.', ['parse', 'ontology', 'extract', 'validate', 'write'], ['passages', 'schema', 'candidates', 'validated']],
      ['Review only when needed', 'An opt-in staging workflow makes proposed changes inspectable before an explicit apply through KnowledgeBase.', ['validate', 'staging', 'write', 'graph'], ['stage', 'apply', 'commit']],
      ['Search from a pinned view', 'Graph reads remain authoritative. The optional ABox index ranks candidates; the separate TBox index looks up ontology terms.', ['ontology', 'tbox', 'graph', 'index', 'retrieve'], ['derive', 'index-terms', 'term-search', 'graph-read', 'rank']],
      ['Feed read-only context back', 'An extraction operation can use bounded prior context or agent search tools. This is a read loop, not a write capability.', ['retrieve', 'context', 'extract'], ['feedback', 'use-context']],
    ],
  },
};

for (const view of Object.values(diagrams)) {
  view.nodes = view.placements.map(([id, x, y, width, height, override]) => ({
    ...stages[id], ...override, id, x, y, width, height,
  }));
  view.edges = view.edges.map(([id, source, from, target, to, options]) => ({
    id, source, from, target, to, ...options,
  }));
}
