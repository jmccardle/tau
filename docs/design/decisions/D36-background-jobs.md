# D36: Background jobs (`tool_arguments`, programmed cursors, and the `jobs` built-in)

**Status:** proposed 2026-12-08; built on branch `code-mode` as a proof of concept, awaiting
review. Builds on D35 (`ToolCaller`, `code`). Replaces the plan.md "Later" line for background
tools (0.15's `background.py`).
Companion: the guide, `docs/guide/built-ins.md` ("Run a tool in the background").

## Context

A model that starts a long build waits for it, and can do nothing else in that reply. 0.15
answered with a wrapper extension that owned a task, a handle namespace, a delivery route and a
cancellation story of its own. In 0.18 a cursor already is all four: it runs calls, it has a
label, another cursor can be sent a message, and it can be aborted.

John's proposal, 2026-12-08: "background tools as a subagent. Make another cursor, give it a
synthetic message to run the tool in its foreground, give it a post_result hook action to put the
tool result in the caller's inbox. What it requires is a cursor that has a state machine or code
definition rather than an LLM call." And: "consider `background` as a harness-injected boolean arg
on all tools, including in code mode."

## Decision

### 1. `tool_arguments`: an extension adds an argument to every tool

An extension may have `tool_arguments`, a mapping from an argument's name to its JSON Schema. Each
is shown to the model as one more optional property of every tool but the extension's own, when
the tools are assembled. Nothing else changes: a call that names the argument reaches the
extension's `pre_tool` hook with it in `args_raw`, and that hook takes it out before the tool
checks its arguments (a hook may rewrite `args_raw`, as before).

- A tool that already has an argument of that name, and two extensions adding one name, are a
  `DefinitionError` when the driver is built.
- A function tool is shown with it in its own schema; any other `Tool` (a base tool, an MCP
  server's) is wrapped in one that differs only in `parameters`.
- In a script (D35) the argument is a keyword of the tool's function, because a script's call
  runs the same `pre_tool` hooks: `bash("make", background=True)`.

This is in the tool assembly (`tau._tools`), not in core and not on the wire.

### 2. A programmed cursor

`pre_sample` could already answer a sample with a reply, a tool batch included, with no model
call (model.md §7). A **programmed cursor** is a cursor for which an extension always does. It
is not a new kind of cursor: every hook, guard, client view and command treats it as any other.
The extension recognises its own by a node on the walk plus the label the cursor carries
(`job:P:N`), so the program is in the tree, the label is saved as a `Record::Label`, and a reload
changes nothing (I7). A copy of the line (a fork, `open(at)`) has the node but not the label: it is
not the job.

### 3. A job

`Jobs.pre_tool` (order 100, after the guards) reads `background`. For `true`:

1. it appends a **`job`** node (`Custom`) under the session's prefix, holding the tool, the
   arguments, the cursor that asked, and a label; `derived_from` is the batch's node;
2. it opens a cursor on that node, labels it `job:P:N` (as an agent is `agent:P:N`), and sends
   it one message;
3. it answers the call at once: `job:0:1 started. ...`.

The job's cursor steps. `pre_sample` finds the `job` node on its walk and answers with a batch
of that one call, authored by the extension. The call runs as a model's does: `pre_tool` (the
guards judge it again, and ask on the job's cursor), the tool, `pre_result`, progress, a
`Results` node on the job's walk. In `post_step`, the extension:

- hangs a **`job_done`** node beside the `job` node, with the message;
- sends the message (`[job:0:1] bash finished:` and the text, or `failed:` and the error) to the
  cursor that asked, which reads it at its next step, or wakes and answers if it is at rest. If
  that cursor is closed, every client is told instead;
- turns the job's auto-step off and has the cursor closed once it rests.

A job's cursor never reaches a model: any sample of a walk that holds a `job` node is answered or
halted by the hook. **Proposed, 2026-12-09, pending John** (a fork of a job's line must not end the job or re-issue its call): the job is the cursor that carries its label. A fork, or `open(at)`, on a
node of its line walks the `job` node too but is a copy, and is halted ("takes no message")
without writing `job_done`, reporting, or re-making the call. Only the labelled cursor ends the
job. A copy of a finished job is told it is over. This includes a fork of a D37 bot's cursor: it is
halted, where it used to fail in `send()`. A user who moves the label with `set_label` onto another
cursor makes that cursor the job: the call can then run twice, and the old cursor is left open.

- **What a job starts reports past it.** A job's label is `job:P:N` for the cursor `P` it
  reports to, which is `reply_to` of the call that started it (`tau._parents`): the calling
  cursor if it can read a message, else that cursor's own parent. A cursor with a model can
  read; a job cannot, unless its script says so (D37). So in `agent(1) -> job(2) -> job(3) ->
  agent(4)` cursors 2, 3 and 4 all have parent 1: results and `send` go to the cursor that can
  act on them, with no forwarding. `Agents` labels with the same rule.
- **What a job was sent and never read** (D37's `receive`) is sent on to its parent when it
  ends, before its result.
- **A guard that refuses on the calling cursor** stops the hooks there, so no job starts.
- **Esc on the cursor that asked does not end its jobs.** `cancel(job)` does (it marks the job
  over first, so nothing is sent), and so does aborting the job's own cursor from a client.
- **A restart** cuts a running call off; the job's cursor comes back at rest with its batch
  unanswered and no `job_done`. `jobs()` shows it as unfinished. Nothing restarts it.

### 4. A job that is a script

`code(source, background=true)` needs nothing more: the job's one call is `code`, and the script
runs on the job's cursor for as long as it likes, calling tools through their hooks, with no
model call. Two tools make it a monitor:

- `sleep(seconds)` waits;
- `send(text)` sends the job's parent (section 5) a message now, and the script goes on.

Because the `job` node is `derived_from` the batch that asked, the script's history (D35 §4)
reaches the asking branch: it starts with that branch's variables and definitions, and its
`recall` finds that branch's nodes. What it leaves is saved on its own line, which the asking
branch's history never reaches: a job hands back text, not variables.

### 5. The tools

`jobs()` lists each job not over: label, running or at rest, who started it, and what it runs (a
script's source, cut to one line). `cancel(job)`. `sleep(seconds)`.

`send(text, to)` sends a message to another cursor: a `User` message authored by `jobs`, begun
with the sender's name (`[job:0:1]`, `[agent:0:1]`, or `[cursor 2]`), which wakes the receiver.
`to` is a cursor's number; left out, it is the sender's **parent**: the cursor that started it,
read from its label `kind:P:N` (`tau._parents`), which `Agents` and `Jobs` both set. So a job
and a sub-agent report the same way, and a script reads the same number as the variable
`parent` (`None` on a cursor nothing started). `send` fails, naming the open cursors, when the
cursor has no parent and names no `to`, and when the target is not open: the error is about the
target, not about who may call the tool.

## Consequences

- Off by default. On, every other tool's schema carries one boolean and its description, in
  every request.
- A call asked for with `ask` in permissions is asked about twice: on the calling cursor, then
  on the job's. "Always" the first time saves the second.
- A model can start a loop that never ends and costs no tokens. It could already do that in
  `bash`; a job is at least listed, shown to clients as a cursor, and cancellable. Nothing bounds
  how many run.
- A job's whole work is one tool call in one step, so `step_limit` does not bound it, and a
  restart loses it.
- `code`'s `seconds` (a script's own time, not its waits) still applies to a background script.
- Parallel calls in a script: `[bash(c, background=True) for c in commands]` starts them all;
  their results come as messages, not as values.

## Not decided

D37 builds on this: a job whose script installs a hook stays and receives (a **bot**), which is
how a job starts jobs and joins their results.


- Waiting for a job from a script (`wait(job)` returning its answer as a value), which is what a
  fan-out of sub-agents with a join needs.
- A program of more than one step: a cursor whose `pre_sample` runs a saved function over its
  walk, so each tick is a step, a restart resumes it, and `step_limit` bounds it. It needs a
  timer (an item added later), which core does not have and an extension can.
- Labels as addresses for `send` (it takes a cursor's number), and whether `send` belongs to
  `jobs` or to an extension of its own: a sub-agent has it only where `jobs` is on.
- Whether Esc on the asking cursor should end its jobs, as it ends its agents.
