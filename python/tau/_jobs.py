"""`Jobs`: the built-in extension that runs a tool call in the background (D36).

Every other tool gets one more argument, `background` (the extension's `tool_arguments`). A
call made with it true is not run in its batch: it answers at once with a **job**'s name, and
the call runs on a cursor of its own.

A job is a **programmed cursor**: a cursor whose samples this extension answers (`pre_sample`), so
no model is ever asked. Its program is one step long: make the call, and report. The cursor is
opened on a `job` node (a `Custom` node hung under the parent of the reply that made the call,
beside that reply, so its line carries the conversation that led to it; it holds the tool, its
arguments, the cursor that asked and the state its script starts from), labelled `job:P:N` as a
sub-agent is labelled `agent:P:N`, given as its **reference** (D39) an unset `Config`
hung under the `job` node, beside the job's line (so its configuration branch starts there and its
line stays configured), and sent one message. **The label is the job** (core saves it, so a reload
changes nothing): it is how the caller, `jobs` and `cancel` find it. The `job` node is an event on
the job's reference walk, above its configuration branch. What it runs is read from the `job` node
on its **reference walk**, never from where it stands: the job's cursor moved to another line goes
on working there, and any other cursor, on the job's line or anywhere, is an ordinary cursor this
extension leaves alone. A cursor that carries a job's label with no `job` node for it on its
reference walk is halted, saying so.

Its first sample is answered with a batch of that one call, and a `job_called` node is appended
under its reference (which moves to it): that is how a later sample knows the call was made,
wherever the cursor stands. It is a mark of one event, not a value (appended, never shared), and it
lives in the job's configuration branch because that is the only part of the reference walk that is
the job's own; no reader of values reads it. The call runs as a model's call does: through
`pre_tool` and `pre_result` (so permissions and the other guards judge it, and ask on the job's
cursor), with its progress shown and its `Results` node on the cursor's walk. When the step ends,
`post_step` sends what the call answered to the cursor that asked, as a message it reads at its
next step (a cursor at rest wakes and answers), hangs a `job_done` node beside the `job` node, and
the cursor is closed.

The call can be `code` (`CodeMode`): the job is then a script the model wrote, running with no
model call for as long as it likes, with `sleep` to wait and `send` to message its parent (the
cursor that started it, `tau._parents`) while it goes on. It starts with the variables the
model's scripts had when it took its turn to start (the `code` calls of a reply run in the order
it lists them: `CodeMode.pre_tool`), which its `job` node records, and leaves none behind.

Four tools: `jobs()` lists the jobs that have not finished, `cancel(job)` ends one, for use in a
job, `sleep(seconds)`; and `send(text, to)`, a message to another cursor, by default the parent
of the one that sends (so a sub-agent has it too).

What a job starts reports past it, to the cursor that can read (`tau._parents.reply_to`), and
what a job was sent and never read goes to its parent when it ends. Esc on the cursor that
started a job does not end it: `cancel` does, or aborting the job's own cursor, running or at
rest (`on_abort`, D32 section 4: a bot between firings ends with its timer). A job cut off by a
restart comes back at rest and unfinished; `jobs` shows it, and an abort of it ends it. Off
until turned on (`tau ext enable jobs`).
"""

import asyncio
import contextlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, cast

from tau._code_hooks import HOOK_CALL, extend, first_place, groups_on, hook_names
from tau._code_state import latest_node, started_from
from tau._core import (
    Author,
    Body,
    CursorClosed,
    Draft,
    Ending,
    ItemData,
    Node,
    NoSuchLabel,
    Outcome,
    Part,
    Stop,
    Tree,
)
from tau._handles import Cursor, NodeHandle, Subject, TreeHandle
from tau._parents import (
    JOB,
    configuration_branch,
    name,
    nodes_of,
    parent,
    reply_to,
    signed,
    values_of,
)
from tau._protocols import CallDraft
from tau._reach import reach_of, with_offered
from tau._tools import ToolError

