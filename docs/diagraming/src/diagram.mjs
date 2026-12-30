// Edit titles, copy, references, layout and tour steps here. Both renderers use this file.
const stages = {
  sources: {
    tag: '01 / Capture', category: 'capture', title: 'Captured sources',
    lines: ['Git, code, text & PDFs', 'Stable revisions and locators'],
    info: 'Capture is explicit and bounded. Synirmos keeps source and revision identity; text evidence can be tied to original byte spans. Native records can instead use stable locators.',
    api: 'CapturedDocument · SourceKey · DocumentRevision',
    path: 'src/synirmos/sources',
  },
  parse: {
    tag: '02 / Describe', category: 'capture', title: 'Enriched parsers',
    lines: ['Deterministic structure,', 'metadata and passages'],
    info: 'Python, TypeScript/JavaScript, Markdown, Git, and custom parsers can emit graph-ready entities and relationships as well as passages. Docling can supply layout and passages for documents. Structural facts do not have to go through a model.',
    api: 'Enricher · parse_enriched · ParserRegistry',
    path: 'src/synirmos/parsing/enrichment.py',
  },
  ontology: {
    tag: 'Vocabulary & rules', category: 'proposal', title: 'Ontology (TBox)',
    lines: ['Classes and predicates', 'Domain / range rules'],
    info: 'The ontology governs which classes and predicates can be proposed and provides domain/range alternatives for validation. The compiled extraction schema is distinct from native entailment rules. A per-passage slice can narrow proposer vocabulary without weakening full-schema validation.',
    api: 'Ontology · ExtractionSchema · OntologySelector',
    path: 'src/synirmos/ontology.py',
  },
  extract: {
    tag: 'Optional / Propose', category: 'proposal', title: 'Extractors',
    lines: ['GLiNER / relex or agent', 'Grounded candidates'],
    info: 'GLiNER, GLiNER-relex, JERE and the tool-using LangGraph loop share the Extractor task port. Given a bounded operation with a subject and profile, they return candidate entities and relationships. They do not commit graph facts.',
    api: 'Extractor.propose(operation, run_id=…) → ExtractionCandidates',
    path: 'src/synirmos/core/ports/extraction.py',
  },
  validate: {
    tag: 'Check / Resolve', category: 'proposal', title: 'Validate & link',
    lines: ['Check schema and evidence', 'Optionally link or abstain'],
    info: 'Validate ontology identifiers, relationship endpoints and source evidence before persistence. Linking may suggest or reuse a grounded identity; it is not a reviewed identity merge. Normalization and scoring are not evidence of identity by themselves.',
    api: 'propose_and_validate · EntityLinker · LinkingReport',
    path: 'src/synirmos/extraction/profiles.py',
  },
  write: {
    tag: '03 / Commit', category: 'persistence', title: 'Graph writes',
    lines: ['Project graph records', 'Commit with source evidence'],
    info: 'KnowledgeBase owns writes. Deterministic enrichment can go straight to ingestion; optional extraction first produces validated proposals. The opt-in staging workflow commits approved changes via an explicit apply, not via ordinary ingestion. Mappers preserve source identity and evidence.',
    api: 'KnowledgeBase.ingest · KnowledgeStaging.apply · GraphWriter',
    path: 'src/synirmos/workspace/ingest.py',
  },
  graph: {
    tag: 'Source of truth', category: 'persistence', title: 'GraphDB', implementation: 'GestaltDB',
    lines: ['Versioned facts & evidence'],
    info: 'The graph is authoritative. Temporal reads pin the dataset, source-valid time and information cutoff; graph traversal and hydration verify records and evidence at that view. Graph-only queries do not require an embedding model or LanceDB.',
    api: 'ReadView · KnowledgeReader · KnowledgeBase.cypher',
    path: 'src/synirmos/storage/backends/gestaltdb.py',
  },
  index: {
    tag: 'Optional / Rebuildable', category: 'retrieval', title: 'Hybrid vector index', implementation: 'LanceDB',
    lines: ['ABox · BM25 + dense vectors'],
    info: 'ABox search can use a derived LanceDB generation bound to a graph view and index recipe. Explicit synchronization can reuse unchanged vectors. Ranked hits are candidates, not authoritative graph records or citations.',
    api: 'KnowledgeBase.sync_index · EmbeddingModel · HybridIndex',
    path: 'src/synirmos/storage/index_sync.py',
  },
  tbox: {
    tag: 'Optional / Derived', category: 'retrieval', title: 'TBox search index',
    lines: ['Search ontology terms', 'Hierarchy, BM25 & vectors'],
    info: 'The ontology term index locates classes and properties and supports hierarchy lookup. It is independent of the ABox instance index. A term definition can guide extraction, but is not evidence for an instance claim.',
    api: 'OntologyHybridIndex · KnowledgeBase.sync_ontology_index',
    path: 'src/synirmos/processing/ontology/hybrid_index.py',
  },
  retrieve: {
    tag: '04 / Read', category: 'retrieval', title: 'Cited retrieval',
    lines: ['Graph traversal or hybrid search', 'TBox + ABox kept distinct'],
    info: 'KnowledgeBase supports graph-only reads, indexed lexical, vector and hybrid routes, and optional bounded reasoning. KnowledgeSearchService exposes ontology term and graph instance search together without mixing their evidence. Results and citations go to people, apps or read-only agent tools.',
    api: 'KnowledgeBase.retrieve · KnowledgeSearchService · RetrievalContext',
    path: 'src/synirmos/retrieval/unified_search.py',
  },
  context: {
    tag: 'Optional / Feedback', category: 'retrieval', title: 'Read-only context',
    lines: ['Bounded prior graph context', 'Or agent TBox + ABox tools'],
    info: 'A pipeline can use structural context, or opt into prior graph or hybrid context. A tool-using extractor may search TBox terms and ABox instances through a configured search service. Captured context is bounded and pinned; it never writes back by itself.',
    api: 'Pipeline.context · ExposureSet · KnowledgeSearchService',
    path: 'src/synirmos/processing/agentic/search_tools.py',
  },
  staging: {
    tag: 'Optional / Review', category: 'proposal', title: 'Stage & review',
    lines: ['Inspect proposed changes', 'Apply an explicit decision'],
    info: 'Use a staging journal only when you want a review step. Staged changes remain outside the committed graph until explicitly applied. Ordinary ingestion needs no staging journal, authorization policy or job queue.',
    api: 'KnowledgeBase.staging · KnowledgeStaging · ReviewDecision',
    path: 'src/synirmos/staging/workflow.py',
  },
};

