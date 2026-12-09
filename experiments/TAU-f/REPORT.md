# TAU-f: coverage and stress for D36-D38 (jobs, script hooks, code mode)

Branch `exp/TAU-f-coverage`, from TAU-l's tip `80e66bd8`. New tests only; no change under `python/` or `crates/`.

## Modules

- `python/tau/_jobs.py` (D36), `python/tau/_code_hooks.py` (D37), `python/tau/_parents.py`
- code mode: `_code_mode.py`, `_code_run.py`, `_code_state.py`

## Coverage (pytest-cov, branch-less line coverage, existing + new files named below)

Measure with `COVERAGE_CORE=sysmon`. A script runs in its own thread under `sys.settrace`
(`_code_run.py`), which the default tracer cannot see: with the default core `_code_mode.py` reads
76% and the numbers below are 20 points low. Run: `COVERAGE_CORE=sysmon pytest --cov=tau -n 2 tests/behavior/test_jobs*.py tests/behavior/test_code_mode.py tests/behavior/test_code_hooks_cache.py tests/behavior/test_agents.py`.

| module | before | after | uncovered after |
|---|---|---|---|
| `_jobs.py` | 91.6% (21 of 251 missed) | 98.8% (3 missed) | 173 (an interrupted result), 183 (a step that `Failed`), 331 (`_close` when not started: a guard) |
| `_code_hooks.py` | 96.6% (1) | 100% | none |
| `_parents.py` | 98.8% (1) | 98.8% (1) | 129 (a diamond in `derived_from`; needs a node of both histories) |
| `_code_mode.py` | 95.5% (12) | 95.5% | unchanged, already under 5% |
| `_code_run.py` | 94.4% (7) | 94.4% | unchanged |
| `_code_state.py` | 94.6% (7) | 94.6% | unchanged |

Goal (under 5% uncovered in `_jobs` and `_code_hooks`) is met: 1.2% and 0%.

## Client modes

The behavior suite runs every test four times (`tests/behavior/conftest.py`): `local` (in-process
`Harness`), `remote` (a real `Server` on a Unix socket, the wire `tau serve` speaks), `http` (the
HTTP edge) and `eager` (local, on `asyncio.eager_task_factory`). All new tests run in all four.
There is no test of a real `tau serve --no-http` subprocess running jobs: its only provider
(`MOCK`) answers with text and never calls a tool, so it cannot start a job. No `tau serve`
process was started in this work (`pgrep -af "tau serve"` at the end: none; see the last section).

## New tests

- `tests/behavior/test_jobs_edges.py`: `background` of a wrong type, arguments that are not JSON or
  not an object, `sleep` out of range, a job cancelling itself, a job aborted mid-call, a
  cancelled job reopened and sent a message, a starter closed before its job ends, malformed
  `job` and `code_hooks` nodes (the step fails with the stated `ValueError`).
- `tests/behavior/test_jobs_stress.py`: 8 jobs finishing in a shuffled order, released at once,
  half raising; 8 scripted jobs sending while they run (per-job order kept, nothing lost); cancel
  while a hook runs (the script's loop stops); a hook cancelling another job and refused cancelling
  itself; a hook that raises on every message; a script that raises; a cancel and a finish in the
  same turn; a fork while a job runs; resume with a job in flight (plain job and bot); 200
  start/cancel rounds of a tool job and of a script job checking tasks, threads and descriptors.

## Findings

### Bug 1: a copy of a job's cursor ends the job it copies (`_jobs.py`)

Tests (xfail, strict): `test_a_fork_of_a_running_jobs_cursor_does_not_end_the_job_early` and
`test_a_fork_made_before_a_jobs_call_does_not_run_the_call_again`, in `test_jobs_stress.py`.

A job's cursor is found by its walk holding the `job` node (`_on`, used by `pre_sample` and
`post_step`), so any cursor opened on a node of that line (a fork, `open(at)`, a client's
"branch here") is taken for the job. Two ways to see it:

1. Open a cursor on the job's running cursor's node and send it a message. The copy's step is
   halted by `pre_sample` ("has made its call: a job with no hook takes no other message"), and
   `post_step` of the copy writes `job_done` beside the shared `job` node and tells the starter
   `[job:0:1] slow was halted: ...`. `_over` then holds for the real job: its result, when the
   call ends, is never reported (`post_step` returns early), and `jobs` no longer lists it.
