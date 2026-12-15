# D39: A cursor's reference, and a config that is unset

**Status:** accepted 2026-12-14, built for 0.19.0: the reference and the configuration branch
(section 1), an unset `Config` and a new session's unset root (section 2), which config a sample
uses, `/model`'s steps and `/cursor_model` (section 3), and the definitions of section 4, a hook's
state among them (D37 §1 and §2 say how). Section 5's hook points were not built as written: the
lifecycle hooks of the D32 §4 amendment were built in their place, and section 5 says what of it
stands. Replaces D36 §2 and §3's rule of 2026-12-10 (a job found on its cursor's walk), the
`code_hooks` lookup of D37 §1, and the in-memory tool list of `Agents` (D24 §8).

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

A fourth kept it nowhere: before this, `Agents` held an agent's offered tools in memory by
cursor id, so an agent cut off by a restart was offered every tool (section 4 puts them in the
tree).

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
- A reference walk is read differently from the walk of `at` (the line a model reads): it is
  never sent to a model.
- **A reference walk in two parts** (John, 2026-12-11). The nodes **above** the unset `Config` nearest the reference are ordinary line nodes:
  events. The nodes **below** it are the cursor's values. That lower part is the cursor's
  **configuration branch**: its hooks, its tools, its settings and whether its script reads are
  read from it and from nothing else, and core's config merge already starts again at every
  unset node. The session's root is an unset `Config` too, but it starts no configuration branch:
  it is told apart by having no parent (node 0, or a detached root). So a reference on a plain
  line node (no unset `Config` below the root on its walk) has no values, and neither has one in
  a session written before the root was unset, whose lines hold no unset `Config` at all.
  `Jobs` finds a cursor's `job` node, an event, anywhere on the reference walk, by the label the
  cursor carries. Nothing appends an unset `Config` in the middle of a configuration branch,
  since that would cut off what is above it (section 3: `/cursor_model none`).

  A job whose script installs a hook, as built:

  ```
  0 Config(unset)  root                          (no parent: starts no configuration branch)
  └ 1 Config{model:X}
    └ 2 System
      └ 3 User "watch the build"
        ├ 4 Assistant: code(..., background)
        │ └ 5 Results … └ 6 Assistant …        ← the caller's line
        └ 7 job job:0:1                          ← an event; records the state its script starts from
          ├ 8 Config(unset)                      ← the job's configuration branch starts here
          │ └ 10 job_called                      ← a mark of one event, not a value
          │   └ 11 code_reads true
          │     └ 12 code_hooks […]              ← the job cursor's reference
          └ 9 User "run code in the background for cursor 0"
            └ …                                  ← the job's line: its cursor's `at` goes on here
  ```

  The job cursor's reference walk is 0, 1, 2, 3, 7, 8, 10, 11, 12: nodes 0 to 7 are events, and
  10 to 12 are its configuration branch. (The node numbers show the order things are written; a
  real session interleaves others.)
- It composes by appending. An extension that wants to add to a cursor's configuration branch
  appends a node under the cursor's reference and points the reference at the new node. For a
  cursor with no configuration branch (no reference, or a reference on a plain line), it first
  appends an unset `Config` (section 2) at the cursor's **place of creation**, so the branch
  names no config of its own and the tree shows where it began. The place of creation is where
  its creator stood: the cursor of the client, tool or agent that opened it (its first move);
  where there is no such cursor, it is the root of the line the cursor is on. A value is never
  hung under a line node, where it would be read as an event. Later nodes are read first, as a
  later `Config` is. What a cursor was, and when it changed, stays in the tree.
