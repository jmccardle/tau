"""`Bot(...)` in a background script (D37 section 5, proposed): a bot made of plain functions.

`on_message(m)` is called once for each message, `every()` once for the ticks of the bot's timer
that wait, at most one call per tick; the timer is a job the bot starts, and it ends by itself
once the bot's cursor is not open. A restart starts a new timer. What fails is said to the
starter with the bot still running, and the third firing in a row that fails ends the bot.

A bot with a timer never lets the session settle (its timer always has a `sleep` out), so these
tests wait for what they need with `waits` and settle only once the timer is gone."""

import asyncio
import json
import re
import time
from collections.abc import Callable
from pathlib import Path

from fakes import FakeProvider, FakeTool, Gate
from harness import Harness, say, scenario
from test_jobs_edges import asks, call, outcomes, script, shout, users

from tau import Agents, Author, Body, CodeMode, Jobs, Outcome, Part

WAIT_SECONDS = 30.0


async def waits(h: Harness, ready: Callable[[], bool], what: str) -> None:
    """Yield until `ready()`: a timer's tick is real time, which `settle` never waits for."""
    deadline = time.monotonic() + WAIT_SECONDS
    while not ready():
        h.check()
        if time.monotonic() > deadline:
            raise AssertionError(f"not within {WAIT_SECONDS} s: {what}")
        await asyncio.sleep(0.005)


def marks(tool: FakeTool) -> list[str]:
    return [str(c["text"]) for c in tool.calls]


def firings(h: Harness, cursor: int) -> list[list[str]]:
    """The messages of each firing on the cursor's walk, oldest first."""
    found: list[list[str]] = []
    waiting: list[str] = []
    closed = dict(h.session.closed())
    at = closed[cursor] if cursor in closed else h.session.cursor(cursor).at
    for node in h.session.tree.walk(at):
        body = node.body
        if isinstance(body, Body.User):
            waiting.append(body.text)
        elif isinstance(body, Body.Assistant) and node.by == Author.Extension("code"):
            if any(isinstance(p, Part.Call) and p.id.startswith("hook") for p in body.parts):
                found.append(waiting)
            waiting = []
        elif not isinstance(body, Body.Results | Body.Custom):
            waiting = []
    return found


def replied(h: Harness) -> str | None:
    """The text of the model's reply cursor 0 rests on, if it rests on one."""
    node = h.session.tree.node(h.session.cursor(0).at)
    if h.session.cursor(0).busy or not isinstance(node.body, Body.Assistant):
        return None
    return "".join(p.text for p in node.body.parts if isinstance(p, Part.Text))


def open_jobs(h: Harness) -> list[str]:
    return sorted(label for c in h.session.cursors() for label in h.session.cursor(c).labels)


# on_message: one call per message, state kept


NOTE = """
def note(m):
    seen.append(m["text"])
    mark(text=f"{len(seen)} {m['text']} {m['sender']} {m['by']}")

seen = []
Bot(on_message=note)
"""


