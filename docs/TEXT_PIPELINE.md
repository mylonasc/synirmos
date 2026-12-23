# Text capture, parsing, chunking and lexical projection

Explicit capture, frozen source pages, shared Markdown/plain-text parsing,
byte-mapped recursive chunking and a lexical Document→Section→Chunk projection
work without a repository. Repository content coordination reuses the same
Markdown parser; Python/code extraction remains repository-specialized. Run
`examples/onto_kg/notebooks/D2_text_sources.ipynb` for the offline seam example.

## Small, separate responsibilities

- `sources/text_document.py`: explicit bytes/text/file acquisition, immutable
  captured values and a bounded frozen source manifest/content-reader handle.
- `parsing/text.py`: strict UTF-8 decoding, original-byte coordinates and one
  shared Markdown/plain-text parser (`TextParser`) behind the `DocumentParser` port.
- `parsing/markdown.py`: CommonMark structure reused by standalone and repository
  adapters; no substring-guessed link spans.
- `parsing/chunking.py`: concrete LangChain recursive-split adapter behind the
  `DocumentChunker` port. No Git, database, ontology, agent, model credentials
  or network is needed for capture/parse/chunk.
- `storage/document.py` + `storage/mappings/document.py`: minimal lexical
  Document→Section→Chunk profile/projection streaming lazily into the same
  neutral writer as repositories, recording exact `parser_fingerprint` and
  section byte spans. `KnowledgeStore.ingest_document` and `ingest_text`
  accept injected `DocumentParser` and `DocumentChunker` ports directly. No
  repository configuration or second identity scheme.
- Existing `core.documents`/`core.parsing` identities/spans/limits remain
  authoritative; there is no LangChain `Document` metadata contract.

Callers supply `TextDocument` with a qualified source/native key and explicit
`RevisionTiming`. Capture does not invent clocks, repository IDs or historical
availability. This adapter accepts observation-time availability only; a source
that authenticates historical availability needs its own evidence-verifying
specialization. UTF-8 bytes, including BOM/CRLF/whitespace, are preserved exactly.
Undecodable bytes can be captured; decoding fails explicitly at the parser.

`capture_file(root, relative_path, ...)` reads one selected regular file beneath
an explicit root, using Linux descriptor-relative no-follow opens for every
selected component. It rejects absolute/dot paths, symlinks, nonregular files,
oversized input and detected changes during the read. It neither enumerates
directories nor executes content. The captured bytes, not the subsequently
mutable original file, are the revision evidence. The caller must control the
selected root and input; metadata checks are not an adversarial file signature.

`TextDocumentSource` binds a bounded frozen manifest to one source instance and
one observation per native key. Selection is explicit; empty means none, unknown
keys fail, and continuation binds capture/selection/order/limits. Reusing the
handle replays the same observation without file access. Its content reader
only admits references present in that handle, verifies hashes/lengths and
enforces byte limits. A content hash is not a global access grant.

## LangChain reuse and source-map decision

Evaluated `langchain-text-splitters` **1.2.0**, bounded to `>=1.2,<1.3`, separately
from the full LangChain/community stack. `RecursiveCharacterTextSplitter` is
used directly with literal paragraph/newline/space/character separators,
`keep_separator="start"`, no whitespace stripping and zero library overlap.

The library's `create_documents(add_start_index=True)` uses `text.find` to guess
offsets. We do **not** use it: repeated text can give ambiguous placements, and
its offsets are characters rather than original bytes. Instead each returned
piece must match the next sequential source slice, and all input text must be
covered before any chunk is yielded. An explicit UTF-8 prefix map translates
character positions to original byte spans, accounting for a stripped leading
BOM while retaining CRLF. No substring search recovers provenance.

Requested overlap is an adapter policy: partition at most
`chunk_characters - overlap_characters`, then prepend up to that many preceding
characters. This yields exact reproducible overlap and bounded character length
without assuming the library guarantees exact overlap at recursive boundaries.
Headings and whitespace remain in original text, not transformed loader output.
Opt in to section alignment with `LangChainChunker(settings, section_parser=TextParser())`.
The recursive split and overlap restart at each parsed heading/section start;
no chunk straddles two sections. The parse must be complete and the chunk
artifact binds the parser fingerprint. With no `section_parser`, defaults and
existing chunk identities are unchanged. Existing captures are not re-chunked.
Chunk identity fingerprints adapter/library version, settings, separators,
overlap/source-map algorithm and absence of a tokenizer. Changing any of these
requires new artifacts; occurrence identity additionally binds revision/span.