- **Settings are values, and a value is written once under a node** (John, 2026-12-11). A message is an event: two with the same text are two
  nodes, and their times matter. A `Config` node, an unset one, and a `Custom` node that an
  extension says is a value (an agent's tools, a script's hooks, a hook's state) are values:
  writing one under a node that already has an equal child writes nothing and gives that child.
  Equal means the same kind and the same settings, however their text is ordered. A node that
  belongs to one event (a `job` node, the `job_called` mark that a job made its call) is not a
  value. `job_called` nevertheless lives in the job's configuration branch, appended, because that
  is the only part of the reference walk that is the job's own; no reader of values reads it.
- **Cursors that are the same agent may share a reference walk**, and one that changes branches
  it, as context does: the change is written under the shared node and only that cursor's
  reference moves. Two cursors that make the same changes in the same order find each node
  already there and advance along it; the same changes in another order are other nodes. An
  extension that wants one configuration for the whole session hangs it under an unset `Config`
  under the root, not at the place of creation (the root itself starts no branch).
- `open(at)` gives the new cursor no reference: it copies no one's. `reopen` carries the closed cursor's reference, as it carries its labels. Forking to a
  new session copies a walk and no reference.
- Who may set it: a hook, for its own cursor; an extension, through its tree handle; a client.

### 2. A config may be unset

A `Config` node may hold no config. It is **unset**. It is a `Config` node, not a `Custom` one
(core reads no `Custom` node) and not a new kind of node, so the search for the nearest `Config`
is unchanged: it finds a node, and that node may say "none".

- On a reference walk, an unset (other than the root) starts the configuration branch: it names
  no config, whatever is above it, so a configuration branch can hang anywhere in the tree.
- On the walk of `at`, an unset means: nothing is configured from here down. A sample there needs a
  `Config` below it, or a cursor whose reference walk has one.
- **A new session's root is an unset `Config`.** The config the session starts with, if there is
  one, is a `Config` node under it, then the `System` node. So τ starts with no default model: a
  sample fails saying none is configured, that `/model` sets one, and that `--model NAME` or the
  `default_model` setting starts with one (`tau -p` has no `/model`). "Every root is a `Config`"
  (Q5) still holds.
- A client shows an unset node as "unset", not as an empty config.

### 3. Which config a sample uses

John, 2026-12-11. Core's rule does not change: a
sample uses the nearest `Config` on the walk of `at`, and fails, naming the node, if that is
unset. The settings in force at a node are its walk's `Config` nodes merged from the root down,
a node holding only what it sets, and starting again at an unset one (the fold an extension's
options and the model are read with). A cursor's own settings are put on its line before it
samples:

1. The cursor's settings are the `Config` nodes of its configuration branch, merged by that same
   fold. With none (no branch, or nothing set in it) it samples as it does today and nothing is
   written.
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
- **A `Config` is written canonically** by `/model`, `/cursor_model`, this step and each writer
  listed under the next point (a copy keeps its original's text): keys sorted at every level,
  compact separators, so equal settings are equal text. Equality is read from the parsed values:
  key order and whitespace never matter, and an older node written with other separators is
  equal to the same settings.
- **No point of the tree gets two equal `Config` children.** A cursor that generates again from
  one node, or two cursors with one override, share the node; their replies are siblings under
  it. The rule holds wherever a `Config` is written (2026-12-12), not only
  for `/model`, `/cursor_model` and this step:
  - The handle: `Cursor.set_model` and `Cursor.set_options` follow `/model`'s rule (below), and
    `/model` is `set_model`. Each returns the node the cursor is on, which is the node it was on
    when nothing is written. `/config` follows the same rule for the extension it names.
  - `router`: a route is `set_model` and its `route` mark; putting back the model, or clearing it
    where the line had none, follows the same rule. Two routes to one model from one node share
    the `Config`, each with its own `route` mark under it. A route is still live exactly while
    the `Config` its mark hangs under decides the model, since the mark is read on the walk it is
    on.
  - `Agents` writes an agent's model `Config` under the end of the prefix as a value, so agents
    on one model start side by side under one `Config`; compaction's summarizer
    stands on an equal `Config` child of the node it is opened at, so a retried `/compact` at
    one node leaves one.
  - A line rewrite (compaction, prune, `/clear`) copies the nodes it keeps onto a new line beside
    the old, except the settings the new line starts with: for its leading run of `Config` nodes,
    one node at a time down the chain, an equal `Config` child of the node above is the new
    line's node as it stands. It gains no copy mark and keeps the provenance it has. So `/model
    X` right after the system prompt, then `/compact`, hangs the new line under that `Config`,
    beside the old line. Everything after the leading run is copied as before.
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
  one, and otherwise writes one (John, 2026-12-11). `Cursor.set_model` is that rule, and
  `set_options` the same for an extension's options.
- **`/cursor_model X`** writes nothing when the cursor's merged settings already say model X;
  otherwise it appends, as a value node, a `Config` setting only the model under the cursor's
  reference and moves the reference to it: this cursor alone, wherever it goes.
- **`/cursor_model none`** clears the cursor's own model, and only that (2026-12-11; it replaces the wording under which it appended an unset `Config`, which dropped
  every other setting and, with the configuration branch, the cursor's hooks and tools): it
  appends, as a value node, the canonical `{"model":null}` under the cursor's reference and moves
  the reference to it. **A `Config` whose `model` is `null` clears the model** from that node
  down, until a later node names one; the options are as they were. This is a rule of the one
  fold every reader of settings uses (and of each reader of the model alone: `/fork`'s, and
  `router`'s, which reads which `Config` decides the model).
  So the cursor follows its line's model again and keeps every other setting, hook and tool; a
  line its model was already placed on keeps that model, as any line keeps its `Config`. It writes
  nothing for a cursor whose settings name no model, so repeating it writes nothing; `/cursor_model
  X` afterwards works as before. On the walk of `at` such a node means no model from there down: a
  sample below it fails naming it (`no model is configured: the Config at node N clears the
  model`). The command's `model` is a `Model | None`, and `none` is the command line's word for
  `None` where a parameter is nullable and `none` is not a text it takes as itself
  (`tau.commandline.value`): a model named `none` is therefore not one `/cursor_model` can be
  typed, and a bare `/cursor_model` removes the override too.

- **An override records what it replaced** (John, 2026-12-12). An
  extension that overrides a setting writes it at the level where that setting is decided (the
  line, or the cursor's configuration branch when its settings name it), and records what it
  replaced in a node of its own written beside it. Undoing reads that node, walking for its own
  nodes on the line and on the reference walk; it never guesses the earlier setting from who wrote
  the `Config` nodes. The first user is `router`: on a cursor with its own model, a route is the
  model appended under the reference (as `/cursor_model` does) with a `route` node recording the
  cursor's model before; on a cursor that follows its line, both go on the line as before. `once`
  puts back what the newest `route` node records, at its level, only while the `Config` written with
  it still decides the model there. A `route` node on a configuration branch is a mark of one
  event, as `job_called` is (section 1). So a route that is not undone on a cursor with its own
  model follows that cursor wherever it is moved; on a line-following cursor it belongs to the line.
  Routes written before this record nothing, and nothing is put back for them.

### 4. Definitions: jobs, bots, agents

- **The label is the job.** `job:P:N` is unique in core and is how the caller, `jobs()` and
  `cancel` find it. Other cursors, on the job's line or anywhere, are not the job.
- **The `job` node records the job**, and the job's cursor refers to a branch under it. It is an
  event on the job's reference walk, above its configuration branch. `Jobs` reads the program from
  the reference walk of the cursor that carries the label. Where that cursor stands
  means nothing to `Jobs`: a watcher that is moved goes on working.
- **A job's line stays configured.** `Jobs` puts no unset node on it, so the user's cursor there
  is answered by the session's model. That follows from where the `job` node hangs (D36 §3,
  2026-12-11): under the parent of the reply that made the call, beside it, so the
  job's line is the conversation up to the prompting message, and the model and options in force
  there are the job's, by the ordinary walk, whether or not the session started with a model. The
  job's configuration branch starts at its unset `Config`, hung under the `job` node, off the
  line.
- **A script's hooks are on the reference walk**: the `code_hooks` node is appended under the
  cursor's reference. A cursor on a bot's line no longer runs the bot's hook, and a bot that is
  moved keeps it.
- **A script's variables stay on the line** (D35 §4, unchanged), and a hook does not use
  them. Stage one carried only the source of the hook's `def` and ran it where the function was
  not found; a moved hook that used anything else from its script failed, and one that found
  another function of its name ran that. Since 2026-12-11, John concurring:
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
- **An agent's tools** are a node on its reference walk, read at each sample: an `agent` node
  (`{"tools": [...]}`), written as a value under an unset `Config` under the calling batch's node
  (the agent's place of creation), which the agent cursor's reference names. So an agent a
  restart cut off, stepped again, is still offered only its tools; another cursor on the agent's
  line is not an agent; and an agent that is moved is still one.
- An extension reads the reference walk at each step, as it reads the walk today. Nothing is
  registered in memory, so nothing is restored after a restart.

### 5. Hook points

**Superseded by the lifecycle hooks** (the 2026-12-13 amendment to D32 §4, accepted 2026-12-14,
built for 0.19.0), which describe what was built. This section proposed (2026-12-11) hook points
for a script, for a cursor and for the session; none was built under its name here. What stands:

- **For a cursor**, outside any step: `on_open` (a cursor was opened, a reopen too), `on_reopen`
  (after `on_open`, once the closed cursor's labels and reference are on the new one), `on_close`
  and `on_abort`. They are extension methods, not hook points: core makes no job of them, they
  run one at a time on a task of the driver's, between steps, and never hold up the call that
  caused them. Proposed here and not built: `post_move` (a cursor moved by a client or another
  extension), and `pre_close` (before the close, the hook still able to write under the cursor):
  `on_close` runs after the cursor is closed.
- **For the session**: `session_new` (once every `start` has returned, for a new session and a
  loaded one alike), `session_reload` (after a reload that succeeded) and `session_close` (at
  shutdown, before the `stop`s). `start` is not told how the session came up, and an exit that
  was not clean is not told apart from a clean one. Every `start` still returns before any
  cursor steps, so an extension can read each cursor's reference walk and set up its state first.
- **For a script** (`pre_input`, `pre_tool`, `post_step` beside `pre_sample`, their lists on the
  reference walk): not built. They stay open in D37's "Not decided".

### 6. Sessions written before this

Their root is a `Config` with a value and their cursors have no reference, which is what a new
session's cursors have too. Nothing is migrated. (John, 2026-12-11: the reference is nullable,
and none is the default everywhere, not a special case for old sessions.)

### 7. The wire: `PROTOCOL` 4

What this changes on the wire is protocol 4, 0.19's (D32 named 4 as the next change; D21 §8: the
schema differs from 0.18.0's): `Config.data` may be null, an unset config, and every new session's
root is one; `CursorView` gains `reference` (`null`: none); and `set_reference(cursor, node)` sets
or clears it. A client generated from protocol 3's schema is regenerated: a 3 client is refused at
`hello`, as D21 says. `PROTOCOL`'s docstring gains: "4 is 0.19's (D39): `Config.data` may be null
(an unset config), and every new session's root is such an unset `Config`; `CursorView` carries
the cursor's `reference`, and `set_reference` sets or clears it."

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
   because its first value nodes hang under the `System` node, below the root's config.
2. Unset, the root, and which config a sample uses; `/cursor_model`. A configuration branch
   starts with an unset `Config`. Then a hook's state (section 4), which needs that.
3. The hook points. Built in another shape: the lifecycle hooks (section 5).

Each stopped for review. Stages one and two, and the lifecycle hooks, were accepted together on
2026-12-14 and ship in 0.19.0.

## Not decided

- Whether `Jobs` refuses a second cursor whose reference walk holds a job's `job` node, or leaves
  it to the label.
- What a cursor with no configuration branch whose reference is a line node gets when a value is
  first written: as built, a new branch at its place of creation (the reference walk's events are
  dropped); the other choice is an unset `Config` under the referenced node, which keeps them. A
  labelled cursor whose reference is the `job` node itself (D36 §3, "the label moved") keeps the
  job only while its place of creation is on the job's line.
- Whether a bare step on a batch that another cursor is still running runs it again (core's rule
  today, and how a job cut off by a restart is resumed). Moving and opening run nothing.
- A cursor moved while auto-step is on. Measured in stage one: a client's move asks no model,
  runs no tool, writes no node and turns auto-step off. Not yet checked: whether a move onto a
  `Results` node runs an empty step whose hooks fire.
- A value that cannot be saved (D35 §4) is missing from a hook's state after a restart, as it is
  from a script's. Whether installing a hook that uses one says so.
- A firing's reply and its new state are two saves, as a job's opening, label and reference are
  three. A crash between them leaves the state one firing behind.
