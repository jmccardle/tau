"""What the TUI tests share: an app over a Harness client, and waiting for the screen."""

import asyncio
import difflib
import html
import os
import re
import time
import unicodedata
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from fakes import Reply
from harness import Harness
from textual import events
from textual.app import App
from textual.css.query import NoMatches
from textual.keys import KEY_NAME_REPLACEMENTS, REPLACED_KEYS, key_to_character
from textual.message_pump import MessagePump
from textual.pilot import Pilot

from tau import CallDraft, Cursor, NodeHandle, Part, Progress, Subject, Welcome
from tau.tui import TauApp, TauDialog

SIZE = (120, 40)


def say(text: str) -> Reply:
    return Reply([Part.Text(text)])


@asynccontextmanager
async def running(  # noqa: PLR0913 - what a test may vary of the app
    h: Harness,
    tmp_path: Path,
    *,
    client: str = "me:tui",
    theme: str | None = None,
    home: Path | None = None,
    sessions: Path | None = None,
    welcome: Welcome | None = None,
    size: tuple[int, int] = SIZE,
    buffer: int = 256,
) -> AsyncIterator[tuple[TauApp, Pilot[None]]]:
    """The app over a new client of the Harness, running headless; the client is closed after.
    `sessions` is the sessions directory Ctrl+O lists, with `home` the `TAU_HOME` beside it;
    `buffer` is the client's (how many `Live` it holds before it drops one)."""
    connected = await h.connect(client, buffer=buffer)
    app = TauApp(
        connected,
        h.cursor,
        welcome=welcome,
        home=tmp_path / "home" if home is None else home,
        cwd=tmp_path,
        theme=theme,
        sessions=sessions,
    )
    async with app.run_test(size=size) as pilot:
        await until(pilot, lambda: "idle" in app.screen_text() or "working…" in app.screen_text())
        yield app, pilot
        # Leave as `tau` does (`run_async`): the app's loop ends and cancels its workers (a move
        # still drawing), then the screens come down. `run_test` alone takes them down first.
        app.exit()
        await until(pilot, lambda: not app.is_running)
    await connected.close()


async def until(pilot: Pilot[None], ready: Callable[[], bool]) -> None:
    """Let the app and the Harness run until `ready()`. How long that takes is not this function's
    to judge: `HANG` only turns a wait for something that will never come into a failure that
    shows the screen, before pytest-timeout's bound on the whole test."""
    deadline = asyncio.get_running_loop().time() + HANG
    while asyncio.get_running_loop().time() < deadline:
        await pilot.pause(0)  # the screen as laid out: what `ready` reads, a click can land on
        if ready():
            return
        await idle(pilot.app)
    raise AssertionError("the screen never got there")


async def opened(pilot: Pilot[None], selector: str) -> None:
    """Wait until the dialog on top is the one `selector` names and is mounted: it is `ready`, so
    every widget it composes is there and it has asked for the keyboard. `selector` alone shows
    as soon as the dialog's shell does, before what is in it."""
    app = pilot.app

    def ready() -> bool:
        screen = app.screen
        return isinstance(screen, TauDialog) and screen.ready and bool(screen.query(selector))

    await until(pilot, ready)


async def shows(pilot: Pilot[None], app: TauApp, text: str) -> None:
    """Wait until the screen's text holds `text`."""
    try:
        await until(pilot, lambda: text in app.screen_text())
    except AssertionError:
        raise AssertionError(f"{text!r} is not on the screen:\n{app.screen_text()}") from None


async def answer(
    pilot: Pilot[None], app: TauApp, selector: str = ".question-buttons Button"
) -> None:
    """Click a question's button once a click lands on it."""
    await click(pilot, selector)


