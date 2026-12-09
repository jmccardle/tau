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

## Third arm: dense scratch + touched list
`Index` now also holds `scratch: Vec<f64>` (node count long, all 0.0 between searches, grown only)
and `touched: Vec<u32>`. The dense arm adds into `scratch`, pushes an id the first time its slot is
written (slot was 0.0; a term is always > 0), builds the same top-k heap over the touched ids only,
then zeroes just those slots; the array is never cleared. Select an arm with the environment variable
`TAU_SEARCH_ARM=hash|dense` (read once per process; default `hash`; any other value panics). Both arms
sum each node's terms in the same word order, so scores are bit-identical to the oracle's.
Equivalence tests now run every case through both arms (`search_arm`), assert exact id order and
`to_bits()` equality of scores (stricter than 1e-9), and assert the scratch is all 0.0 and `touched`
empty after each search. Result: 0 differences, 0 tie reorders, both arms.

## Bench: three arms, one command
```sh
experiments/TAU-m/ab.sh                      # N = 10000 50000 200000
SIZES="1000" experiments/TAU-m/ab.sh         # smoke
```
Arms: `base` = 80e66bd8 in a detached worktree (`BASE_DIR`, default `../<repo>-ab-base`) with the
TAU-a `search_scale.rs` harness copied in unchanged; `hash` and `dense` = this checkout, one build,
`TAU_SEARCH_ARM` set per run. Each runs pinned to cores `CPUS` (default 0,1), 2 build jobs. Writes
`base.jsonl`, `hash.jsonl`, `dense.jsonl` and prints one table of p50/p99 ms (base | hash | dense),
flagging any row whose mean hits differ between arms. Check `uptime` first.

## Smoke result: NOISY (loadavg ~6 on 8 cores, N = 1k only, 1 run)
Proves the script runs and the arms return the same hit counts. At 1k, typical 1w/3w/6w p50 ms:
base 0.003/0.010/0.019, hash 0.002/0.013/0.024, dense 0.002/0.007/0.011; idle 0.003 / ~0 / ~0.
Not a verdict; the 10k/50k/200k timing belongs to the quiet block. Earlier hash-arm smoke at 10k
(also noisy) showed it slightly slower than base on 3w/6w; the dense arm is the candidate fix.

## Merge candidate (exp/TAU-m-merge-candidate)
The quiet-window timing (QUIET-RUN-2026-12-09.md) picked the dense arm at every size, so only it ships.
`TAU_SEARCH_ARM`, its env read, and the hash arm are gone; `Index::search` always uses the dense scratch
plus touched list. The old dense-sort search stays as the `#[cfg(test)]` oracle, and the proptest,
multi-size and scratch-reset tests now compare dense against it. `ab.sh` is now two arms, base vs
branch (writes `base.jsonl`, `branch.jsonl`); the recorded `hash.jsonl` / `dense.jsonl` stay as the
three-arm evidence.
