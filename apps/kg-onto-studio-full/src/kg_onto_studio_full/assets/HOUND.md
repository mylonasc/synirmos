# `hound_of_the_baskervilles.txt`

The complete 15-chapter public-domain novel *The Hound of the Baskervilles*
(A. Conan Doyle, 1902), 360,867 bytes, captured by the Sources pane's
**Hound of the Baskervilles (15 chapters)** sample as 15 immutable Markdown
chapter sources for full-length extractor testing.

- Byte-identical to
  [`examples/drammar_sherlock/assets/hound_of_the_baskervilles.txt`](../../../../../examples/drammar_sherlock/assets/hound_of_the_baskervilles.txt),
  pinned in `demo.py` by SHA-256
  `3c3e43511782f4be9a74587b2ffdc4d69fd6b982b572659375b6d41a4acb7f2b`;
  `demo.hound_chapters()` refuses to split a file with a different digest.
- The chapter-heading split and Markdown wrapper mirror
  `examples/drammar_sherlock/pipeline.py`, so the same 15-chapter reading
  order and chunk determinism apply.
- Do not hand-edit: any byte change fails the digest guard and the
  `tests/test_hound_sample.py` regression suite.
