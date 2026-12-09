# TAU-m: top-k selection and a sparse accumulator for `Index::search` (D38)

Implementation and correctness only. Timing is a later pass (see the bench below).

## Change
`crates/tau-core/src/search.rs`, `Index::search` (what `Tree.search` and recall call; Python and PyO3
APIs unchanged). Before (TAU-l tip 80e66bd8): a `vec![0f64; N]` score per query, a scan of all N
scores, a sort of every match. After: a `HashMap<node, score>` touched only by nodes in the query
words' postings, then a bounded `BinaryHeap` (min-heap of size `limit`) over it. Query cost is now
postings + k log k rather than N + m log m. Scores are summed in the same word order, so they are
bit-for-bit what the dense array held. `limit == 0` returns early with nothing.

## Tie-break finding
The old code HAS a deterministic, total tie-break: `b.1.total_cmp(&a.1).then(b.0.cmp(&a.0))` (score
descending, then higher node id, i.e. the newer node, first; the doc comment says so and
`between_equal_matches_the_newer_node_is_first` tests it). The heap orders by the same
`(score.total_cmp, id)` key, so the requirement is **exact ranking equality**, not set equality.

## Equivalence (unit tests in `search.rs`, `mod tests`)
The old algorithm is kept as a `#[cfg(test)]` oracle (`search_dense`); both run on the same index.
- `top_k_is_the_dense_sort` (proptest, 40 cases): random branching trees up to 120 nodes, 12-word
  vocabulary (many ties), 15 queries per case x limits {random 0..40, 0, 1, usize::MAX} x scope
  {session, history at middle, history at tip}: 600 distinct queries, 7200 comparisons.
- `top_k_is_the_dense_sort_at_several_sizes`: 500 queries on each of 1, 7, 100 and 2000 nodes with
  limits {0, 1, 3, 10, 5000} (5000 > matches) and random history scope; 2000 nodes alone resolved
  33883 adjacent equal-score pairs, 990 at 100 nodes.
- Result: identical node ids in identical order everywhere; scores bit-identical (asserted within
  1e-9). Tie reorders: **none** (zero differences).

## Tests (-n 2, CARGO_BUILD_JOBS=2)
- `tests/behavior` full: 5294 passed, 18 skipped. `tests/behavior/test_recall.py`, `test_search.py`
  and `tests/core`: 272 passed, 1 skipped.
- `cargo test -p tau-core`: all pass (incl. existing `tests/search.rs`, 7 tests); `cargo clippy
  -p tau-core --all-targets` clean.

## Bench (before/after), one command
```sh
experiments/TAU-m/ab.sh                      # N = 10000 50000 200000
SIZES="1000 10000" experiments/TAU-m/ab.sh   # smoke
```
Adds a detached worktree of 80e66bd8 (`BASE_DIR`, default `../<repo>-ab-base`), copies the TAU-a
`search_scale.rs` harness (brought in unchanged at `crates/tau-core/examples/search_scale.rs`) into
it, builds both with 2 jobs, runs each pinned to cores 0,1, writes `before.jsonl`/`after.jsonl`
and prints a p50/p99 table. Check `uptime` first.

## Smoke result: NOISY (loadavg ~6-7 on 8 cores; N = 1k and 10k only; 1 run)
Do not read these as a verdict. The 200k point, where the O(N) term mattered, was not run.
At 10k the typical queries are within noise or slightly SLOWER after (3w p50 0.082 -> 0.103 ms, 6w
0.155 -> 0.215 ms); 1w and common-word are equal. Idle search 0.014 -> ~0.000 ms (no N-long zero
fill). Plausible reading, untested: at N <= 10k with 1.8 kB/node a multi-word query already touches a
large share of nodes, so SipHash `HashMap` inserts cost more than the dense array they replace;
the win should appear only where matches << N (200k, rare words). If the quiet run shows a loss,
candidates are a faster hasher or a reusable dense scratch plus a touched-list (same big-O, no
hashing); neither was done here. Raw: `before.jsonl`, `after.jsonl`.
