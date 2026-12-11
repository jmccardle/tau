# D39: A cursor's reference, and a config that is unset

**Status:** proposed 2026-12-11, pending John. Stage one (the reference; "Order of work") is built
on the experiment branch `exp/TAU-q-cursor-reference` and is not merged. Stage two's core part is
built there too, also proposed and pending John: section 2 (an unset `Config`, a new session's
root, τ starting with no model) and core's part of section 3 (a sample where the nearest `Config`
is unset fails, naming it). A cursor's own config (section 3's steps 1 to 4), `/cursor_model` and
`/model`'s steps are built there too, proposed. Also built there, proposed and pending John: the first definitions' unset `Config`
and definitions written as values (section 1), and a hook's state (section 4's script bullets;
D37 §1 and §2 say how). A job's unset `Config` hangs under its `job` node, not where its caller
stood (section 4, "A job's line stays configured"). The hook points are not built.
It would replace: D36 §2 and §3's proposed rule of 2026-12-10 (a job found on its cursor's walk),
the `code_hooks` lookup of D37 §1, and the in-memory tool list of `Agents` (D24 §8).

## Context

A cursor can be moved onto any node. Three things nevertheless decide what a cursor *is* by
reading where it *stands*:

- `Jobs` finds a job by a `job` node on the cursor's walk. The user's own cursor, moved onto a
  job's line, was refused as a "copy" (TAU-o), and under the rule that replaced it (TAU-p) a job's
  cursor moved off its line runs nothing.
- A script's hooks (D37) are `code_hooks` nodes read from the walk. A cursor on a bot's line runs
  the bot's hook; a bot moved to another line leaves its hook behind
  (`tests/behavior/test_jobs_identity.py` pins both).
- The model a cursor samples is the nearest `Config` on its walk, so two cursors on one line
  cannot use two models, and an agent on another model needs a `Config` node written into its
  line.

A fourth keeps it nowhere: `Agents` holds an agent's offered tools in memory by cursor id, so an
agent cut off by a restart is offered every tool.

John, 2026-12-10 and 2026-12-11, in short: hooks are a property of the cursor, and a bot that is
moved keeps them; moving a cursor is inert; the label is the job, because it is how the caller
finds it; a cursor may hold its own overrides, so a cheap summarizer or a planning cursor can
stand anywhere. Two behaviours he wants to work:

- A watcher: at rest, a message arrives, it is written where the watcher stands, the watcher
  acts and rests. Something moves it each hour or day. Where it stood becomes a folder of that
  period's messages, and a summarizer cursor can be pointed at any folder's last node.
- The user's cursor put on a job's branch, asking the assistant to interpret the tool's result.

## Decision

### 1. A cursor has a reference

A cursor holds **`at`**, the node where it stands, and may hold a **reference**, a second node id.
A cursor has none until it is given one, and a cursor with none behaves as every cursor does
today: its reference walk is empty, and nothing overrides its line. The walk of `at` is what a
model reads. The walk of the reference, the **reference walk**, is what the cursor is: an
extension reads it for the cursor's program, hooks, tools and config. Moving a cursor changes `at`
and never the reference.

- Core saves it as a record of its own (as a move and a label are saved) and replays it. A node
  is never removed, so a reference always names a node. Setting it to none is allowed.
- A reference walk is read differently from a context walk: it is never sent to a model. Its
  messages mean nothing; its `Custom` and `Config` nodes are the content.
- It composes by appending. An extension that wants to add to a cursor's definition appends a
  node under the cursor's reference and points the reference at the new node. For a cursor with
  none, it first appends an unset `Config` (section 2) at the cursor's place of creation, so the
  new definition names no config of its own and the tree shows where it began. That place is
  where its creator stood: the cursor of the client, tool or agent that opened it. Where there
  is no such cursor, it is the root. Later nodes are
  read first, as a later `Config` is. What a cursor was, and when it changed, stays in the tree.
