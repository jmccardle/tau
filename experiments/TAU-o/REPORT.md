# TAU-o: a fork of a job's cursor no longer ends the job (D36)

Branch `exp/TAU-o-fork-job`, from `exp/TAU-f-coverage` (8839bec7). Classified as a bug fix, not a design gate.
The D36 sentence added with it is marked "Proposed, 2026-12-09, pending John": not yet decided.

## Root cause

A job's identity was its line of nodes: `_on(walk)` found the `job` node on any walk through it.
Cursor to job: `Jobs._started` appends the `job` node, opens a cursor on it and labels the cursor
`job:P:N`. `pre_sample` and `post_step` then treated every cursor whose walk held that node as the
job. A fork or `open(at)` on a node of the line (and a reopened copy) walks the same node, so:
a step on the fork was halted by `pre_sample` and `post_step` wrote the tree-wide `job_done` for
the shared `job` node (the real result was then dropped, `jobs` forgot it); a fork at the first
message, before the call, was answered with the call again. `jobs()`/`cancel` (`_open`) also listed
forks as jobs.

## Intended semantics (D36 section 3)

D36 says the job's cursor is labelled `job:P:N` and that only the job's own cursor runs the call
and reports; it says nothing of forks owning a copy. The fix makes the code match that, so no
semantics change. One sentence was added to D36 stating it.

## Fix (`python/tau/_jobs.py`)

`_is(cursor, job)`: the cursor carries the job's label (labels move with `reopen`, and survive a
restart). `pre_sample` halts any other cursor on the line ("runs on its own cursor: a copy of its
line takes no message"), never re-issuing the call; `post_step` ignores it (no `job_done`, no
report); `_open` lists only the labelled cursor. Halting a fork therefore detaches only the fork.

User-visible change: a fork of a job's line is halted at once instead of ending the job.

## Tests

- TAU-f's two strict xfails are now plain passes.
- New: `test_a_fork_at_the_first_message_never_makes_the_call_again` (three forks, tool invoked once).
- New: `test_halting_a_fork_leaves_the_job_running_and_its_result_delivered`.
- `tests/behavior` + `tests/core` at `-n 2`: 5554 passed, 19 skipped (after review follow-ups: P1, P3 and call-count tests added; `_over` checked before `_is`).
- `test_jobs_stress.py` + `test_jobs_edges.py`, 5 runs, random order: 128 passed each time.
