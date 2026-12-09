# TAU-l: `nearest_beside` without the per-step history walk

Base `8dbe0c4482cfc950b1f2fe7168743057fab20951`; found by TAU-j (`experiments/TAU-j/REPORT.md` on `exp/TAU-j-perf`): `_code_hooks.hooks_on` calls `tau._parents.nearest_beside` once per step, and it read `Tree.children` and `Tree.node` for every node of the history, hook or no hook: O(n) a step, O(n^2) a session.

## Semantics (unchanged)

`nearest_beside(tree, at, kind)` is the data of the nearest `Custom` node of `kind` that is a child of a node on the walk of `at`; if the walk has none, the walks of that walk's `derived_from` / `copied_from` nodes (compaction and prune lines), nearest first; the walk of a `job` node's sources is not entered. Within one node, the newest such child wins. Callers: `hooks_on` (`code_hooks`) and `reads` (`code_reads`).

## Design

A node is written once, never changed or removed, and ids are dense (`len(tree)` is the next id). So "which `Custom` nodes of each kind hang beside which node" only ever grows. `_parents._Beside` holds, for one tree, `kind -> parent id -> [child ids]` for `Custom` nodes, plus `scanned`, the id up to which it has read. Each `nearest_beside` call first reads only the nodes added since the last call (`sync`), then:

1. `tree.node(at)` (so a bad `at` is still `NoSuchNode`).
2. No node of `kind` anywhere in the tree: return `None`. No walk, no `children` call. This is the case TAU-j measured.
3. Otherwise the original algorithm (walk of `at`, then derived/copied walks, `seen`, job stop) with `tree.children(id)` + `tree.node(child)` per node replaced by a dict lookup; only the hit reads one node. Still one `tree.walk` per source (the step already makes one in `pre_sample`).

The index is per `Tree` object, kept in a module dict keyed on `id(tree)` with the tree held in the entry (so the id cannot be reused), newest 4 kept. A resumed session is a new `Tree`, indexed once from the store.

## Invalidation rules

There is nothing to invalidate by event: the index is a function of an append-only record, and the tail is re-read on every call. Per operation:

| operation | why the answer stays right |
|---|---|
| a `code_hooks` node written beside an old node, after a lookup | `sync` reads the new node before answering |
| fork / branch | a fork is an append to a non-tip node; the node is read; each branch's walk decides what it sees |
| cursor move, undo | `at` changes, the index does not; the answer is a function of `at`'s walk |
| compaction, prune | copies and summaries are appended with `copied_from` / `derived_from`; those edges are read from the nodes at query time, not cached |
| resume from the store | new `Tree` object: new index, built from the loaded nodes |
| another session / tree | keyed by tree identity, never shared |
| `job` node | the stop at a job's source is kept in the walk, not in the index |

No cached *answer* is kept (so nothing can go stale), only the index of what exists. The residual cost with a hook present is the walk (a Rust call plus a Python loop with dict lookups); the same walk is made by `pre_sample` already.

## Tests

- `tests/core/test_nearest_beside.py`: property test, 12 seeds, random histories (appends to random nodes = forks; `Custom` nodes of `code_hooks`, `code_reads`, `job`, `other`; random `copied_from` / `derived_from`; queries between writes; a resume from the store every third round) comparing every `(node, kind)` answer against the original full walk (kept in the test). Targeted tests: node hung beside an old node after a lookup, fork, copy/derive, job stop, per-tree isolation, bad `at`, and a counting proxy showing no `children` and no `walk` call, and at most the new node plus `at` read per question, when no node of the kind exists. A mutation (skip `sync` once the index is non-empty) fails 14 of them.
- `tests/behavior/test_code_hooks_cache.py` (Harness): install seen on the next step, undo before / back to the install, fork with its own hook, prune, resume from the store (the hook still answers with no model call). `test_a_hook_is_kept_on_a_pruned_line` in `test_jobs.py` already covers prune end to end.
- Result: `pytest tests/behavior tests/core -n 2` (2 cores): 5418 passed, 19 skipped, which includes `test_code_mode`, `test_jobs`, `test_recall` and both new files. pyright clean on the changed files.

## Bench (not yet measured: run in a quiet window)

```
. .venv/bin/activate && experiments/TAU-l/bench/compare.sh          # n=100/200/400/800, CodeMode() on, 7 reps, 2 cores
REPS=3 NS="100 200" experiments/TAU-l/bench/compare.sh               # smoke
MODES="cm off" experiments/TAU-l/bench/compare.sh                    # add the extensions-off reference
```

`steps.py` is TAU-j's harness, unchanged but for printing which `tau` it imported. The baseline is `git archive 8dbe0c4 python tests/behavior` in `$TMPDIR` with this checkout's compiled `_core` (the script refuses to run if `crates/` differ), so one build serves both sides.

Smoke run, **NOISY** (load average ~1.5 and falling, 3 reps, other jobs on the box; do not quote): n=100 before 8.12 / after 7.20 ms/step; n=200 before 10.41 / after 7.76 (min 9.80 / 3.43). It shows the script works and the direction, nothing more.