- **Settings are values, and a value is written once under a node** (John, 2026-12-11; proposed,
  pending his review of this text). A message is an event: two with the same text are two
  nodes, and their times matter. A `Config` node, an unset one, and a definition node that an
  extension says is a value (an agent's tools, a script's hooks, a hook's state) are values:
  writing one under a node that already has an equal child writes nothing and gives that child.
  Equal means the same kind and the same settings, however their text is ordered. A node that
  belongs to one event (a `job` node, the mark that a job made its call) is not a value.
- **Cursors that are the same agent may share a reference walk**, and one that changes branches
  it, as context does: the change is written under the shared node and only that cursor's
  reference moves. Two cursors that make the same changes in the same order find each node
  already there and advance along it; the same changes in another order are other nodes. An
  extension that wants one definition for the whole session hangs it under the root, not at the
  place of creation.
- `open(at)` gives the new cursor no reference: it copies no one's. `reopen` carries the closed cursor's reference, as it carries its labels. Forking to a
  new session copies a walk and no reference.
- Who may set it: a hook, for its own cursor; an extension, through its tree handle; a client.

### 2. A config may be unset

A `Config` node may hold no config. It is **unset**. It is a `Config` node, not a `Custom` one
(core reads no `Custom` node) and not a new kind of node, so the search for the nearest `Config`
is unchanged: it finds a node, and that node may say "none".

- On a reference walk, an unset means: this definition names no config, whatever is above it.
  A definition can then hang anywhere in the tree.
- On a context walk, an unset means: nothing is configured from here down. A sample there needs a
  `Config` below it, or a cursor whose reference walk has one.
- **A new session's root is an unset `Config`.** The config the session starts with, if there is
  one, is a `Config` node under it, then the `System` node. So τ starts with no default model: a
  sample fails saying none is configured, that `/model` sets one, and that `--model NAME` or the
  `default_model` setting starts with one (`tau -p` has no `/model`). "Every root is a `Config`"
  (Q5) still holds.
- A client shows an unset node as "unset", not as an empty config.

### 3. Which config a sample uses

Proposed 2026-12-11 (John), pending his review of this text. Core's rule does not change: a
sample uses the nearest `Config` on the walk of `at`, and fails, naming the node, if that is
unset. The settings in force at a node are its walk's `Config` nodes merged from the root down,
a node holding only what it sets, and starting again at an unset one (the fold an extension's
options and the model are read with). A cursor's own settings are put on its line before it
samples:

1. The cursor's settings are the `Config` nodes of its reference walk, merged by that same fold
   from its nearest unset node down. With none (no reference, or nothing set below the unset
   node) it samples as it does today and nothing is written.
2. Compare the settings in force where the cursor stands with those that would be in force if a
   node holding the cursor's settings were added there. If they are the same, nothing is
   written.
3. Else, if the node where the cursor stands has a `Config` child equal to a node holding just
   the cursor's settings, the cursor moves to that child.
4. Else such a `Config` node is appended where the cursor stands.

The node holds just the cursor's settings, never the merged result of the line. So an override of
the model alone inherits every other option from the line the cursor stands on (a cheap
summarizer stands anywhere and keeps the line's options), and it is `/model` and `/config` asked
each time the cursor generates, no more. The reply is written under that node.

- **The tree says who wrote what, as it does today.** Usage, price, the context-window check and
  the model a client shows read the nearest `Config` on a reply's walk. A reply records nothing
  new.
- **A `Config` is written canonically** by `/model`, `/cursor_model` and this step: keys sorted at
  every level, compact separators, so equal settings are equal text. Equality is read from the
  parsed values: key order and whitespace never matter, and an older node written with other
  separators is equal to the same settings.
- **No point of the tree gets two equal `Config` children.** A cursor that generates again from
  one node, or two cursors with one override, share the node; their replies are siblings under
  it.
- The config stays on the line. A cursor without an override that goes on from there uses it,
  and the node shows which config was acting. Two cursors that act at once from one node make
  two children.
- A line below an unset node is configured from the first reply an overriding cursor writes
  there.
- Before a cursor's first sample at a place, a client shows the line's config, not the cursor's.
- **Known consequence:** the config is placed before any `pre_sample` hook that answers the
  sample runs, so a cursor with settings and a script hook (or a job) that answers with a draft
  gets a `Config` node although no model is asked.

- **`/model X` sets the line's model**, as it does today, for every cursor on that line: it
  writes nothing when the settings in force at the node already say model X (a later node that
  sets an unrelated option does not matter), moves to an equal `Config` child where there is
  one, and otherwise writes one (John, 2026-12-11). Today it writes a node each time.
- **`/cursor_model X`** writes nothing when the cursor's merged settings already say model X;
  otherwise it appends, as a value node, a `Config` setting only the model under the cursor's
  reference and moves the reference to it: this cursor alone, wherever it goes.
- **`/cursor_model none`** removes the cursor's own settings (John, 2026-12-11; proposed, pending
  his review of this text): it appends an unset `Config`, as a value node, under the cursor's
  reference and moves the reference to it, so the cursor follows its line again and nothing is
  placed before its samples. Config merging starts again at every unset node, so the rest of the
  reference walk is as it was. It writes nothing for a cursor with no reference or with no settings of
  its own. The command's `model` is a `Model | None`, and `none` is the command line's word for
  `None` where a parameter is nullable and `none` is not a text it takes as itself
  (`tau.commandline.value`): a model named `none` is therefore not one `/cursor_model` can be
  typed, and a bare `/cursor_model` removes the override too.

### 4. Definitions: jobs, bots, agents

- **The label is the job.** `job:P:N` is unique in core and is how the caller, `jobs()` and
  `cancel` find it. Other cursors, on the job's line or anywhere, are not the job.
- **The `job` node is the job's definition**, and the job's cursor refers to it. `Jobs` reads the
  program from the reference walk of the cursor that carries the label. Where that cursor stands
  means nothing to `Jobs`: a watcher that is moved goes on working.
- **A job's line stays configured.** `Jobs` puts no unset node on it, so the user's cursor there
  is answered by the session's model. Where no model is in force at the end of the prefix (the
  session started with none and `/model` wrote its `Config` after the `System` node, on the
  caller's line), `Jobs` first appends a `Config` naming the caller's model under the prefix's
  end, as `Agents` does, and hangs the `job` node under it. The job's own definition still starts
  at its unset `Config`, off the line. Where the caller has no model either, nothing is written:
  the job runs, and a sample there fails as unconfigured.
- **A script's hooks are on the reference walk**: the `code_hooks` node is appended under the
  cursor's reference. A cursor on a bot's line no longer runs the bot's hook, and a bot that is
  moved keeps it.
- **A script's variables stay on the context walk** (D35 §4, unchanged), and a hook does not use
  them. Stage one carried only the source of the hook's `def` and ran it where the function was
  not found; a moved hook that used anything else from its script failed, and one that found
  another function of its name ran that. Proposed 2026-12-11, John concurring, pending his
  review of this text:
  - **A hook runs from the state its script left.** Each `code` call already saves its whole
    state as one node (D35 §4), and no node is removed. The `code_hooks` node names that node
    for the hooks the call installed; nothing is copied. The record is written when the
    installing script ends, since the state exists only then: a script that fails before its end
    installs nothing.
  - **Hooks installed by one call are a group and share one state**, as they shared the script's
    names. Hooks installed by another call are another group. Installing a name again moves it
    to the new group; `unhook` removes it wherever it is.
  - **A firing** restores each group's state into a namespace of its own and runs the group's
    hooks there, whatever the line where the cursor stands defines. Then it saves that namespace
    as a script's is saved. If the saved state is the one it started from, nothing is written.
    If not, the new `code_state` node and a `code_hooks` node that names it are appended under
    the cursor's reference, and the reference moves there. So a hook that counts goes on
    counting, across a move and a restart.
  - **A hook's state is never written on the line.** A script on the line where a bot stands
    does not see the bot's variables, and the bot does not replace the line's.
  - **A hook and its script part at the install.** What later scripts do on the line where the
    hook was installed does not reach the hook, and what the hook does is not seen there.
    Calling `pre_sample(f)` again gives the hook the state of that call.
- **An agent's tools** are a node on its reference walk, read at each sample.
- An extension reads the reference walk at each step, as it reads the walk today. Nothing is
  registered in memory, so nothing is restored after a restart.

### 5. Hook points

**For a script** (D37 left these open): `pre_input`, `pre_tool`, `post_step`, beside
`pre_sample`. The list of each is on the reference walk.

**For a cursor**, outside any step, which is new for core:

| point | when | notes |
|---|---|---|
| `post_open` | a cursor was opened or reopened | |
| `post_move` | a cursor was moved by a client or another extension | a hook's own move of its cursor does not run it again |
| `pre_close` | a cursor is about to be closed | the hook can still write under it |

**For the session**: an extension's `start` is told how the session came up (new, resumed, or
resumed after an exit that was not clean), and `stop` is the clean exit. Every `start` returns
before any cursor steps (the driver already does this), so an extension can read each cursor's
reference walk, set up its own state, and write to the tree, the disk or the network first. A
crash runs no hook: the next `start` is how an extension learns of it.