ARGUMENT = "background"
"""The argument every other tool is given."""
JOB_DONE = "job_done"
"""The kind of the `Custom` node hung beside a `job` node once the job is over."""
JOB_CALLED = "job_called"
"""The kind of the `Custom` node on a job's reference walk that says it has made its call."""
PREFIX = "job:"
"""What every job's label starts with: `job:P:N`, for the cursor `P` that started it."""
MAX_SLEEP = 3600.0
HOOK_FAILED = "a hook failed; the bot is still running"
"""What a bot's starter is told, before the error, when one of its hooks' calls fails."""
_SHOWN = 200


@dataclass(frozen=True)
class Job:
    """What a `job` node holds: the `tool` to call with `args_raw`, the cursor `by` that asked
    for it, its `label`, `state`, the `code_state` node its line's scripts start from (`None`:
    they start empty), fixed when it took its turn to start (`tau._code_state`), and `reach`, the
    tools the code that started it could call (`None`: not known, every tool)."""

    tool: str
    args_raw: str
    by: int
    label: str
    state: int | None = None
    reach: tuple[str, ...] | None = None

    def body(self) -> Body:
        """The `Custom` node that holds it (no `reach` when it has none, as before it was kept)."""
        record: dict[str, object] = dict(self.__dict__)
        if self.reach is None:
            del record["reach"]
        else:
            record["reach"] = list(self.reach)
        return Body.Custom(JOB, json.dumps(record))

    def call(self, id: str) -> Body:
        """The reply that makes the job's call, `id`: recording its reach as the reply's offer
        (`tau._reach`), so the call and what it runs reach no more, after a restart too."""
        meta = None if self.reach is None else with_offered(None, self.reach)
        return Body.Assistant([Part.Call(id, self.tool, self.args_raw)], Stop.Tools, None, meta)

    @staticmethod
    def of(body: Body) -> "Job | None":
        """The job a node with this body holds; `None` for any other body. `ValueError` for a
        `job` node whose data is not one. A `job` node written before `state` was recorded
        reads as one that starts empty, and one written before `reach` was, as one that reaches
        every tool."""
        if not isinstance(body, Body.Custom) or body.kind != JOB:
            return None
        value: object = json.loads(body.data)
        if not isinstance(value, dict):
            raise ValueError("a job node's data is a JSON object")
        record = cast("dict[str, object]", value)
        tool, args_raw, by, label = (record.get(k) for k in ("tool", "args_raw", "by", "label"))
        if not (
            isinstance(tool, str)
            and isinstance(args_raw, str)
            and isinstance(by, int)
            and isinstance(label, str)
        ):
            raise ValueError("a job node holds tool, args_raw, by and label")
        reach = reach_of(record, "a job node's reach is a list of tool names")
        return Job(tool, args_raw, by, label, started_from(body)[1], reach)

    def source(self) -> str:
        """What it runs, on one line: a script's source for a `code` job, else the arguments."""
        text = self.args_raw
        with contextlib.suppress(ValueError):
            args: object = json.loads(self.args_raw)
            if isinstance(args, dict):
                script: object = cast("dict[str, object]", args).get("source")
                if self.tool == "code" and isinstance(script, str):
                    text = script
        line = " ".join(text.split())
        return line if len(line) <= _SHOWN else f"{line[:_SHOWN]}..."


def _own(node: NodeHandle) -> str:
    """The jobs and agents of `node`'s cursor (labelled `job:P:N` or `agent:P:N` for it, P its
    number) and their cursors, for the error of a `send` to itself: their number is not P."""
    mine = (f"job:{node.cursor_id}:", f"agent:{node.cursor_id}:")
    found = [
        f"{label} is cursor {c}"
        for c in node.cursors()
        for label in node.cursor(c).labels
        if label.startswith(mine)
    ]
    return f" ({', '.join(found)})" if found else ""


