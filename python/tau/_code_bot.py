"""`Bot(...)` in a background script: a bot made of plain functions (D37 section 5, proposed).

`Bot(on_message=f, every=g, rate=s)` is sugar over a script's hooks (`tau._code_hooks`) and jobs
(`tau._jobs`); nothing here is new to the tree. It defines and installs one hook of its own,
`bot_hook` (`BOT_HOOK`), a top-level `def` written for it, which shares the script's variables as
any hook does. A firing of it calls `f(m)` once for each message that arrived, and `g()` once if
the bot's **timer** ticked since the last firing, however many ticks wait.

The timer is a second job the bot's script starts: `code(TIMER, background=True)`, a loop that
sleeps `rate` seconds and sends the bot `tick` (`TICK`), and ends by itself on the first send that
fails, which is when the bot's cursor is not open (cancelled, over, closed). Its ticks are
messages to the bot: `bot_hook` knows them by their sender, the timer's label, which the bot
keeps in the variable `bot_state` (`BOT_STATE`) with `rate` and the count of firings in a row
that failed. Nothing a person types can be a tick: a person's message has no sender.

A restart cuts the timer's call off and nothing steps it again (D36 section 3), so `CodeMode`'s
`start` sends each bot `RESTART` (authored by `code`): `bot_hook` then cancels the old timer and
starts a new one. A timer that ends while its bot runs is replaced the same way, and the bot's
starter is told.

A function that raises fails the firing, which `Jobs` reports to the starter with the bot still
running; the error (`BotFailed`) names the function and its line. The third firing in a row that
fails ends the bot (`MAX_FAILURES`): its hook is removed, its timer cancelled, and what failed is
its result.
"""

import inspect
import json
import re
import types
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any, Protocol, cast

from tau._code_hooks import groups_on, hook_names
from tau._code_names import Tools, name_hint
from tau._code_run import ToolFailed
from tau._code_state import Result
from tau._jobs import MAX_SLEEP
from tau._parents import is_job, name, values_of

BOT_HOOK = "bot_hook"
"""The name of the hook `Bot` installs."""
BOT_STATE = "bot_state"
"""The script variable that holds what a bot keeps of itself: `rate`, `timers`, `failures`."""
TICK = "tick"
"""What a bot's timer sends it."""
RESTART = "restarted: the bot's timer starts again"
"""What `CodeMode.start` sends each bot that `Bot` made."""
MAX_FAILURES = 3
"""The firings in a row that may fail before the bot is ended."""
READS = "job_can_read"
"""The script variable that says whether what a job starts reports to it (`tau._code_mode`)."""
_FROM_JOBS = "extension:jobs"
_FROM_CODE = "extension:code"
_STARTED = re.compile(r"^(job:\d+:\d+) started on cursor \d+")
TIMER = """while True:
    sleep({rate!r})
    try:
        send("tick", to={bot})
    except ToolError:
        break
"cursor {bot}, the bot, is not open: its timer stops"
"""
"""The source of a bot's timer, for `rate` and the bot's cursor `bot`."""


def _timer_pattern() -> re.Pattern[str]:
    """`TIMER` as a pattern: any `rate`, and the same `bot` wherever it is named."""
    pattern, named = "", False
    for part in re.split(r"(\{rate!r\}|\{bot\})", TIMER):
        if part == "{rate!r}":
            pattern += r"[0-9.e+-]+"
        elif part == "{bot}":
            pattern += "(?P=bot)" if named else r"(?P<bot>\d+)"
            named = True
        else:
            pattern += re.escape(part)
    return re.compile(pattern)


_TIMER = _timer_pattern()


class BotFailed(Exception):
    """A function of a bot's raised: the message names it, the error and its line. A firing
    that ends with one answers the message alone (`CodeMode`'s `_said`)."""