### 6. Sessions written before this

Their root is a `Config` with a value and their cursors have no reference, which is what a new
session's cursors have too. Nothing is migrated. (John, 2026-12-11: the reference is nullable,
and none is the default everywhere, not a special case for old sessions.)

## What it costs

- "Every node has a config" becomes "a sample needs one". Each reader of the nearest config
  handles an unset one: sampling, the context-window check, the model a client shows.
- Every built-in that opens a cursor (compaction's summarizer, `Agents`, `Jobs`) is checked for a
  line below an unset node.
- The cursor view and the protocol gain the reference, and a call to set it.
- Cursor hooks outside a step are a new job for the driver to hand out.

## Order of work

1. The reference: the record, the handles, the wire. `Jobs`, script hooks and `Agents` read it.
   The TAU-p branch is reworked onto it. Built, and signed off by John 2026-12-11; it is not to be released without stage two,
   because its first definition nodes hang under the `System` node, below the root's config.
2. Unset, the root, and which config a sample uses; `/cursor_model`. First definitions start
   with an unset `Config`. Then a hook's state (section 4), which needs that.
3. The hook points.

Each stops for review.

## Not decided

- Whether `Jobs` refuses a second cursor whose reference is a job's definition, or leaves it to
  the label.
- Whether a bare step on a batch that another cursor is still running runs it again (core's rule
  today, and how a job cut off by a restart is resumed). Moving and opening run nothing.
- A cursor moved while auto-step is on. Measured in stage one: a client's move asks no model,
  runs no tool, writes no node and turns auto-step off. Not yet checked: whether a move onto a
  `Results` node runs an empty step whose hooks fire.
- A value that cannot be saved (D35 §4) is missing from a hook's state after a restart, as it is
  from a script's. Whether installing a hook that uses one says so.
- A firing's reply and its new state are two saves, as a job's opening, label and reference are
  three. A crash between them leaves the state one firing behind.