@scenario
async def test_on_message_is_called_once_per_message_and_keeps_its_variables(
    tmp_path: Path,
) -> None:
    """Three messages that wait while the bot is busy are one firing and three calls, each with
    one message as `walk()` gives it, going on from the variables the last firing left."""
    mark = FakeTool("mark", "marked", gate=Gate())
    provider = FakeProvider([script(NOTE, background=True), say("started")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[mark], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    assert outcomes(h.bodies(bot))[0] == Outcome.Ok(
        'job:0:1 is a bot: on_message=note, every=None; cancel("job:0:1") ends it'
    )
    await h.send("first", cursor=bot)
    await h.settle()  # held in its call of mark
    for text in ("a", "b", "c"):
        await h.send(text, cursor=bot)
    assert mark.gate is not None
    mark.gate.release()
    await h.settle()
    assert marks(mark) == [
        "1 first None frontend:term",
        "2 a None frontend:term",
        "3 b None frontend:term",
        "4 c None frontend:term",
    ]
    assert firings(h, bot) == [["first"], ["a", "b", "c"]]
    assert users(h) == ["go"], "the starter is told nothing"
    assert bot in h.session.cursors()
    await h.close()


# the secretary: what the bot starts reports to it


SECRETARY = """
def report(m):
    if m["sender"] is None:
        shout(text=m["text"], background=True)
    else:
        send(f"heard {m['sender']}: {m['text']}")

Bot(on_message=report)
"""


SECRETARY_AGENT = SECRETARY.replace("shout(text=", "agent(task=")


@scenario
async def test_a_bot_hears_the_agent_it_starts_as_a_message(tmp_path: Path) -> None:
    """The secretary: a person's message makes the bot start a sub-agent in the background;
    the agent's answer comes to `on_message` as one message, with the job that ran it as its
    sender, and the bot tells its starter."""
    provider = FakeProvider(
        [script(SECRETARY_AGENT, background=True), say("started"), say("found it"), say("thanks")]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs(), Agents()])
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.send("look it up", cursor=bot)
    await h.settle()
    assert users(h) == [
        "go",
        f"[job:0:1] heard job:{bot}:1: agent finished:\nagent:{bot}:1 answered:\nfound it",
    ]
    assert bot in h.session.cursors(), "the bot stays"
    await h.close()


@scenario
async def test_what_a_bot_starts_comes_to_on_message_with_its_sender(tmp_path: Path) -> None:
    provider = FakeProvider([script(SECRETARY, background=True), say("started"), say("thanks")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.send("hi", cursor=bot)
    await h.settle()
    assert users(h) == ["go", f"[job:0:1] heard job:{bot}:1: shout finished:\nHI"]
    assert bot in h.session.cursors()
    await h.close()


ORDER = """
def report(m):
    send(f"heard {m['sender']}: {m['text']}")

shout(text="early", background=True)
Bot(on_message=report)
shout(text="late", background=True)
"""


@scenario
async def test_what_a_script_starts_after_bot_reports_to_the_bot_and_before_to_its_starter(
    tmp_path: Path,
) -> None:
    """`job_can_read` turns on when `Bot(...)` installs its hook: the job the script started
    before it reports to the starter; the one started after reports to `on_message`."""
    provider = FakeProvider(
        [script(ORDER, background=True), say("started"), say("read"), say("ok")]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await waits(
        h,
        lambda: any(u.startswith("[job:0:1] heard") for u in users(h)),
        "the late job's result heard by the bot",
    )
    await h.settle()
    bot = h.session.label("job:0:1")
    heard = [u for u in users(h) if u.startswith("[job:0:1] heard")]
    assert heard == [f"[job:0:1] heard job:{bot}:1: shout finished:\nLATE"]
    assert [u for u in users(h) if "EARLY" in u] == ["[job:0:2] shout finished:\nEARLY"], (
        "the early one reports to the one who started the script"
    )
    await h.close()


SECRETARY_OF_THREE = """
def report(m):
    answers.append(m["sender"])
    if len(answers) == 3:
        send(f"{len(set(answers))} answers")

answers = []
Bot(on_message=report)
for t in ["read a.txt", "read b.txt", "read c.txt"]:
    agent(task=t, background=True)
"""


@scenario
async def test_agents_started_after_bot_answer_once_each_to_report(tmp_path: Path) -> None:
    """The example in the `code` tool's text: `Bot(on_message=report)`, then
    `agent(task=t, background=True)` per task; each agent's answer is one `report(m)` call, with
    its own job as sender, none reaches the starter, and the bot reports once."""
    provider = FakeProvider([script(SECRETARY_OF_THREE, background=True), *[say("ok")] * 5])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs(), Agents()])
    await h.send("go")
    await waits(h, lambda: "[job:0:1] 3 answers" in users(h), "the bot's one report")
    await h.settle()
    assert users(h) == ["go", "[job:0:1] 3 answers"], "each answer went to the bot, not to you"
    assert h.session.label("job:0:1") in h.session.cursors(), "the bot stays"
    await h.close()


SECRETARY_BY_SENDER = """
def report(m):
    texts[m["sender"]] = m["text"]
    answers[m["sender"]] = m["text"].split("answered:\\n", 1)[-1]
    if len(answers) == 2:
        send(json.dumps({"started": started, "texts": texts, "answers": answers}))

started, texts, answers = [], {}, {}
Bot(on_message=report)
for t in ["read a.txt", "read b.txt"]:
    started.append(agent(task=t, background=True))
"""


@scenario
async def test_a_secretary_tells_answers_apart_by_sender_and_takes_the_answer_after_its_header(
    tmp_path: Path,
) -> None:
    """What the `code` tool's text and `help(Bot)` say (batch 11 of the stories, where a bot
    keyed its answers on what `agent` returned and kept the whole notice): `agent(...,
    background=True)` returns a sentence, not the label; the answer's `m["sender"]` is its job's
    label, which the sentence starts with; `m["text"]` is the notice without its `[job:P:N] `:
    `agent finished:`, `agent:P:K answered:` and the answer, which follows the first `answered:`
    line."""
    provider = FakeProvider([script(SECRETARY_BY_SENDER, background=True), *[say("ok")] * 4])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs(), Agents()])
    await h.send("go")
    await waits(h, lambda: any(u.startswith("[job:0:1] {") for u in users(h)), "the report")
    await h.settle()
    bot = h.session.label("job:0:1")
    (report,) = [u for u in users(h) if u.startswith("[job:0:1] {")]
    got = json.loads(report.removeprefix("[job:0:1] "))
    labels = [f"job:{bot}:1", f"job:{bot}:2"]
    assert [s.split()[0] for s in got["started"]] == labels
    assert all(s != label for s, label in zip(got["started"], labels, strict=True)), (
        "a sentence, not the label"
    )
    assert sorted(got["answers"]) == labels
    assert got["answers"] == dict.fromkeys(labels, "ok")
    for label in labels:
        assert re.fullmatch(
            rf"agent finished:\nagent:{bot}:[12] answered:\nok", got["texts"][label]
        ), got["texts"][label]
    await h.close()