class BotCall(Protocol):
    """What `Bot` needs of the `code` call it runs in (`tau._code_mode._Session`)."""

    names: dict[str, object]
    defined: dict[str, tuple[str, object]]

    def named(self, hook: object) -> str: ...
    def hooks(self) -> list[str]: ...
    def install(self, name: str) -> None: ...
    def remove(self, name: str) -> None: ...
    def drop(self, senders: Collection[str], text: str) -> None: ...
    def tool(self, name: str, args_raw: str) -> Result: ...
    def registered(self) -> Collection[str]: ...


class Bots:
    """`Bot(on_message=f, every=g, rate=s)` makes this background job a bot. `f(m)`, a top-level
    def, is called once for each message sent to the bot, with that one message (`m["text"]`,
    `m["sender"]`: the job or agent that sent it, None from a person). With `on_message`,
    what the script starts after `Bot(...)` returns reports to the bot, and comes to `f`; what it
    starts before reports to whoever started the script: start agents after `Bot(...)`, or from
    `f` or `g`. A result of what the bot started comes with `m["sender"]` its job's label
    (`job:P:N`; `agent(task=t, background=True)` returns a sentence that starts with it, not the
    label alone), so key what you collect on `m["sender"]`. Its `m["text"]` is the notice:
    `agent finished:\\nagent:P:K answered:\\n` then the answer, which is
    `m["text"].split("answered:\\n", 1)[-1]` (`agent failed:\\n` and the error if it failed).
    `g()`, a top-level def with no arguments, is called at most every `s` seconds (`every` is a
    def, `rate` the number), on ticks from a timer, a second job the bot starts; ticks that wait
    are one call. Give `f`, `g` with `s`, or both. State is the script's top-level variables:
    set one in `f` or `g` with `global`; an attribute set on a function is not kept (a def is
    kept as its source). `cancel` of the bot's job ends it and its timer; cancel of the timer
    alone is refused. An error raised in `f` or `g` (a `ToolError` too) is sent to whoever
    started the bot, which keeps running; the third firing in a row that fails ends it. So do
    not catch errors to keep the bot alive: that hides them. A `while True: sleep` loop cannot
    hear messages; a watcher that only sends is `Bot(every=check, rate=15)`. (`bot_hook`, the
    hook it installs, calls
    `Bot.answer`.)"""

    def __init__(self, script: BotCall, cursor: int, labels: Sequence[str], job: bool) -> None:
        self._script = script
        self._cursor = cursor
        self._label = name(cursor, labels)
        self._job = job
        self.open: set[str] = set()
        """The labels of every open cursor when the call began (`CodeMode` fills it in)."""

    def __repr__(self) -> str:
        return "Bot(on_message=f, every=g, rate=seconds): make this background job a bot"

    def __call__(self, on_message: object = None, every: object = None, rate: object = None) -> str:
        """Make this background job a bot, and return what it is. `on_message(m)`, a top-level
        def, is called once for each message sent to it, with that message (`text`, `sender`,
        `by`): the results of what the bot starts come so too. `every()`, a top-level def with
        no arguments, is called at most every `rate` seconds, from ticks a timer job it starts
        sends it. Top-level variables are kept from one call to the next (`global n` to set
        one); attributes set on a function are not. `cancel` of the bot's job ends it, and its
        timer within `rate` seconds."""
        if not self._job:
            raise RuntimeError("a bot runs in the background: code(source, background=True)")
        if BOT_HOOK in self._script.hooks():
            raise ValueError(f"this job is a bot already ({BOT_HOOK}): cancel it and start another")
        on, ev = _checked(self._script, on_message, every, rate)
        source = (
            f"def {BOT_HOOK}(messages):\n    return Bot.answer(messages, {on}, {ev}, {BOT_STATE})\n"
        )
        names = self._script.names
        exec(compile(source, f"<{BOT_HOOK}>", "exec"), names)
        self._script.defined[BOT_HOOK] = (source, names[BOT_HOOK])
        state: dict[str, Any] = {"rate": rate, "timers": [], "failures": 0}
        names[BOT_STATE] = state
        self._script.install(BOT_HOOK)
        if ev != "None":
            self._arm(state)
        if on == "None":  # nothing would hear: what its functions start reports to the starter
            names[READS] = False
        said = f"{self._label} is a bot: on_message={on}, every={ev}"
        if state["timers"]:
            said += f" at most every {state['rate']:g} s (ticks from {state['timers'][-1]})"
        return said + f'; cancel("{self._label}") ends it'

    def answer(
        self,
        messages: Sequence[Mapping[str, object]],
        on_message: Callable[[object], object] | None,
        every: Callable[[], object] | None,
        state: dict[str, Any],
    ) -> object:
        """`bot_hook`'s body: call `on_message` for each message that is not the timer's or a
        restart, `every` once if the timer ticked; start the timer again after a restart or once
        it ended. Raises `BotFailed` for what failed, or ends the bot on the `MAX_FAILURES`th
        firing in a row that failed."""
        timers: list[str] = state["timers"]
        ticks, ended, restarted = 0, None, False
        failed: list[str] = []
        for m in messages:
            sender, text = m.get("sender"), m.get("text")
            if m.get("by") == _FROM_CODE and text == RESTART:
                restarted = True
            elif m.get("by") == _FROM_JOBS and sender in timers:
                if sender == timers[-1]:
                    ticks, ended = (ticks + 1, ended) if text == TICK else (ticks, text)
            elif on_message is not None:
                failed += _failure(self._script, "on_message", on_message, (m,))
        if every is not None and (restarted or ended is not None):
            self._arm(state, None if restarted else str(ended))
        if every is not None and ticks:
            failed += _failure(self._script, "every", every, ())
        return self._judged(state, failed)

    def _judged(self, state: dict[str, Any], failed: list[str]) -> object:
        if not failed:
            state["failures"] = 0
            return None
        state["failures"] += 1
        more = f" (and {len(failed) - 1} more of this firing's calls)" if len(failed) > 1 else ""
        said = f"{failed[0]}{more}"
        if state["failures"] < MAX_FAILURES:
            raise BotFailed(said)
        for label in state["timers"][-1:]:
            if label in self.open:
                self._script.tool("cancel", json.dumps({"job": label}))
        self._script.drop(state["timers"], TICK)  # what waits goes to the starter: not ticks
        self._script.remove(BOT_HOOK)
        return f"the bot is over: {MAX_FAILURES} firings in a row failed; the last: {said}"

    def _arm(self, state: dict[str, Any], ended: str | None = None) -> None:
        """Start a timer, and cancel the one before it if it is still open. `ended`: what the
        one before said when it ended, which the starter is told. It is started while the script
        reads (`job_can_read`), so it reports to the bot, which drops what it says."""
        timers: list[str] = state["timers"]
        if timers and ended is None and timers[-1] in self.open:
            self._script.tool("cancel", json.dumps({"job": timers[-1]}))
        names = self._script.names
        reads = names.get(READS)
        names[READS] = True
        source = TIMER.format(rate=float(state["rate"]), bot=self._cursor)
        said = str(self._script.tool("code", json.dumps({"source": source, "background": True})))
        names[READS] = reads
        found = _STARTED.match(said)
        if found is None:
            raise RuntimeError(f"the bot's timer did not start: {said}")
        timers.append(found.group(1))
        if ended is not None:
            note = f"the bot's timer {timers[-2]} ended ({ended}): {timers[-1]} took over"
            self._script.tool("send", json.dumps({"text": note}))


