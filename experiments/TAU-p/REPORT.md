# TAU-p: a job is the cursor that carries its label (D36)

Branch `exp/TAU-p-job-label`, from `exp/TAU-o-fork-job` (0270bfdd). Everything here is
**proposed, pending John**: the D36 text says so, and nothing is merged.

## The rule

A job is the cursor carrying its label (`job:P:N`). The `job` node records what it runs and why
the line exists. Other cursors on that line are ordinary cursors.

TAU-o made the label necessary but kept the walk as a test: a cursor on a job's line without the
label was a "copy" and was halted. A cursor can be moved onto any node, so that refused the
user's own cursor when it was moved onto a job's line. Here the walk is only where `Jobs` reads
the job's record.

## What changed

`python/tau/_jobs.py`
- `_job(labels, walk)` replaces `_on` and `_is`: `None` unless the cursor carries a `job:` label
  and a `job` node on its walk records that label.
- `pre_sample` and `post_step` return at once for any other cursor: no halt, no `job_done`, no
  report.
- `jobs()` and `cancel()` select by label (`_recorded` finds the `job` node in the tree when the
  cursor is not on its line). A job's cursor moved off its line is listed as
  `moved off its line, unfinished` and can be cancelled.

`python/tau/_parents.py`
- `reply_to` asked "is there a `job` node on the walk". It now asks whether the cursor carries
  the label that node records. Before, what an ordinary cursor on a job's line started could be
  labelled for the wrong parent (for an agent's cursor there: the agent's parent).
- `nodes_of(tree, kind)`: the ids of one kind of `Custom` node, from the index TAU-l added.

`python/tau/_driver.py` (a separate bug, found by case 3; its own commit)
- A tool that closes a cursor at rest (`cancel` on a waiting bot or a job cut off by a restart)
  failed the driver with `CursorClosed` on a loop that starts tasks eagerly, as Textual's does.
  The pump read a cursor that an effect it had just started had closed. It is on TAU-o and on
  `code-mode` too. One line; `test_cancelling_a_bot_at_rest_closes_its_cursor`.

## The consistency cases

Tests are in `tests/behavior/test_jobs_identity.py` unless another file is named.

| # | Case | Result | Test |
|---|---|---|---|
| 1 | The user's cursor moved onto a running job's line, then a message | A model answers; the job runs on and reports once | `test_the_users_cursor_on_a_running_jobs_line_is_answered_by_the_model` |
| 2 | The same after `job_done` | A model answers; nothing more is written | `test_a_cursor_on_a_finished_jobs_line_is_answered_by_the_model` |
| 3 | The labelled cursor moved off its line | `Jobs` runs nothing: a model answers, no `job_done`, no report | `test_a_jobs_cursor_moved_off_its_line_runs_nothing_and_is_still_listed_and_cancelled` |
| 4 | A fork of a running job before its result | No second call from `Jobs`, no `job_done` from the fork, the result delivered, `jobs()` lists the job | `test_jobs_stress.py`: `test_a_fork_made_before_a_jobs_call_does_not_run_the_call_again`, `test_a_fork_at_the_first_message_never_makes_the_call_again`, `test_a_message_to_a_fork_leaves_the_job_running_and_its_result_delivered`, `test_jobs_lists_only_the_labelled_cursor_and_cancel_ends_that_one` |
| 5 | An unlabelled cursor on the job's unanswered batch | See below | `test_a_bare_step_on_an_unanswered_batch_runs_it_again_on_any_cursor`, `test_a_bare_step_on_a_jobs_unanswered_batch_runs_the_call_but_ends_nothing` |
| 6 | `set_label` moves `job:P:N` to another cursor on the line | That cursor is the job: second run of the call, one `job_done`, one report. The old cursor finishes its call, reports nothing, stays open | `test_the_cursor_the_label_is_moved_to_is_the_job_and_the_old_one_no_longer_is` |
| 7 | Restart mid-job | Label and node joined again, `jobs()` shows it unfinished, nothing restarts it | `test_jobs_stress.py`: `test_a_resumed_job_comes_back_at_rest_and_unfinished_and_jobs_shows_it`, `test_a_resumed_bot_keeps_its_hook_and_answers_a_message` (unchanged, passing) |
| 8 | A fork of a D37 bot's cursor | See below | `test_a_cursor_on_a_bots_line_runs_the_lines_hook_though_it_is_not_the_bot`, `test_a_bot_moved_off_its_line_leaves_its_hook_behind` |
| 9 | `jobs()` and `cancel()` by label alone | Yes | case 3's test, and `test_jobs_lists_only_the_labelled_cursor_and_cancel_ends_that_one` |
| 10 | Agents | See below | none changed |

