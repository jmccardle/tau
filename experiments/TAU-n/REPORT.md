# TAU-n: `Tree.search` fails early on invalid BM25 parameters

Base: 8dbe0c44 (D38). Branch: `exp/TAU-n-search-validate`.

## Why `[]`

`Index::search` (`crates/tau-core/src/search.rs`) scores each node with
`idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * len / avg))` and keeps only nodes with `score > 0.0`.
With `k1 = -1` the numerator is 0 (and a negative `k1` makes denominators go negative or zero);
with `b = 2` a long text's denominator can go to or below 0. Scores come out 0, negative, or NaN,
and the `score > 0.0` filter drops them all, so the caller sees `[]`, indistinguishable from
"nothing found". The Python binding (`crates/tau-py/src/view.rs`) passed the numbers straight
through. Only `recall.Options.__post_init__` checked them.

## Rules (all in core, `Tuning::check` and `Index::search`)

| parameter | rule | verdict and reason |
|---|---|---|
| `k1` | finite and at least 0 | error. 0 is BM25's "held or not"; negative has no meaning; inf makes the score NaN/degenerate; NaN poisons every comparison |
| `b` | 0 to 1 inclusive (NaN fails) | error. It is a length-normalisation interpolation weight |
| `limit` | 1 or more | error. Asking for zero nodes is a mistake that otherwise looks like "nothing found"; matches `recall`'s existing rule. Python takes `i64`, so `-3` gets the same message (was `OverflowError`) |
| `query` empty or with no words | accepted, `[]` | legitimate: a real question whose answer is no node (e.g. `"a 7 !"` has no words by D38's tokeniser) |
| `at` not a node | `NoSuchNode`, as before | unchanged; number checks run first |

Errors: new `tau_core::search::SearchError { Tree(Error), Invalid { name, value, range } }`
(glossary entry added). Message: `k1 must be finite and at least 0, not -1.0`. In Python it is a plain
`ValueError` (new private `Failure::Refused`), no new exception class, so the public surface is
unchanged apart from the docstring.

## Recall

`Recall` still validates its options when read (so a bad `extensions.recall` config fails the call
as before). Its rules and wording now match core: `recall.k1 must be finite and at least 0, not -1.0`
(it previously accepted NaN/inf for `k1`) and `limit must be 1 or more, not 0`. A behavior test
checks the option messages equal `Tree.search`'s with the `recall.` prefix. It does not call core
because `Options` is built from config before any tree exists and core exposes no public check
function; adding one was judged more surface than a held-together duplicate of two comparisons.
Python prints NaN as `nan`, Rust as `NaN`; the only wording difference.

## Caller audit

- `python/tau/_recall.py:206`, the only `Tree.search` call in the repo outside tests: passes
  `limit + 1` (at least 2, after its own `limit < 1` check) and `Options` values already
  validated. Nothing rejected; does not rely on `[]` from bad parameters.
- `crates/tau-py/src/view.rs`, the only `Index::search` call besides tests (binding).
- `code` mode's `recall()` goes through the `recall` tool, so the same path.
- `python/tau/_search.py`, `tests/behavior/test_search.py`, `search` tools in
  `examples/speculative/forest.py` and `tests/behavior/test_tools_future.py`: the web `search`
  tool, unrelated (own 1 to 20 limit rule).
- Existing tests: `crates/tau-core/tests/search.rs` and `test_recall.py` use `k1`/`b` of 0 to 1.2 and
  limits of 1 or more; the one assertion on wording (`"limit is 1 or more"`) was updated.
  No docs/examples call `Tree.search` with out-of-range numbers (`docs/guide/built-ins.md` is
  updated). No caller relied on silent `[]`.

## Tests

Rust (`crates/tau-core/tests/search.rs`): refusals with exact messages (k1 -1, NaN, inf; b 2, -0.1,
NaN; limit 0), accepted ends (k1 0, b 0, b 1, large k1), empty/no-word query is `Ok([])`, number
check precedes node lookup.
Python (`tests/behavior/test_recall.py`): `Tree.search` raises `ValueError` with exact message for
each bad value and for limit 0 and -3; ends and empty query accepted; Recall options fail with the
same wording.
Run: `cargo test -p tau-core --test search` (11 pass); full `tests/behavior` at `-n 2`:
5286 passed, 18 skipped. clippy and ruff clean.

Docs checks (follow-up): built `tokens/` in-tree (`maturin develop --release --locked`, wheel
`ffwf-tau-tokens` 0.18.2, installed in the worktree venv), then `scripts/stub_docs.py --check` and
`scripts/api_docs.py --check` both pass ("up to date"). No drift: the hand edits to `_core.pyi`
and `docs/reference/records.md` matched what the generator wants, so nothing was regenerated.