def _checked(script: BotCall, on_message: object, every: object, rate: object) -> tuple[str, str]:
    """The names of `on_message` and `every` (`"None"` for one not given), once the arguments are
    shown to make a bot; `TypeError` or `ValueError` saying what to write if not."""
    if on_message is None and every is None:
        raise TypeError(
            "Bot needs on_message, every or both: Bot(on_message=f), "
            "Bot(every=g, rate=30) or Bot(on_message=f, every=g, rate=30)"
        )
    if every is not None and rate is None:
        raise TypeError(
            "every needs rate, the least seconds between its calls: Bot(every=g, rate=30)"
        )
    if every is None and rate is not None:
        raise TypeError(
            "rate is the seconds between every's calls: give every too, or leave it out"
        )
    if rate is not None and (
        isinstance(rate, bool) or not isinstance(rate, int | float) or not 0 < rate <= MAX_SLEEP
    ):
        raise ValueError(f"rate is seconds, over 0 and at most {MAX_SLEEP:g}, not {rate!r}")
    on = "None" if on_message is None else _function(script, "on_message", on_message, 1)
    ev = "None" if every is None else _function(script, "every", every, 0)
    return on, ev


def _function(script: BotCall, role: str, function: object, arguments: int) -> str:
    """The name of `function`, a top-level def that takes `arguments` arguments."""
    try:
        found = script.named(function)
    except TypeError as e:
        raise TypeError(f"{role}: {e}") from None
    assert isinstance(function, types.FunctionType)
    signature = inspect.signature(function)
    try:
        signature.bind(*([None] * arguments))
    except TypeError:
        shape = f"def {found}(m)" if arguments else f"def {found}()"
        what = "one message" if arguments else "no arguments"
        raise TypeError(f"{role} is called with {what}: {shape}, not {found}{signature}") from None
    return found