async def click(pilot: Pilot[None], selector: str) -> None:
    """Click the widget `selector` names once a click lands on it: it has its place on the
    screen and nothing is over it. Layout runs on the screen's refresh timer, not as a message
    `idle` sees, so a click straight after a dialog is mounted can land on nothing (seen on
    Windows) or on what was there before."""
    app = pilot.app

    def placed() -> bool:
        found = app.screen.query(selector)
        if not found:
            return False
        widget = found.first()
        if not widget.region.area:
            return False
        try:
            under, _ = app.screen.get_widget_at(widget.region.x, widget.region.y)
        except NoMatches:
            return False
        return under is widget or widget in under.ancestors

    await until(pilot, placed)
    await pilot.click(selector)


HANG = 180.0
"""Seconds after which a wait is taken to be for something that will never come: a hang detector,
not a guess at how long the app takes. It is under the scenario's bound (`SCENARIO_SECONDS`), so
a wait that never ends fails here, where `shows` can say what the screen held."""
TICK = 0.001
"""How long `idle` sleeps between looks at the message queues."""


def _pumps(app: App[Any]) -> list[MessagePump]:
    """Every message pump of the app that is running: the app, and each widget of each screen on
    its stack (a dialog's callers wait below it)."""
    pumps: list[MessagePump] = [app]
    for screen in app.screen_stack:
        pumps.extend(screen.walk_children(with_self=True))
    return [p for p in pumps if p.is_running]


async def _drain(pumps: list[MessagePump]) -> None:
    """Wait until each of `pumps` has handled every message it held when this was called: a
    callback put at the end of each queue has run, or its pump has stopped (and will not run
    it)."""
    ran: set[int] = set()

    def done(pump: MessagePump) -> None:
        ran.add(id(pump))

    waiting = [p for p in pumps if p.call_later(done, p)]
    while any(id(p) not in ran and p.is_running for p in waiting):
        await asyncio.sleep(TICK)


async def idle(app: App[Any]) -> None:
    """Wait until the app has taken what it was sent, and what that led to: every message pump
    (the app, each widget of each screen) has handled its queue, round after round, until a
    round leaves every queue empty. A key, a focus, a screen pushed, a widget mounted is each a
    message, so the next key lands where the last one left the keyboard.

    This is a fact about the app, not a guess from the clock (the CPU-time test it replaces
    passed at once on Windows, whose process clock ticks every 15.6 ms, and let keys overtake
    the focus they needed). Work outside the app's queues (a worker waiting on the Harness, a
    reply in flight) is not seen here: a test waits for its result `until` it shows."""
    deadline = time.monotonic() + HANG
    while time.monotonic() < deadline:
        pumps = _pumps(app)
        await _drain(pumps)
        await asyncio.sleep(0)  # what the round set going (a task, a callback) takes its turn
        if all(p.message_queue_size == 0 for p in _pumps(app)):
            return
    raise AssertionError("the app never came to rest")


async def rest(pilot: Pilot[None]) -> None:
    """Let the app finish what it is doing and lay its screen out: for a look at a screen that
    should not have changed, where there is nothing to wait `until`."""
    for _ in range(3):  # work may hand over to the Harness's server and back
        await idle(pilot.app)
        await pilot.pause(0)


def key_event(key: str) -> events.Key:
    """The key event for a key's name (`enter`, `ctrl+o`) or for one character, named as
    Textual's terminal driver names it (`/` is `slash`)."""
    if len(key) > 1:
        return events.Key(key, key_to_character(REPLACED_KEYS.get(key, key)))
    if key.isalnum():
        return events.Key(key, key)
    name = unicodedata.name(key).lower().replace("-", "_").replace(" ", "_")
    return events.Key(KEY_NAME_REPLACEMENTS.get(name, name), key)


async def press(pilot: Pilot[None], *keys: str) -> None:
    """Press each key as a person does: once the screen has put the keyboard somewhere (a dialog
    just pushed focuses its first field a message later), and after the app has taken the last
    one (`idle`). `Pilot.press` without its fiftieth of a second per key, and without its guess
    from the CPU clock."""
    app = pilot.app
    for key in keys:
        await until(pilot, lambda: app.focused is not None)
        app.post_message(key_event(key))
        await idle(pilot.app)
    await pilot.pause(0)


async def type_line(pilot: Pilot[None], text: str) -> None:
    """Type `text` into the editor, a key at a time."""
    await press(pilot, *text)