def _bot_of(node: TreeHandle, job: Job) -> str | None:
    """The label of the live bot whose timer `job` is (`tau._code_bot.timer_of`), or `None`."""
    from tau._code_bot import timer_of  # noqa: PLC0415 - tau._code_bot imports this module

    return timer_of(node, job.tool, job.args_raw, job.by)


def _timer(node: NodeHandle, job: Job) -> str:
    """What `jobs` says of a job that is a bot's timer, after its label; `""` for any other."""
    bot = _bot_of(node, job)
    return "" if bot is None else f" (timer of the bot {bot}: cancel the bot, not this)"


def _carried(labels: Sequence[str]) -> list[str]:
    """The labels among `labels` that are jobs' (`job:P:N`)."""
    return [label for label in labels if label.startswith(PREFIX)]


def _job(carried: Sequence[str], ref_walk: Sequence[Node]) -> tuple[Node, Job] | None:
    """The job that a cursor carrying the job labels `carried` is, with the `job` node that
    records it, read from the cursor's reference walk `ref_walk`, never from where it stands.
    `None` if no `job` node on it records one of those labels."""
    for node in ref_walk:
        job = Job.of(node.body)
        if job is not None and job.label in carried:
            return node, job
    return None


def _called(ref_walk: Sequence[Node], job: Node) -> bool:
    """Whether the job of the `job` node `job` has made its call: a `job_called` node follows it
    on the reference walk `ref_walk`."""
    after = ref_walk[[n.id for n in ref_walk].index(job.id) + 1 :]
    return any(isinstance(n.body, Body.Custom) and n.body.kind == JOB_CALLED for n in after)


def _recorded(tree: Tree, label: str) -> tuple[Node, Job] | None:
    """The job that the label `label` names, with its `job` node, read from the tree: the newest
    `job` node that records the label. `None` if the label is no job's."""
    if not label.startswith(PREFIX):
        return None
    for id in reversed(nodes_of(tree, JOB)):
        node = tree.node(id)
        job = Job.of(node.body)
        if job is not None and job.label == label:
            return node, job
    return None


def _over(tree: Tree, node: int) -> bool:
    """Whether the job of the `job` node `node` is over."""
    bodies = (tree.node(child).body for child in tree.children(node))
    return any(isinstance(b, Body.Custom) and b.kind == JOB_DONE for b in bodies)


def _flag(args_raw: str) -> tuple[bool, str] | None:
    """Whether a call's arguments ask for the background, and the arguments without the
    argument; `None` if they do not name it (or are not a JSON object: the tool's to refuse)."""
    try:
        value: object = json.loads(args_raw)
    except ValueError:
        return None
    if not isinstance(value, dict) or ARGUMENT not in value:
        return None
    args = cast("dict[str, object]", value)
    wanted = args.pop(ARGUMENT)
    if not isinstance(wanted, bool):
        raise ToolError(f"{ARGUMENT} is true or false, not {wanted!r}")
    return wanted, json.dumps(args)


def _said(body: Body.Results) -> str:
    """What a job's call answered, as the reply that ends its turn."""
    outcome = body.outcomes[0][1] if body.outcomes else None
    if isinstance(outcome, Outcome.Ok):
        return outcome.value
    return f"error: {outcome.error}" if isinstance(outcome, Outcome.Err) else "(interrupted)"


def _failed(body: Body) -> str | None:
    """The error of the call a `Results` node answers; `None` if it did not fail."""
    outcome = body.outcomes[0][1] if isinstance(body, Body.Results) and body.outcomes else None
    return outcome.error if isinstance(outcome, Outcome.Err) else None


