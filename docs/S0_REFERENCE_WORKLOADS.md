# S0: what works before changing the API?

[Stage S0](EPIC_PRIORITY_ARCH_SIMPLIFICATION.md#s0--establish-reference-workloads-and-measure-current-friction)
· [#155](https://github.com/mylonasc/synirmos/issues/155) · slice A

Run from a checkout. The [example](../examples/onto_kg/reference_workloads.py)
uses temporary Git objects and GestaltDB stores, synthetic text and explicit
fixture grants. No network, user repository, model, index or secret is needed.

```sh
uv run python -m examples.onto_kg.reference_workloads
uv run pytest examples/onto_kg/tests/test_reference_workloads.py -q -rx
```

Keep these inputs stable as the implementation changes. The target answers below
are hand-labeled oracles, **not** extracted facts fed back to the system. The
initial runner measures Git capture and scoped lexical retrieval. No inference,
entity linking or hybrid quality score can be deduced from those operations.

## Repository: what changed relative to each parent?

Four commits, fixed timestamps, one merge. Relative to the rename branch the
merge deletes `docs/legacy.md`; relative to the delete branch it renames
`src/auth/login.py` to `src/auth/gateway.py`. Use the actual parent SHA in each
change ID. The current source gets both diffs right but labels the second one
`first-parent` too ([S2 evidence](https://github.com/mylonasc/synirmos/issues/157#issuecomment-8046530418)).

S2/S3 target: follow `merge → HAS_CHANGE → rename → new file → DEFINES → Gateway`.
The folder path is `src → auth → gateway.py`. The docstring explicitly says
“Gateway depends on Keycloak.” The Markdown guide independently supports that
relationship. An unchanged blob moved between paths is not a new definition
to extract twice. A deletion has no new file. Today the fixture checks the
captured blob using Python's AST as an independent oracle; it does not claim the
relationship was persisted.

## Technical corpus: which project supplied this answer?

Three documents, two projects. Query `Gateway Keycloak` with top-k 1. The
two-project query returns the conflicting Hermes guide. The Apollo-only query
must return one complete citation from Apollo's guide, with no Hermes content.
Both checks pass using `Session.retrieve()`. This is literal substring search;
the broad result is a competing first hit, not a measurement of BM25 relevance.

S4/S5 target: repeat with indexed retrieval. `GW` is an alias for `Gateway`,
a `Service` and therefore a `Component`. The Apollo guide supports
`Gateway requires Keycloak`. Under its inverse declaration, `Keycloak supports
Gateway` should be reported as inferred with the same permitted evidence.
John Smith maintains GW and Jane Smith maintains the scheduler. A surname alone
does not justify merging their identities. No Hermes premise may contribute to
an Apollo-only inference or citation.

## Growing corpus: can an old alias keep influencing new answers?

| Observation day | Input / check | Expected answer |
| --- | --- | --- |
| 0 | A: maintainers note and a day-5 observation valid since day 0 | `JSmith` supported; `FutureOnly` hidden |
| 1 | Reopen, add B: “Smith introduced the gateway.” and a second owner of identical future text | Only the day-1 occurrence visible; John is a candidate, not a proven identity |
| 2 | Reopen, submit corrected maintainers text with same key, replay | Stable new revision ID; old alias absent from current context after replacement |
| 1 revisited | Read historical state after replay | Original alias citation still available |

The current facade preserves the distinct occurrences, observation horizon,
historical answer and replayed revision ID. **Appending changed text is insufficient
to withdraw the old citation.** Both texts remain searchable. Do not treat
`ingest_document` as a replacement operation. S3 must specify explicit replacement
semantics; S6/S7 must verify the old alias disappears from current feedback and
search after replacement, without erasing history or independent support
([evidence](https://github.com/mylonasc/synirmos/issues/158#issuecomment-8046530437)).

The two strict expected failures capture missing target behavior. Convert each to
a passing regression when its owning stage implements it. They do not waive those
stages' correctness requirements. No existing store or API migration in S0A.

## Initial observations for S0B

Run `uv run --extra rag pytest examples/onto_kg/tests/test_native_baselines.py -q`.
Two probes pass. The parameterized Cypher pattern selects a stored `REQUIRES`
edge. Mapping its IDs to a fact in the compiled ontology yields the inverse in
the Datalog result; a separate service also receives its superclass type. Plain
Cypher does not gain a `SUPPORTS` edge from evaluating that program. S5 must
request inference explicitly. LanceDB's typed project prefilter selects Apollo
at k=1 in both FTS and vector search despite Hermes winning both unrestricted
queries. These tests establish backend behavior, not Synirmos pushdown or ANN.

Python 3.11.14, GestaltDB 0.18.1, Synirmos library revision `9051be9`.
There are 15 direct Synirmos imports across the fixture. Each technical or
growing read reopens the store; writes explicitly construct approval, policy,
validity and observation fields. The growing run performs four write sessions
and seven reads, including historical checks.

| Whole fixture | First invocation (ms) | Median of next five (ms) |
| --- | ---: | ---: |
| Git | 2.16 | 1.27 |
| Technical | 173.37 | 95.10 |
| Growing | 264.83 | 263.75 |

One local run with concurrent checks, fresh temporary directory per invocation,
same interpreter throughout. Time each call to `repository`, `technical`, then
`growing` with `time.perf_counter()` including setup and handle closure but
excluding imports, printing and directory cleanup. These are exploratory timings,
not cold-cache numbers or performance gates. S0B still requires controlled cost
measurements, native capability probes, migration inventory and regression budgets.