class Gatekeeper:
    """An extension that asks before every tool call: the `permissions` of the behavior suite."""

    name = "permissions"

    def __init__(self) -> None:
        self.verdicts: list[str | None] = []

    async def pre_tool(self, node: NodeHandle, call: CallDraft) -> str | None:
        verdict = await node.ask(f"run {call.tool}?", Literal["allow", "deny"])
        self.verdicts.append(verdict)
        return None if verdict == "allow" else "the user said no"


def greet(who: str, shout: bool = False) -> str:
    """Greet someone."""
    return f"HELLO {who.upper()}" if shout else f"hello {who}"


def explode() -> str:
    """A command that fails."""
    raise RuntimeError("it blew up")


def count(progress: Progress) -> str:
    """Count aloud."""
    progress("at 0")
    return "counted"


class Greeter:
    """An extension with commands: `/greet WHO [shout]`, `/explode` and `/count`."""

    name = "greeter"
    commands = (greet, explode, count)


class Showy:
    """An extension that shows a line on the cursor at each step."""

    name = "showy"

    async def pre_step(self, cursor: Cursor, subject: Subject) -> None:
        cursor.show("plan mode on")


@dataclass(frozen=True)
class Options:
    size: Annotated[int, "how big"] = 10
    mode: Literal["fast", "slow"] = "fast"
    loud: bool = False

    def __post_init__(self) -> None:
        if self.size < 1:
            raise ValueError(f"a size is at least 1, not {self.size}")


class Tuner:
    """An extension with options: `size`, `mode` and `loud`; `size` below 1 is refused."""

    name = "tuner"
    options = Options


SNAPSHOTS = Path(__file__).parent / "__snapshots__"
UPDATE_SNAPSHOTS = "TAU_UPDATE_SNAPSHOTS"


def _rows(svg: str) -> list[str]:
    """The text of an exported screen, one string per terminal row."""
    found: dict[float, list[tuple[float, str]]] = {}
    for m in re.finditer(r'<text class="[^"]*" x="([\d.]+)" y="([\d.]+)"[^>]*>([^<]*)</text>', svg):
        x, y, text = float(m[1]), float(m[2]), html.unescape(m[3]).replace("\xa0", " ")
        found.setdefault(y, []).append((x, text))
    rows: list[str] = []
    for y in sorted(found):
        line = ""
        for x, text in sorted(found[y]):
            line = line.ljust(round(x / 12.2)) + text
        rows.append(line.rstrip())
    return rows


def check_screen(app: App[None], name: str) -> None:
    """Compare the app's screen with the SVG kept as `__snapshots__/NAME.svg`. With
    `TAU_UPDATE_SNAPSHOTS=1` in the environment the file is written instead (look at it, and at
    `git diff`, before keeping it). A difference is reported as the rows of text that changed; if
    the text is the same, the colours or the layout differ, and the SVGs say where."""
    if app.no_color:
        raise AssertionError(
            "NO_COLOR is set in the environment: Textual then draws without colour, and every "
            "snapshot would differ. Unset it to run the snapshots."
        )
    svg = re.sub(r"\bterminal-\d+-([\w-]+)", r"terminal-\1", app.export_screenshot(title="tau"))
    path = SNAPSHOTS / f"{name}.svg"
    if os.environ.get(UPDATE_SNAPSHOTS):
        path.parent.mkdir(exist_ok=True)
        path.write_text(svg, encoding="utf-8")
        return
    if not path.exists():
        raise AssertionError(f"no snapshot {path}: run once with {UPDATE_SNAPSHOTS}=1")
    kept = path.read_text(encoding="utf-8")
    if kept == svg:
        return
    changed = list(difflib.unified_diff(_rows(kept), _rows(svg), "kept", "now", lineterm="", n=1))
    said = "\n".join(changed[:60]) if changed else "the text is the same: colours or layout differ"
    raise AssertionError(f"{name} differs from {path} ({UPDATE_SNAPSHOTS}=1 rewrites it):\n{said}")