def _answered(job: Job, body: Body) -> str:
    """What a job's call answered, as the message its starter reads."""
    outcome = body.outcomes[0][1] if isinstance(body, Body.Results) and body.outcomes else None
    if isinstance(outcome, Outcome.Ok):
        images = len(outcome.images)
        left_out = f"\n[{images} image(s) not shown: a job reports text]" if images else ""
        return f"[{job.label}] {job.tool} finished:\n{outcome.value}{left_out}"
    if isinstance(outcome, Outcome.Err):
        return f"[{job.label}] {job.tool} failed:\n{outcome.error}"
    return f"[{job.label}] {job.tool} was interrupted"


def _whose(walk: Sequence[Node], job: Node) -> str | None:
    """Whose call the `Results` node that `walk` ends in answers: `"job"` for the job's own call
    (`job<N>`, for the `job` node `job`), `"hook"` for a script hook's (`tau._code_hooks`), `None`
    for anything else. A step can end where a moved cursor was put, on another cursor's
    results: those are none of the job's."""
    last = walk[-1].body
    if not isinstance(last, Body.Results) or not last.outcomes:  # so not the root: walk[-2]
        return None
    called, by = last.outcomes[0][0], walk[-2].by
    if called == f"job{job.id}" and by == Author.Extension(Jobs.name):
        return "job"
    return "hook" if called.startswith(HOOK_CALL) and isinstance(by, Author.Extension) else None


def _ended(job: Job, ending: Ending | None, last: Body, whose: str | None) -> str | None:
    """The message a job's starter reads for a step that ended `ending` on a node with body
    `last`, which answers `whose` call (`_whose`); `None` if the job is not over (the step made
    no call of the job's)."""
    match ending:
        case Ending.Done():
            return _answered(job, last) if whose is not None else None
        case Ending.Failed(error=error):
            return f"[{job.label}] {job.tool} failed: {error}"
        case Ending.Halted(reason=reason):
            return f"[{job.label}] {job.tool} was halted: {reason}"
        case _:
            return f"[{job.label}] {job.tool} was aborted"