### Case 5: what core does

Core, with no `Jobs` loaded: a cursor opened on a batch that another cursor is still running has
`next: RunTools`. Opening it runs nothing. A **bare step** runs the batch's calls again, onto a
branch of its own. A **message** is answered by the model instead, and the request's walk then
holds a call with no result.

So on a job's line, a bare step by an unlabelled cursor runs the job's tool a second time. `Jobs`
takes no part: `pre_sample` is not reached for a step that runs tools. TAU-o's halt did not cover
this either. It is core's rule for every batch, and changing it (refuse to open on a running
batch, or answer the calls as interrupted) is a core decision, not made here.

### Case 8: script hooks follow the line

`hooks_on(tree, node)` reads the hooks from `code_hooks` nodes on the walk. So:

- a cursor without the label on a bot's line has its message answered by the bot's hook. The
  hook's `send()` fails there ("this cursor has no parent"), and the model is asked next;
- the bot's cursor moved off its line has no hook, and a model answers it.

That is the walk deciding what a cursor is, one layer below jobs. John's statement of the model
("moving a cursor doesn't change its hooks") holds for extension hooks and does not hold for
script hooks today. Both behaviours are pinned as tests and named in D36 as not decided. Options:

- **A. Hooks belong to the line (today).** A script's variables already follow the line (D35 §4),
  and a hook is a name in them. Say so in D37.
- **B. Hooks belong to the cursor.** The `code_hooks` node also records the cursor that installed
  them (ids are saved by core), and `hooks_on` applies them only to that cursor. A fork then gets
  the variables and not the hooks. `reopen` makes a new cursor id, so it needs an answer.
- **C. Hooks belong to the label**, as jobs do. A model's own cursor has no label, so its
  `pre_sample(f)` would need one.

### Case 10: Agents

`Agents` has no walk test of its own. It knows an agent by cursor id while the `agent` call runs
(`_offered`, in memory) and by label for `to=`. Its one walk dependence was the shared `reply_to`,
fixed above. Not changed: an agent's offered tools are held in memory, so an agent cut off by a
restart is offered every tool until it is resumed with `to=`.

## Tests changed

- `test_a_copy_of_a_finished_job_is_told_it_is_over` removed: case 2 replaces it.
- `test_halting_a_fork_...` renamed `test_a_message_to_a_fork_...`; the fork's message is now
  answered by the model, and the assertions on the job are unchanged.
- `test_jobs_lists_only_the_labelled_cursor_...`: one more scripted reply, for the fork.
- `test_a_malformed_node_...`: the planted `job` node's cursor is given a `job:` label. A
  malformed `job` node on an ordinary cursor's walk is no longer read at all.

## Verified

- `tests/behavior` + `tests/core`, all four client modes: 5590 passed, 19 skipped.
- ruff and pyright clean on the changed files; `scripts/api_docs.py` rerun.
- Not run: the whole `scripts/check.sh`. It fails on this base for reasons that are TAU-l's:
  `python/tau/_parents.py:67` uses a banned word, and two TAU-f/TAU-l tests import a private name.
