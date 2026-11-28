# D2 text capture and chunking

Initial D2/#13 checkpoint: explicit capture, frozen source pages and byte-mapped
recursive chunking are implemented. Shared structural Markdown parsing and
repository consumer convergence are still active; this is not full D2 or the
end-to-end ONTO-KG PoC. Run `examples/onto_kg/notebooks/D2_text_sources.ipynb`
for the offline seam example.

## Small, separate responsibilities

- `sources/text_document.py`: explicit bytes/text/file acquisition, immutable
  captured values and a bounded frozen source manifest/content-reader handle.
- `parsing/text.py`: strict UTF-8 decoding and original-byte coordinate mapping.
- `parsing/chunking.py`: concrete LangChain recursive-split adapter. No Git,
  database, ontology, agent, model credentials or network is needed.
- Existing `core.documents` identities/spans/limits remain authoritative; there
  is no second document identity scheme or LangChain `Document` metadata contract.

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
Chunk identity fingerprints adapter/library version, settings, separators,
overlap/source-map algorithm and absence of a tokenizer. Changing any of these
requires new artifacts; occurrence identity additionally binds revision/span.

Input bytes and output count are bounded; one oversized input/output fails
explicitly, never silently clips evidence. LangChain materializes its split list
and the UTF-8 map uses per-character storage: these serialization/character limits
are not hard RSS or deadline guarantees. Character limits are not model token
limits. The notebook reports source/chunk bytes; embeddings are not generated
at this D2 seam.

## Extension boundary

Acquisition, structural parsing and chunking remain independently callable.
Reuse existing Markdown/Python capabilities behind the pure parsing boundary;
do not keep duplicate Git/document parsers or add speculative parser registries.
Additional formats, encodings, tokenizer policies and persistent content stores
need concrete adapters/tests, not options silently changing this format.