class Jobs:
    """Gives every tool the `background` argument, and the model the `jobs`, `cancel`, `sleep` and
    `send` tools (the module docstring)."""

    name = "jobs"
    order: Mapping[str, int] = {"pre_tool": 100, "pre_sample": 100}
    """After the guards: a call they refuse starts no job. After `code`: a bot's sample is
    answered by its hooks first."""
    tool_arguments: Mapping[str, Mapping[str, object]] = {
        ARGUMENT: {
            "type": "boolean",
            "description": (
                "true: run this call in the background. It answers at once with a job id, and "
                "its result is sent to you as a message when it finishes. Use it when you can "
                "keep going without the answer; to wait for it, end your reply. Its time limit "
                "still holds: give bash a `timeout` long enough for the work."
            ),
        }
    }

    """`background`, the argument every other tool is shown with."""

    def __init__(self) -> None:
        self.tools = (self.jobs, self.cancel, self.sleep, self.send)
        self._tree: TreeHandle | None = None
        self._cancelling: set[int] = set()
        """The cursors of the jobs a `cancel` is stopping: it marks them over once they are
        closed, so their last step reports nothing. Each is taken for closed already: `send`
        to it fails, and a job it started reports past it. A message would turn its auto-step
        on again, and a bot whose timer ticks faster than it fires would never rest, so the
        close, which waits for that, would never end."""

    async def start(self, tree: TreeHandle) -> None:
        """Keep the handle a finished job's cursor is closed through."""
        self._tree = tree

    async def stop(self) -> None:
        """Let go of the handle; the driver has cancelled the tasks that close cursors."""
        self._tree = None

    # The call that asks for the background

    async def pre_tool(self, node: NodeHandle, call: CallDraft) -> str | None:
        """Take `background` out of a call, and start a job for one that asked for it."""
        try:
            flag = _flag(call.args_raw)
        except ToolError as e:
            return str(e)
        if flag is None:
            return None
        wanted, call.args_raw = flag
        if not wanted or call.outcome is not None:
            return None
        label, cursor = self._started(node, call)
        call.outcome = Outcome.Ok(
            f"{label} started on cursor {cursor}. Its result will be sent to you when it "
            f'finishes; go on with other work. jobs() lists what is running, cancel("{label}") '
            "ends it."
        )
        return None

    def _started(self, node: NodeHandle, call: CallDraft) -> tuple[str, int]:
        """A new job for the call: its node under the parent of the reply that made the call
        (D36 section 3: where the conversation caused it, beside that reply; made from the batch's
        node), recording the state its script starts from (the one the batch's node has now: a
        `code` call takes its turn, so it is what the reply's earlier `code` calls left, else the
        line's), a cursor on it labelled
        `job:P:N` whose reference is an unset `Config` under it (D39 section 1: its
        configuration branch starts there, off its line), and the message that makes it step.
        The job reaches what the call's maker could (`CallDraft.reach`). Returns the label and
        the cursor."""
        tool = call.tool
        under = node.node.parent
        if under is None:
            raise ValueError(f"node {node.id}, the reply of a call, has no parent")
        to = reply_to(node)
        number = 1
        while self._labelled(node, f"{PREFIX}{to}:{number}"):
            number += 1
        label = f"{PREFIX}{to}:{number}"
        job = Job(tool, call.args_raw, to, label, latest_node(node.tree, node.id), call.reach)
        at = node.append(under, job.body(), derived_from=node.id)
        branch = first_place(node, at)
        cursor = node.open(at)
        node.set_label(label, cursor)
        node.set_reference(cursor, branch)
        node.send(cursor, f"run {tool} in the background for cursor {to}")
        return label, cursor

    @staticmethod
    def _labelled(handle: TreeHandle, label: str) -> bool:
        try:
            handle.label(label)
        except NoSuchLabel:
            return False
        return True

    # The job's cursor

    async def pre_sample(self, cursor: Cursor, subject: Subject) -> str | None:
        """Answer a job's sample, so no model is asked: the first with its call; a bot's later
        ones, which its hooks did not answer, with what its last call said; halt any other. A
        cursor that is not a job (`_job`) is not answered."""
        carried = _carried(cursor.cursor(cursor.id).labels)
        if not carried:
            return None
        ref_walk = cursor.reference_walk(cursor.id)
        found = _job(carried, ref_walk)
        if found is None:
            return (
                f"this cursor carries {', '.join(carried)} but its reference walk has no job "
                "node for it: set its reference to the job's"
            )
        node, job = found
        if _over(cursor.tree, node.id):
            return f"{job.label} is over: it takes no message"
        own = Author.Extension(self.name)
        if not _called(ref_walk, node):
            subject.draft = Draft(job.call(f"job{node.id}"), [], own)
            extend(cursor, cursor.id, Body.Custom(JOB_CALLED, job.label), value=False)
        elif subject.draft is None:
            last = cursor.walk()[-1].body
            hooked = groups_on(configuration_branch(ref_walk) or [])
            if not (hooked and isinstance(last, Body.Results)):
                return f"{job.label} has made its call: a job with no hook takes no other message"
            said = _said(last)
            subject.draft = Draft(Body.Assistant([Part.Text(said)], Stop.End), [], own)
        return None

    async def post_step(self, cursor: Cursor, subject: Subject) -> str | None:
        """Report a job that is over to the cursor that asked for it, and close its cursor."""
        walk = cursor.walk()
        ref_walk = cursor.reference_walk(cursor.id)
        found = _job(_carried(cursor.cursor(cursor.id).labels), ref_walk)
        if found is None or _over(cursor.tree, found[0].id):  # no job, or `pre_sample` halted it
            return None
        if cursor.id in self._cancelling:  # `cancel` marks it over once it is closed
            return None
        node, job = found
        last = walk[-1].body
        whose = _whose(walk, node)
        message = _ended(job, subject.ending, last, whose)
        if message is None:
            return None
        if isinstance(subject.ending, Ending.Done) and groups_on(values_of(cursor, cursor.id)):
            failed = _failed(last)
            if failed is None:
                return None  # a bot stays for as long as it has a hook
            if whose == "hook":  # a hook's call, not the job's own
                if self._takes(cursor, job.by):
                    cursor.send(job.by, signed(job.label, f"{HOOK_FAILED}:\n{failed}"))
                return None
        cursor.append(node.id, Body.Custom(JOB_DONE, message))
        cursor.set_auto(False)
        if self._takes(cursor, job.by):
            for item in cursor.cursor(cursor.id).items:  # what it was sent and never read
                if isinstance(item.data, ItemData.Input):
                    cursor.send(job.by, item.data.text)
                    cursor.remove_item(item.id)
            cursor.send(job.by, message)
        else:
            cursor.tell(f"{message}\n(cursor {job.by}, which started it, is closed)")
        self._close(cursor.id)
        return None

    def _takes(self, handle: TreeHandle, cursor: int) -> bool:
        """Whether `cursor` takes a message: it is open and no `cancel` is closing it."""
        return cursor in handle.cursors() and cursor not in self._cancelling

    def _close(self, cursor: int) -> None:
        """Close a job's cursor once it rests."""
        tree = self._tree
        if tree is None:
            raise RuntimeError("jobs: not started")

        async def closed() -> None:
            await tree.rest(cursor)
            with contextlib.suppress(CursorClosed):
                await tree.close_cursor(cursor)

        tree.spawn(closed())

    # The tools

    def _open(self, node: TreeHandle) -> list[tuple[int, Node, Job]]:
        """Each open cursor that carries the label of a job not yet over: the cursor, the `job`
        node and the job. The label alone selects: a cursor without it is not listed, and the
        job's cursor is, wherever it stands."""
        found: list[tuple[int, Node, Job]] = []
        for cursor in node.cursors():
            for label in node.cursor(cursor).labels:
                at = _recorded(node.tree, label)
                if at is not None and not _over(node.tree, at[0].id):
                    found.append((cursor, *at))
        return found

    async def jobs(self, node: NodeHandle) -> str:
        """List the background jobs that have not finished: each one's id, whether it is
        running, the cursor that started it, and what it runs. Not for waiting on a job: its
        result is sent to you when it finishes."""
        lines = [
            f"{job.label}{_timer(node, job)}  on cursor {cursor}  {self._state(node, cursor)}  "
            f"reports to cursor {job.by}  {job.tool}: {job.source()}"
            for cursor, _, job in self._open(node)
        ]
        return "\n".join(lines) if lines else "no background jobs are running"

    @staticmethod
    def _state(node: NodeHandle, cursor: int) -> str:
        hooks = hook_names(groups_on(values_of(node, cursor)))
        if node.cursor(cursor).busy:
            return "running"
        return f"waiting for messages ({', '.join(hooks)})" if hooks else "at rest, unfinished"

    async def cancel(
        self, node: NodeHandle, job: Annotated[str, "a job's id, such as job:0:1"]
    ) -> str:
        """End a background job that has not finished. It sends nothing more; what it already
        sent may still arrive. Jobs it started keep running: cancel those too."""
        found = next((f for f in self._open(node) if f[2].label == job), None)
        if found is None:
            running = ", ".join(f[2].label for f in self._open(node)) or "none"
            raise ToolError(f"there is no running job {job!r} (running: {running})")
        cursor, at, record = found
        if cursor == node.cursor_id:
            raise ToolError("a job ends itself by finishing: return from the script")
        bot = _bot_of(node, record)
        if bot is not None and node.cursor_id != record.by:  # the bot replaces its own
            raise ToolError(
                f'{job} is the timer of the bot {bot}: cancel("{bot}") to end the bot (and its '
                "timer); its timer alone is not cancelled"
            )
        if cursor in self._cancelling:
            raise ToolError(f"{job} is being cancelled already")
        await self._end(node, [(cursor, at, f"[{job}] cancelled by cursor {node.cursor_id}")])
        return f"{job} cancelled"

    async def _end(self, handle: TreeHandle, ending: Sequence[tuple[int, Node, str]]) -> None:
        """End jobs that are not over, as `cancel` does: each `(cursor, job node, what its
        `job_done` says)`. Every cursor is closed first, so nothing of a step is written after its
        `job_done` and its last step reports nothing; then each `job_done` is hung."""
        cursors = [cursor for cursor, _, _ in ending]
        self._cancelling.update(cursors)
        try:
            for cursor in cursors:
                with contextlib.suppress(CursorClosed):
                    await handle.close_cursor(cursor)
        finally:
            self._cancelling.difference_update(cursors)
        for _, at, said in ending:
            handle.append(at.id, Body.Custom(JOB_DONE, said))

    async def on_abort(self, tree: TreeHandle, cursor: int) -> None:
        """A job's own cursor aborted (D36 section 3): a job that is not over once its cursor is
        at rest ends as `cancel` ends it. A running job has ended already (its step was aborted,
        and `post_step` reported it), so this ends one that was at rest: a bot between firings
        (with its timer), or one a restart cut off. Its starter reads `[job:P:N] TOOL was
        aborted`, the message an aborted running job sends."""
        if cursor not in tree.cursors() or cursor in self._cancelling:
            return
        found = _job(_carried(tree.cursor(cursor).labels), tree.reference_walk(cursor))
        if found is None or _over(tree.tree, found[0].id):
            return
        node, job = found
        said = f"[{job.label}] {job.tool} was aborted"
        timers = [
            (c, at, f"[{timer.label}] cancelled: its bot {job.label} was aborted")
            for c, at, timer in self._open(tree)
            if c != cursor and _bot_of(tree, timer) == job.label
        ]
        await self._end(tree, [*timers, (cursor, node, said)])
        if self._takes(tree, job.by):
            tree.send(job.by, said)
        else:
            tree.tell(f"{said}\n(cursor {job.by}, which started it, is closed)")

    async def sleep(self, seconds: Annotated[float, "how long to wait, at most 3600"]) -> str:
        """Wait for a number of seconds. For a background script that checks something again
        and again: `sleep(60)` between checks. Not for waiting on your own jobs: their results
        arrive without it; end your reply instead."""
        if not 0 <= seconds <= MAX_SLEEP:
            raise ToolError(f"seconds is between 0 and {MAX_SLEEP:g}, not {seconds:g}")
        await asyncio.sleep(seconds)
        return f"slept {seconds:g} s"

    async def send(
        self,
        node: NodeHandle,
        text: Annotated[str, "the message"],
        to: Annotated[
            int | None, "the number of the cursor to send to; left out, your parent"
        ] = None,
    ) -> str:
        """Send a message to another cursor now, and keep going. With no `to` it goes to your
        parent: the cursor that started you, if you are a background job or a sub-agent (in a
        script, `parent` is its number); else you have none: just reply. For a script that
        watches something: send when it changes. A job's or agent's cursor closes when it
        finishes."""
        labels = node.cursor(node.cursor_id).labels
        target = parent(labels) if to is None else to
        takers = [c for c in node.cursors() if c != node.cursor_id and self._takes(node, c)]
        others = ", ".join(map(str, takers)) or "none"
        if target is None:
            raise ToolError(
                "this cursor has no parent to send to (no job or agent started it): say it in "
                f"your reply, or name a cursor with to (open: {others})"
            )
        if target == node.cursor_id:
            raise ToolError(f"cursor {target} is this cursor: say it in your reply{_own(node)}")
        if not self._takes(node, target):  # closed, or a `cancel` is closing it
            whose = ", this cursor's parent," if to is None else ""
            raise ToolError(f"cursor {target}{whose} is not open (open: {others})")
        node.send(target, signed(name(node.cursor_id, labels), text))
        return f"sent to cursor {target}"
