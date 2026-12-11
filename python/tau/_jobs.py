"""`Jobs`: the built-in extension that runs a tool call in the background (D36).

Every other tool gets one more argument, `background` (the extension's `tool_arguments`). A
call made with it true is not run in its batch: it answers at once with a **job**'s name, and
the call runs on a cursor of its own.

A job is a **programmed cursor**: a cursor whose samples this extension answers (`pre_sample`),
so no model is ever asked. Its program is one step long: make the call, and report. The cursor
is opened on a `job` node (a `Custom` node hung under the session's prefix, holding the tool, its
arguments and the cursor that asked), labelled `job:P:N` as a sub-agent is labelled `agent:P:N`,
and sent one message. The job is the cursor that carries the label (core saves it, so a reload
changes nothing); the `job` node on its walk records what it runs and why that line exists. Any
other cursor on the line is an ordinary cursor, and the job's cursor moved off its line has nothing
to run: this extension leaves both alone. Its sample is answered with a batch of that one call,
which runs as a model's call does: through `pre_tool` and `pre_result` (so permissions and the
other guards judge it, and ask on the job's cursor), with its progress shown and its `Results`
node on the job's walk. When the step ends, `post_step` sends what the call answered to the
cursor that asked, as a message it reads at its next step (a cursor at rest wakes and answers),
hangs a `job_done` node beside the `job` node, and the cursor is closed.

The call can be `code` (`CodeMode`): the job is then a script the model wrote, running with no
model call for as long as it likes, with `sleep` to wait and `send` to message its parent (the
cursor that started it, `tau._parents`) while it goes on. It starts with the variables the
model's scripts had when it was started, and leaves none behind.

Four tools: `jobs()` lists the jobs that have not finished, `cancel(job)` ends one, for use in a
job, `sleep(seconds)`; and `send(text, to)`, a message to another cursor, by default the parent
of the one that sends (so a sub-agent has it too).

What a job starts reports past it, to the cursor that can read (`tau._parents.reply_to`), and
what a job was sent and never read goes to its parent when it ends. Esc on the cursor that
started a job does not end it: `cancel` does, or aborting the job's own cursor. A job cut
off by a restart comes back at rest and unfinished; `jobs` shows it. Off until turned on
(`tau ext enable jobs`).
"""

import asyncio
import contextlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, cast

from tau._code_hooks import hooks_on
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
from tau._lines import prefix_length
from tau._parents import JOB, name, nodes_of, parent, reply_to, signed
from tau._protocols import CallDraft
from tau._tools import ToolError

ARGUMENT = "background"
"""The argument every other tool is given."""
JOB_DONE = "job_done"
"""The kind of the `Custom` node hung beside a `job` node once the job is over."""
PREFIX = "job:"
"""What every job's label starts with: `job:P:N`, for the cursor `P` that started it."""
MAX_SLEEP = 3600.0
_SHOWN = 200


@dataclass(frozen=True)
class Job:
    """What a `job` node holds: the `tool` to call with `args_raw`, the cursor `by` that asked
    for it, and its `label`."""

    tool: str
    args_raw: str
    by: int
    label: str

    def body(self) -> Body:
        """The `Custom` node that holds it."""
        return Body.Custom(JOB, json.dumps(self.__dict__))

    @staticmethod
    def of(body: Body) -> "Job | None":
        """The job a node with this body holds; `None` for any other body. `ValueError` for a
        `job` node whose data is not one."""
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
        return Job(tool, args_raw, by, label)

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


def _job(labels: Sequence[str], walk: Sequence[Node]) -> tuple[Node, Job] | None:
    """The job that a cursor with these `labels` is, with the `job` node that records it, read
    from the cursor's `walk`. `None` for a cursor that carries no job's label (any cursor may be
    on a job's line: that does not make it the job), and for a job's cursor that is not on its
    line (there is nothing for it to run)."""
    if not any(label.startswith(PREFIX) for label in labels):
        return None
    for node in walk:
        job = Job.of(node.body)
        if job is not None and job.label in labels:
            return node, job
    return None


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