Input bytes and output count are bounded; one oversized input/output fails
explicitly, never silently clips evidence. LangChain materializes its split list
and the UTF-8 map uses per-character storage: these serialization/character limits
are not hard RSS or deadline guarantees. Character limits are not model token
limits. The notebook reports source/chunk bytes; embeddings are not generated
during parsing.

## Shared parsing and lexical projection

`TextParser.parse(revision, data)` accepts only explicit `text/plain` and
`text/markdown` media types, verifies content hashes, decodes strict UTF-8
without normalizing whitespace/CRLF and maps every structure span back to
original bytes. A leading BOM is skipped by the byte map; code-block text may
be CommonMark-normalized while its span still encloses the original block.
Link spans conservatively enclose the inline block: markdown-it exposes block
maps, not exact token coordinates, so no substring search invents finer offsets.
`ParsedDocument` binds every span to the exact revision/content; mismatched
bytes, media types, encodings, oversized inputs and cross-revision use fail
explicitly. Parser/library/settings/media/encoding/source-map behavior is
fingerprinted; changing it requires new artifacts.

`DocumentMapper.project(revision, parsed, chunks, data)` emits
entities-before-edges: one `Document`, one `Section` per parsed section and one
`Chunk` per occurrence with cited `text`, then `PART_OF` (section→document,
chunk→enclosing section or document) and ordered `NEXT_CHUNK` edges. Chunk
text comes from the caller-owned bytes via verified spans, never a stored copy.
Cross-source revisions, mismatched parses/chunks and unverified bytes fail;
empty documents project a lone `Document`. The same bounded
`iter_write_batches` + neutral writer + explicit policy path persists it;
exact replay adds no commits. The [text notebook](../examples/onto_kg/notebooks/D2_text_sources.ipynb) demonstrates this
lexical PoC on a disposable LMDB store, including section/child/sequence reads.

## Evidence and extension boundary

Acquisition, parsing, chunking and lexical mapping remain independently callable
through `DocumentSource`/`ContentReader`/`DocumentParser`/`DocumentChunker`
ports. Markdown structure is shared; repository snapshot/code coordination stays
explicitly specialized and must not duplicate the Markdown implementation.
Tests: `tests/test_text_document.py`, `tests/test_parsing.py`,
`tests/test_chunking.py`, `tests/test_document_mapping.py`. Ontology-guided
extraction and retrieval consume these values through their own adapters;
see [guided extraction](GUIDED_EXTRACTION.md) and [retrieval](RETRIEVAL.md).
Additional formats, encodings, tokenizers and content stores need concrete
adapters/tests, not speculative registries or silent options.

## Use your own text format

The [staff notes example](../examples/onto_kg/notebooks/custom_parser.ipynb) turns each line into a section, stores the structure, then selects one line for extraction. Choose the component that owns the change:

| What differs? | Implement or configure |
| --- | --- |
| How bytes arrive | Capture an explicit selection with `DocumentSource`. |
| What counts as a section | Implement `DocumentParser.parse(revision, data) → ParsedDocument` from `synirmos.core.ports.documents`. |
| Which passages to search or extract | Supply a `DocumentChunker`. Choose section alignment explicitly when you need each chunk to belong to a single section. |
| Which relationships to propose | Compile an [ontology](ONTOLOGY_COMPILATION.md) and select an [extractor](EXTRACTION_BOUNDARY.md). |

`KnowledgeStore.ingest_text` uses the built-in parser and chunker. To supply your own, call the ports directly and pass the results to `DocumentMapper.project`. Bound input size before decoding and record the parser version and settings. `decode_utf8` maps decoded positions to byte spans, including after a leading BOM. Avoid searching for each quote in the whole document: duplicates are ambiguous and repeated scans add work.