const workspace = (bounds, members) => ({ title: 'KnowledgeBase workspace', bounds, members });

// Node placement: [stage ID, x, y, width, height, optional copy override].
// Edge options: `via` is a list of absolute waypoints; `label` is [text, x, y].
export const diagrams = {
  overview: {
    title: 'Architecture at a glance',
    subtitle: 'Build an embedded knowledge graph from evidence. Add models and indexes only when useful.',
    size: [1090, 472],
    group: workspace([267, 28, 797, 413], ['write', 'graph', 'index', 'ontology', 'retrieve']),
    placements: [
      ['sources', 36, 50, 188, 100, { lines: ['Git, code, text & PDFs', 'Stable source evidence'] }],
      ['parse', 36, 182, 188, 100],
      ['extract', 36, 314, 188, 100],
      ['write', 285, 76, 223, 106, { title: 'Graph ingestion' }],
      ['graph', 545, 76, 218, 106],
      ['index', 800, 76, 246, 106],
      ['ontology', 285, 258, 223, 106],
      ['retrieve', 800, 258, 246, 106, { lines: ['Graph or hybrid search', 'TBox + ABox kept distinct'] }],
    ],
    edges: [
      ['capture', 'sources', 's', 'parse', 'n'],
      ['direct', 'parse', 'e', 'write', 'w', { via: [[240, 232], [240, 129]], label: ['No model', 240, 166] }],
      ['commit', 'write', 'e', 'graph', 'w'],
      ['passages', 'parse', 's', 'extract', 'n', { optional: true }],
      ['schema', 'ontology', 's', 'extract', 'se', { optional: true, via: [[396.5, 425], [177, 425]], label: ['Schema guidance', 293, 425] }],
      ['candidates', 'extract', 'e', 'write', 's', { optional: true, via: [[256, 364], [256, 216], [396.5, 216]], label: ['Validate first', 328, 216] }],
      ['derive', 'graph', 'e', 'index', 'w', { optional: true }],
      ['graph-read', 'graph', 's', 'retrieve', 'w', { via: [[654, 311]] }],
      ['rank', 'index', 's', 'retrieve', 'n', { optional: true }],
      ['feedback', 'retrieve', 's', 'extract', 's', { optional: true, via: [[923, 452], [130, 452]], label: ['Read-only context', 601, 452] }],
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
    size: [1346, 735],
    group: workspace([303, 35, 1015, 676], ['write', 'graph', 'index', 'validate', 'staging', 'retrieve', 'ontology', 'tbox', 'context']),
    placements: [
      ['sources', 36, 98, 216, 106], ['parse', 36, 259, 216, 110], ['extract', 36, 438, 216, 114],
      ['write', 331, 98, 238, 113], ['graph', 652, 98, 256, 113], ['index', 991, 98, 288, 113],
      ['validate', 331, 298, 238, 122], ['staging', 652, 298, 256, 122],
      ['ontology', 331, 522, 238, 121], ['tbox', 652, 522, 256, 121], ['context', 991, 522, 288, 121],
      ['retrieve', 991, 298, 288, 122,
        { lines: ['Graph or hybrid search', 'Optional bounded reasoning'] }],
    ],
    edges: [
      ['capture', 'sources', 's', 'parse', 'n'],
      ['direct', 'parse', 'e', 'write', 'w', { via: [[268, 314], [268, 154.5]], label: ['Direct structural ingest', 244, 231] }],
      ['commit', 'write', 'e', 'graph', 'w'],
      ['passages', 'parse', 's', 'extract', 'n', { optional: true, label: ['Passages + metadata', 144, 404] }],
      ['schema', 'ontology', 'w', 'extract', 's', { optional: true, via: [[144, 582.5]], label: ['Schema guidance', 236, 582.5] }],
      ['candidates', 'extract', 'e', 'validate', 'w', { optional: true, via: [[287, 495], [287, 359]], label: ['Proposals', 299, 466] }],
      ['validated', 'validate', 'n', 'write', 's', { optional: true, label: ['Validated records', 435, 253] }],
      ['derive', 'graph', 'e', 'index', 'w', { optional: true, label: ['Sync', 949, 136] }],
      ['graph-read', 'graph', 's', 'retrieve', 'nw', { via: [[780, 233], [1063, 233]], label: ['Pinned graph read', 920, 233] }],
      ['rank', 'index', 's', 'retrieve', 'n', { optional: true, label: ['Ranked candidates', 1135, 262] }],
      ['index-terms', 'ontology', 'e', 'tbox', 'w', { optional: true }],
      ['term-search', 'tbox', 'e', 'retrieve', 'w', { optional: true, via: [[951, 582.5], [951, 359]], label: ['TBox term results', 951, 469] }],
      ['feedback', 'retrieve', 's', 'context', 'n', { optional: true, label: ['Read-only context', 1135, 469] }],
      ['use-context', 'context', 's', 'extract', 'w', { optional: true, via: [[1135, 678], [18, 678], [18, 495]], label: ['Pinned, bounded input', 643, 678] }],
      ['stage', 'validate', 'e', 'staging', 'w', { optional: true, label: ['Review', 610, 342] }],
      ['apply', 'staging', 'n', 'write', 'se', { optional: true, via: [[780, 257], [509.5, 257]], label: ['Explicit apply', 645, 257] }],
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