def _failure(
    script: BotCall, role: str, function: Callable[..., object], args: tuple[object, ...]
) -> list[str]:
    """Call `function`: `[]`, or one line saying how it failed and where."""
    try:
        function(*args)
    except Exception as e:
        where = _line(script, e)
        tools = script.names.get("tools")
        reached = tools.keys() if isinstance(tools, Tools) else ()
        hint = name_hint(e, reached, script.registered())
        kind = "ToolError" if isinstance(e, ToolFailed) else type(e).__name__  # the script's name
        return [f"{role} ({function.__name__}) failed: {kind}: {e}{hint}{where}"]
    return []


def _line(script: BotCall, error: BaseException) -> str:
    """Where in a script's function `error` was raised, as ` (line N of f: the line)`."""
    found: tuple[str, int] | None = None
    trace = error.__traceback__
    while trace is not None:
        file = trace.tb_frame.f_code.co_filename  # rules: allow(frame): Python's name
        defined = file[1:-1] if file.startswith("<") else None
        if defined is not None and defined in script.defined and defined != BOT_HOOK:
            found = (defined, trace.tb_lineno)
        trace = trace.tb_next
    if found is None:
        return ""
    function, at = found
    lines = script.defined[function][0].splitlines()
    text = lines[at - 1].strip() if 0 < at <= len(lines) else ""
    return f" (line {at} of {function}: {text})"


def bots(tree: Any) -> list[int]:
    """The open cursors whose hooks include `bot_hook`: the bots `Bot` made."""
    return [c for c in tree.cursors() if BOT_HOOK in hook_names(groups_on(values_of(tree, c)))]


def timer_of(tree: Any, tool: str, args_raw: str, by: int) -> str | None:
    """The label of the bot whose timer a job is, for the job's `tool`, its arguments `args_raw`
    and `by`, the cursor it reports to: a `code` job running `TIMER` for `by`, while `by` is open
    (from the moment `Bot` starts the timer, before its hook is installed). `None` for any other
    job, or a timer whose bot is closed."""
    if tool != "code" or by not in tree.cursors():
        return None
    try:
        args: object = json.loads(args_raw)
    except ValueError:
        return None
    source = cast("dict[str, object]", args).get("source") if isinstance(args, dict) else None
    found = _TIMER.fullmatch(source) if isinstance(source, str) else None
    if found is None or int(found["bot"]) != by:
        return None
    return name(by, tree.cursor(by).labels)


def bot_helper(script: BotCall, node: Any) -> Bots:
    """`Bot` for a script that runs on `node`'s cursor."""
    cursor = node.cursor_id
    labels = node.cursor(cursor).labels
    made = Bots(script, cursor, labels, is_job(labels, node.reference_walk(cursor)))
    made.open = {label for c in node.cursors() for label in node.cursor(c).labels}
    return made