def _ended(job: Job, ending: Ending | None, last: Body) -> str | None:
    """The message a job's starter reads for a step that ended `ending` on a node with body
    `last`; `None` if the job is not over (the step made no call)."""
    match ending:
        case Ending.Done():
            return _answered(job, last) if isinstance(last, Body.Results) else None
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
                "keep going without the answer."
            ),
        }
    }

    """`background`, the argument every other tool is shown with."""

    def __init__(self) -> None:
        self.tools = (self.jobs, self.cancel, self.sleep, self.send)
        self._tree: TreeHandle | None = None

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
        label, cursor = self._started(node, call.tool, call.args_raw)
        call.outcome = Outcome.Ok(
            f"{label} started on cursor {cursor}. Its result will be sent to you when it "
            f'finishes; go on with other work. jobs() lists what is running, cancel("{label}") '
            "ends it."
        )
        return None

    def _started(self, node: NodeHandle, tool: str, args_raw: str) -> tuple[str, int]:
        """A new job for the call: its node under the prefix (made from the batch's node, so a
        script it runs starts with that branch's variables), a cursor on it labelled
        `job:P:N`, and the message that makes it step. Returns the label and the cursor."""
        walk = node.walk()
        prefix = walk[prefix_length(walk) - 1].id
        to = reply_to(node)
        number = 1
        while self._labelled(node, f"{PREFIX}{to}:{number}"):
            number += 1
        label = f"{PREFIX}{to}:{number}"
        job = Job(tool, args_raw, to, label)
        at = node.append(prefix, job.body(), derived_from=node.id)
        cursor = node.open(at)
        node.set_label(label, cursor)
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
        walk = cursor.walk()
        found = _job(cursor.cursor(cursor.id).labels, walk)
        if found is None:
            return None
        node, job = found
        if _over(cursor.tree, node.id):
            return f"{job.label} is over: it takes no message"
        own = Author.Extension(self.name)
        after = walk[[n.id for n in walk].index(node.id) + 1 :]
        if not any(isinstance(n.body, Body.Assistant) for n in after):
            call = Part.Call(f"job{node.id}", job.tool, job.args_raw)
            subject.draft = Draft(Body.Assistant([call], Stop.Tools), [], own)
        elif subject.draft is None:
            last = walk[-1].body
            if not (hooks_on(cursor.tree, walk[-1].id) and isinstance(last, Body.Results)):
                return f"{job.label} has made its call: a job with no hook takes no other message"
            said = _said(last)
            subject.draft = Draft(Body.Assistant([Part.Text(said)], Stop.End), [], own)
        return None

    async def post_step(self, cursor: Cursor, subject: Subject) -> str | None:
        """Report a job that is over to the cursor that asked for it, and close its cursor."""
        walk = cursor.walk()
        found = _job(cursor.cursor(cursor.id).labels, walk)
        if found is None or _over(cursor.tree, found[0].id):
            return None
        node, job = found
        last = walk[-1].body
        message = _ended(job, subject.ending, last)
        if message is None:
            return None
        if isinstance(subject.ending, Ending.Done) and hooks_on(cursor.tree, walk[-1].id):
            failed = _failed(last)
            if failed is None:
                return None  # a bot stays for as long as it has a hook
            if walk[-2].by != Author.Extension(self.name):  # a hook's call, not the job's own
                if job.by in cursor.cursors():
                    cursor.send(job.by, signed(job.label, f"a hook failed:\n{failed}"))
                return None
        cursor.append(node.id, Body.Custom(JOB_DONE, message))
        cursor.set_auto(False)
        if job.by in cursor.cursors():
            for item in cursor.cursor(cursor.id).items:  # what it was sent and never read
                if isinstance(item.data, ItemData.Input):
                    cursor.send(job.by, item.data.text)
                    cursor.remove_item(item.id)
            cursor.send(job.by, message)
        else:
            cursor.tell(f"{message}\n(cursor {job.by}, which started it, is closed)")
        self._close(cursor.id)
        return None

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

    def _open(self, node: NodeHandle) -> list[tuple[int, Node, Job, bool]]:
        """Each open cursor that carries the label of a job not yet over: the cursor, the `job`
        node, the job, and whether the cursor is on the job's line. The label alone selects: a
        cursor on a job's line without it is not listed, and the job's cursor is, wherever it
        is."""
        found: list[tuple[int, Node, Job, bool]] = []
        for cursor in node.cursors():
            state = node.cursor(cursor)
            on = _job(state.labels, node.tree.walk(state.at))
            for label in state.labels:
                at = on if on is not None and on[1].label == label else _recorded(node.tree, label)
                if at is not None and not _over(node.tree, at[0].id):
                    found.append((cursor, *at, at is on))
        return found

    async def jobs(self, node: NodeHandle) -> str:
        """List the background jobs that have not finished: each one's id, whether it is
        running, the cursor that started it, and what it runs."""
        lines = [
            f"{job.label}  on cursor {cursor}  {self._state(node, cursor, on_line)}  "
            f"reports to cursor {job.by}  {job.tool}: {job.source()}"
            for cursor, _, job, on_line in self._open(node)
        ]
        return "\n".join(lines) if lines else "no background jobs are running"

    @staticmethod
    def _state(node: NodeHandle, cursor: int, on_line: bool) -> str:
        state = node.cursor(cursor)
        if not on_line:
            return "moved off its line, unfinished"
        hooks = hooks_on(node.tree, state.at)
        if state.busy:
            return "running"
        return f"waiting for messages ({', '.join(hooks)})" if hooks else "at rest, unfinished"

    async def cancel(
        self, node: NodeHandle, job: Annotated[str, "a job's id, such as job:0:1"]
    ) -> str:
        """End a background job now. Nothing more is sent to you from it."""
        found = next((f for f in self._open(node) if f[2].label == job), None)
        if found is None:
            running = ", ".join(f[2].label for f in self._open(node)) or "none"
            raise ToolError(f"there is no running job {job!r} (running: {running})")
        cursor, at, _, _ = found
        if cursor == node.cursor_id:
            raise ToolError("a job ends itself by finishing: return from the script")
        node.append(at.id, Body.Custom(JOB_DONE, f"[{job}] cancelled by cursor {node.cursor_id}"))
        with contextlib.suppress(CursorClosed):
            await node.close_cursor(cursor)
        return f"{job} cancelled"

    async def sleep(self, seconds: Annotated[float, "how long to wait, at most 3600"]) -> str:
        """Wait for a number of seconds. For a background script that checks something again
        and again: `sleep(60)` between checks."""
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
        script, `parent` is its number). For a script that watches something: send when it
        changes."""
        labels = node.cursor(node.cursor_id).labels
        target = parent(labels) if to is None else to
        others = ", ".join(str(c) for c in node.cursors() if c != node.cursor_id) or "none"
        if target is None:
            raise ToolError(
                "this cursor has no parent to send to (no job or agent started it): "
                f"name a cursor with to (open: {others})"
            )
        if target == node.cursor_id:
            raise ToolError(f"cursor {target} is this cursor: say it in your reply")
        if target not in node.cursors():
            whose = ", this cursor's parent," if to is None else ""
            raise ToolError(f"cursor {target}{whose} is not open (open: {others})")
        node.send(target, signed(name(node.cursor_id, labels), text))
        return f"sent to cursor {target}"