# every: ticks from a timer, joined when they wait


BEAT = """
def beat():
    beats.append(len(beats) + 1)
    hold(text=str(beats[-1]))

beats = []
Bot(every=beat, rate=0.01)
"""


@scenario
async def test_every_runs_on_the_timers_ticks_once_for_those_that_wait(tmp_path: Path) -> None:
    """`every` is held in its first call while the timer goes on ticking: the ticks that wait
    are one firing and one call. The bot is cancelled; its timer ends by itself, reporting
    nothing to the starter."""
    hold = FakeTool("hold", "held", gate=Gate())
    provider = FakeProvider(
        [
            script(BEAT, background=True),
            say("started"),
            asks(call("cancel", "c2", job="job:0:1")),
            say("cancelled"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[hold], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await waits(h, lambda: len(hold.calls) == 1, "the first tick's call of every")
    bot = h.session.label("job:0:1")
    timer = h.session.label(f"job:{bot}:1")
    await waits(h, lambda: len(h.session.cursor(bot).items) >= 3, "three ticks waiting")
    assert hold.gate is not None
    hold.gate.release()
    await waits(h, lambda: len(hold.calls) >= 2, "the waiting ticks' call")
    await h.send("stop it")
    await waits(h, lambda: bot not in h.session.cursors(), "the bot cancelled")
    await waits(h, lambda: timer not in h.session.cursors(), "the timer ended")
    await h.settle()
    ticked = [f for f in firings(h, bot) if f]
    assert len(ticked) - 1 <= len(hold.calls) <= len(ticked), (
        "one call of every per firing (the last may be cut off by the cancel)"
    )
    assert ticked[1] == [f"[job:{bot}:1] tick"] * len(ticked[1])
    assert len(ticked[1]) >= 3, "the ticks that waited were joined"
    assert users(h) == ["go", "stop it"], "nothing from the bot or its timer reaches the starter"
    assert open_jobs(h) == []
    assert h.notices() == [
        f"[job:{bot}:1] code finished:\ncursor {bot}, the bot, is not open: its timer stops\n"
        f"(cursor {bot}, which started it, is closed)"
    ], "the timer's end is a notice to the clients, not a message"
    await h.close()


AGGREGATE = """
def scan(m):
    inbox.append(m["text"])

def send_update():
    if len(inbox) == 2:
        send(", ".join(inbox))
        inbox.clear()

inbox = []
Bot(on_message=scan, every=send_update, rate=0.01)
"""


@scenario
async def test_an_inbox_aggregator_collects_messages_and_sends_them_on_a_tick(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [
            script(AGGREGATE, background=True),
            say("started"),
            say("read"),
            asks(call("cancel", "c2", job="job:0:1")),
            say("cancelled"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await waits(h, lambda: h.session.cursors() == [0, 1, 2], "the bot and its timer")
    bot = h.session.label("job:0:1")
    await h.send("one", cursor=bot)
    await h.send("two", cursor=bot)
    await waits(h, lambda: "[job:0:1] one, two" in users(h), "the update")
    await waits(h, lambda: replied(h) == "read", "the update read")
    await h.send("stop it")
    await waits(h, lambda: h.session.cursors() == [0], "the bot and its timer gone")
    await h.settle()
    assert users(h) == ["go", "[job:0:1] one, two", "stop it"]
    await h.close()


WATCH = """
def look():
    if not started:
        started.append(shout(text="a", background=True).split()[0])

started = []
Bot(every=look, rate=0.01)
"""


@scenario
async def test_what_a_watcher_starts_reports_to_its_starter(tmp_path: Path) -> None:
    """A bot with no `on_message` has nothing to hear with: what `every` starts reports past
    it, to the cursor that started the bot, as a job's does."""
    provider = FakeProvider(
        [
            script(WATCH, background=True),
            say("started"),
            say("read"),
            asks(call("cancel", "c2", job="job:0:1")),
            say("cancelled"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await waits(h, lambda: "[job:0:2] shout finished:\nA" in users(h), "the job's result")
    await waits(h, lambda: replied(h) == "read", "the result read")
    await h.send("stop it")
    await waits(h, lambda: h.session.cursors() == [0], "the bot and its timer gone")
    await h.settle()
    assert users(h) == ["go", "[job:0:2] shout finished:\nA", "stop it"]
    await h.close()


TYPED = """
def note(m):
    mark(text=f"{m['text']} {m['sender']}")

def beat():
    mark(text="beat")

Bot(on_message=note, every=beat, rate=3600)
"""


@scenario
async def test_a_person_typing_tick_is_a_message_not_the_timer(tmp_path: Path) -> None:
    mark = FakeTool("mark", "marked")
    provider = FakeProvider([script(TYPED, background=True), say("started")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[mark], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await waits(h, lambda: len(h.session.cursors()) == 3, "the bot and its timer")
    bot = h.session.label("job:0:1")
    await waits(h, lambda: not h.session.cursor(bot).busy, "the bot at rest")
    await h.send("tick", cursor=bot)
    await waits(h, lambda: len(mark.calls) == 1, "the message")
    assert marks(mark) == ["tick None"], "on_message had it; every was not called"
    await h.close()


# failures


UNCAUGHT = """
def note(m):
    if m["text"] == "case":
        Shout(text=m["text"])
    shout(text=m["text"])

Bot(on_message=note)
"""


@scenario
async def test_what_a_bots_function_raises_reaches_the_starter_with_its_hint(
    tmp_path: Path,
) -> None:
    """Batch 11 of the stories: watchers wrapped their functions in `except ToolError: return`,
    not told that what raises reaches the starter anyway. A tool's error and a `NameError` (with
    its hint, as a script's has) are said to the starter, and the bot keeps running."""
    failing = FakeTool("shout", RuntimeError("too loud"))
    provider = FakeProvider([script(UNCAUGHT, background=True), *[say(f"r{n}") for n in range(4)]])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[failing], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    for text in ("loud", "case"):
        await h.send(text, cursor=bot)
        await h.settle()
    still = "[job:0:1] a hook failed; the bot is still running:\n"
    assert users(h)[1:] == [
        still + "on_message (note) failed: ToolError: RuntimeError: too loud (line 4 of note: "
        'shout(text=m["text"]))',
        still + "on_message (note) failed: NameError: name 'Shout' is not defined; names are "
        'case-sensitive: the tool is shout(...) (line 3 of note: Shout(text=m["text"]))',
    ]
    assert bot in h.session.cursors()
    await h.close()


FAILS = """
def note(m):
    if m["text"] == "boom":
        x = 1 / 0
    return m

Bot(on_message=note)
"""


@scenario
async def test_a_failure_is_said_naming_the_function_and_the_third_in_a_row_ends_the_bot(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([script(FAILS, background=True), *[say(f"r{n}") for n in range(8)]])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    for text in ("boom", "fine", "boom", "boom", "boom"):
        await h.send(text, cursor=bot)
        await h.settle()
    failed = (
        "on_message (note) failed: ZeroDivisionError: division by zero (line 3 of note: x = 1 / 0)"
    )
    still = "[job:0:1] a hook failed; the bot is still running:\n"
    assert users(h)[1:] == [
        still + failed,
        still + failed,
        still + failed,
        f"[job:0:1] code finished:\nthe bot is over: 3 firings in a row failed; the last: {failed}",
    ]
    assert h.session.cursors() == [0]
    await h.close()


BROKEN_EVERY = """
def beat():
    raise KeyError("gone")

Bot(every=beat, rate=0.01)
"""


@scenario
async def test_an_every_that_always_fails_ends_the_bot_and_its_timer(tmp_path: Path) -> None:
    provider = FakeProvider(
        [script(BROKEN_EVERY, background=True), *[say(f"r{n}") for n in range(5)]]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await waits(h, lambda: h.session.cursors() == [0], "the bot and its timer over")
    await h.settle()
    failed = "every (beat) failed: KeyError: 'gone' (line 2 of beat: raise KeyError(\"gone\"))"
    assert users(h)[1:] == [
        f"[job:0:1] a hook failed; the bot is still running:\n{failed}",
        f"[job:0:1] a hook failed; the bot is still running:\n{failed}",
        f"[job:0:1] code finished:\nthe bot is over: 3 firings in a row failed; the last: {failed}",
    ]
    await h.close()


# a restart


RESTARTED = """
def beat():
    beats.append(1)
    mark(text=str(len(beats)))

beats = []
Bot(every=beat, rate=0.05)
"""


@scenario
async def test_a_restart_starts_a_new_timer_and_every_goes_on_from_its_variables(
    tmp_path: Path,
) -> None:
    mark = FakeTool("mark", "marked")
    provider = FakeProvider(
        [
            script(RESTARTED, background=True),
            say("started"),
            asks(call("cancel", "c2", job="job:0:1")),
            say("cancelled"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[mark], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await waits(h, lambda: len(mark.calls) >= 3, "ticks before the restart")
    bot = h.session.label("job:0:1")
    before = len(mark.calls)
    await h.crash()
    await waits(h, lambda: len(mark.calls) >= before + 2, "ticks after the restart")
    counted = [int(m) for m in marks(mark)]
    after = counted[before:]
    # A firing the crash cut off saved nothing: the count goes on from the last one that ended.
    assert after[0] in {before, before + 1}, (before, after)
    assert after == list(range(after[0], after[0] + len(after))), "it went on counting"
    timers = [label for label in open_jobs(h) if label.startswith(f"job:{bot}:")]
    assert timers == [f"job:{bot}:2"], "the timer cut off was cancelled, a new one ticks"
    await h.send("stop it")
    await waits(h, lambda: h.session.cursors() == [0], "the bot and its timer gone")
    await h.settle()
    assert users(h) == ["go", "stop it"]
    await h.close()


# what Bot refuses


REFUSED = """
def f(m):
    pass

def g():
    pass

out = []
for given in [
    {},
    {"every": g},
    {"on_message": f, "rate": 3},
    {"every": g, "rate": 0},
    {"on_message": g},
    {"every": f, "rate": 1},
    {"on_message": lambda m: 0},
]:
    try:
        Bot(**given)
    except Exception as e:
        out.append(type(e).__name__ + ": " + str(e))
Bot(on_message=f)
try:
    Bot(on_message=f)
except ValueError as e:
    out.append("ValueError: " + str(e))
unhook(bot_hook)
del given
"\\n".join(out)
"""


@scenario
async def test_bot_says_what_to_write_for_arguments_that_make_no_bot(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            script("def f(m):\n    pass\nBot(on_message=f)"),
            script(REFUSED, "c2", background=True),
            say("started"),
            say("ok"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    assert outcomes(h.bodies())[0] == Outcome.Err(
        "RuntimeError: a bot runs in the background: code(source, background=True) "
        "(line 3: Bot(on_message=f))"
    )
    assert users(h)[1].splitlines() == [
        "[job:0:1] code finished:",
        "TypeError: Bot needs on_message, every or both: Bot(on_message=f), "
        "Bot(every=g, rate=30) or Bot(on_message=f, every=g, rate=30)",
        "TypeError: every needs rate, the least seconds between its calls: Bot(every=g, rate=30)",
        "TypeError: rate is the seconds between every's calls: give every too, or leave it out",
        "ValueError: rate is seconds, over 0 and at most 3600, not 0",
        "TypeError: on_message is called with one message: def g(m), not g()",
        "TypeError: every is called with no arguments: def f(), not f(m)",
        "TypeError: on_message: a hook is a top-level def, not a lambda, which is not kept: "
        "write def name(messages): at the top level, reading the script's variables",
        "ValueError: this job is a bot already (bot_hook): cancel it and start another",
    ]
    await h.close()


@scenario
async def test_help_of_bot_describes_it(tmp_path: Path) -> None:
    provider = FakeProvider([script("help(Bot)"), say("ok")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await h.settle()
    said = outcomes(h.bodies())[0]
    assert isinstance(said, Outcome.Ok)
    assert said.value.startswith("`Bot(on_message=f, every=g, rate=s)` makes this background job")
    await h.close()


# the timer is the bot's: listed as such, not cancelled alone, replaced when it ends


SLOW = """
def beat():
    pass

Bot(every=beat, rate=3600)
"""


@scenario
async def test_jobs_names_a_bots_timer_and_cancel_of_it_names_the_bot(tmp_path: Path) -> None:
    """A model that took the timer for a stray job: `jobs()` says whose timer it is, and
    `cancel` of it is refused, naming the bot to cancel; the timer goes on ticking."""
    provider = FakeProvider(
        [
            script(SLOW, background=True),
            say("started"),
            asks(call("jobs", "c2"), call("cancel", "c3", job="job:1:1")),
            say("refused"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Jobs()])
    await h.send("go")
    await waits(h, lambda: open_jobs(h) == ["job:0:1", "job:1:1"], "the bot and its timer")
    await waits(h, lambda: replied(h) == "started", "the start read")
    await h.send("tidy up")
    await waits(h, lambda: replied(h) == "refused", "the refusal read")
    listed, refused = outcomes(h.bodies())[-2:]
    assert isinstance(listed, Outcome.Ok)
    timer_line = next(line for line in listed.value.splitlines() if line.startswith("job:1:1"))
    assert timer_line.startswith("job:1:1 (timer of the bot job:0:1: cancel the bot, not this)")
    bot_line = next(line for line in listed.value.splitlines() if line.startswith("job:0:1"))
    assert "timer of" not in bot_line
    assert refused == Outcome.Err(
        'job:1:1 is the timer of the bot job:0:1: cancel("job:0:1") to end the bot (and its '
        "timer); its timer alone is not cancelled"
    )
    assert open_jobs(h) == ["job:0:1", "job:1:1"], "both still run"
    await h.close()


@scenario
async def test_a_timer_that_ends_while_its_bot_runs_is_replaced_and_the_starter_told(
    tmp_path: Path,
) -> None:
    """A timer aborted on its own cursor reports to the bot, which starts another and tells its
    starter which took over; `every` goes on ticking from the new one."""
    mark = FakeTool("mark", "marked")
    provider = FakeProvider(
        [
            script(RESTARTED, background=True),
            say("started"),
            say("noted"),
            asks(call("cancel", "c2", job="job:0:1")),
            say("cancelled"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[mark], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await waits(h, lambda: len(mark.calls) >= 1, "a tick")
    bot = h.session.label("job:0:1")
    first = h.session.label(f"job:{bot}:1")
    await h.abort(first)
    await waits(h, lambda: f"job:{bot}:2" in open_jobs(h), "a new timer")
    before = len(mark.calls)
    await waits(h, lambda: len(mark.calls) >= before + 2, "ticks from the new timer")
    await waits(h, lambda: len(users(h)) == 2, "the starter told")
    said = users(h)[1]
    assert said.startswith(f"[job:0:1] the bot's timer job:{bot}:1 ended ("), said
    assert said.endswith(f"): job:{bot}:2 took over"), said
    await waits(h, lambda: replied(h) == "noted", "the note read")
    await h.send("stop it")
    await waits(h, lambda: h.session.cursors() == [0], "the bot and its timer gone")
    await h.settle()
    await h.close()


GLOBAL = """
def note(m):
    global count
    count += 1
    note.seen = getattr(note, "seen", 0) + 1
    mark(text=f"{count} {note.seen}")

count = 0
Bot(on_message=note)
"""


@scenario
async def test_a_global_set_in_a_function_is_kept_and_an_attribute_of_it_is_not(
    tmp_path: Path,
) -> None:
    """State lives in top-level variables: `global count` in `on_message` goes on counting from
    one firing to the next. A def is kept as its source and made again, so an attribute set on
    it is gone at the next firing."""
    mark = FakeTool("mark", "marked")
    provider = FakeProvider([script(GLOBAL, background=True), say("started")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[mark], extensions=[CodeMode(), Jobs()]
    )
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    for text in ("a", "b", "c"):
        await h.send(text, cursor=bot)
        await h.settle()
    assert marks(mark) == ["1 1", "2 1", "3 1"]
    await h.close()