2. Open a cursor on the message that began the job (before its call). `pre_sample` answers the
   copy with the call again: the tool runs twice, and whichever ends first is reported as the job's.

Root cause: the job's identity is the line of nodes, not the cursor; `job_done` is a tree-wide fact
written by whichever cursor's step ends first. The label `job:P:N` names exactly one cursor.
Suggested fix (not made, not trivial: it touches `pre_sample`, `post_step` and `_open`): act only
on the cursor that carries the job's label, and treat any other cursor on the line as an ordinary
cursor with no model asked (or refuse it).

Issue draft:

> **A fork of a running job's cursor ends the job and loses its result**
> Start `slow(background=true)`, open a cursor on the job cursor's node (`client.open(at)`),
> send it "hi". Expected: the job keeps running and reports. Actual: the starter reads
> `[job:0:1] slow was halted: job:0:1 has made its call...`, `jobs()` forgets the job, and the
> real result is dropped. Opening on the job's first message instead runs the call twice.
> Cause: `_on(walk)` matches by line, and `job_done` is per tree. See
> experiments/TAU-f/REPORT.md in exp/TAU-f-coverage; tests are the xfails above.

### Observation 2: stepping a job cut off by a restart makes its call again

`test_a_resumed_job_that_is_stepped_runs_its_call_again_and_then_reports` pins it. Resume matches
the docs (`test_a_resumed_job_comes_back_at_rest_and_unfinished_and_jobs_shows_it`: cursor open,
not busy, `jobs` says `at rest, unfinished`, nothing reported to the starter). But a step on that
cursor re-runs the call from the start: a tool with an effect makes it twice. Not a bug against D36
as written; worth one line in the docs, or a refusal to step. A resumed bot (a script with a hook)
comes back alive, `waiting for messages (listen)`, and answers a message (`test_a_resumed_bot_...`).

Issue draft (docs, low priority):

> **Say what stepping a resumed job does**
> D36: "a job cut off by a restart comes back at rest and unfinished". Stepping it runs its call
> again. Document it (at-least-once), or mark the job over on resume and tell its starter.

### Not found

Churn (200 rounds, tool and script jobs, four modes): tasks, threads (the default executor's idle
workers are not a leak; the bound is baseline + 3) and descriptors do not grow; each round writes one
`job` and one `job_done`. Labels are not reused after a job closes. A hook that raises every time
neither ends the bot nor leaks. Cancel stops a running hook's loop. A cancel racing a finish
reports at most once.

## Flake rate

20 runs of `test_jobs*.py`, `test_code_hooks_cache.py`, `test_code_mode.py`, `test_agents.py`
(452 passed, 8 xfailed in each run; 120 of the 460 cases are new), random seed and random order
(pytest-randomly), `-n 2`, on a machine carrying other pytest runs: 20 of 20 identical, 0 flakes.
Seeds: 773062388 1055584348 817580720 220320994 145893412 1044957604 111548454 82319408 958117738
426991281 425369388 751882568 426527234 826245933 355061565 700981945
154319656 616181543 785160074 396385063.

While writing, two of my own tests flaked and were fixed before those runs: waiting for a script's
thread with `Harness.until` (passes of the loop, no clock) now uses a clock wait (`soon`), and a
thread-count check was wrong (code mode runs scripts on the loop's default executor, whose idle
workers stay). One `settle` timeout (30 s) on the eager churn variant, seen once while three test
runs shared the CPU, did not recur in 20 runs.

Harness note: a scenario that fails with a `Harness` not closed leaves a worker thread, and the loop
cleanup then waits on it up to the 240 s scenario bound; always `await h.close()` in a finally when
probing.

## Reproducing

```
uv venv .venv-f && uv pip install maturin pytest pytest-timeout pytest-xdist pytest-cov pytest-randomly ...
CARGO_BUILD_JOBS=2 maturin develop --release --locked
COVERAGE_CORE=sysmon pytest -n 2 --cov=tau tests/behavior/test_jobs.py tests/behavior/test_jobs_edges.py \
    tests/behavior/test_jobs_stress.py tests/behavior/test_code_mode.py tests/behavior/test_code_hooks_cache.py
pytest -p randomly --randomly-seed=<n> -n 2 tests/behavior/test_jobs_stress.py
```
