"""The render window (D23 section 7): a long walk draws its last turns, and the reader slides the
window along the walk by scrolling against an edge. Presentation only: the walk, the session and
what a send does are the same."""

from pathlib import Path

from fakes import FakeProvider
from harness import Harness, scenario
from textual.pilot import Pilot
from tuikit import press, running, say, shows, type_line, until

from tau import Body
from tau.tui import TauApp


async def long_walk(tmp_path: Path, turns: int) -> Harness:
    h = await Harness.create(
        tmp_path, provider=FakeProvider([say(f"re {i}") for i in range(1, turns + 2)])
    )
    for i in range(1, turns + 1):
        await h.send(f"turn {i}")
        await h.settle()
    return h


def drawn(text: str, turn: int) -> bool:
    return f"] turn {turn}\n" in text + "\n"


async def slide_back(pilot: Pilot[None], app: TauApp, turn: int) -> None:
    """Ctrl+Up three times from the tail: a page up, then at the top the window slides back one
    turn, then a page up in the slid window. The slide is a task of its own, and it ends with the
    window scrolled to where the reader was looking: a press before that scroll lands finds the
    window still at its top and slides again, so each press waits for what the last one did."""
    chat = app.query_one("#chat-display")
    await press(pilot, "ctrl+up")
    await until(pilot, lambda: chat.scroll_y == 0)
    await press(pilot, "ctrl+up")
    await until(pilot, lambda: drawn(app.screen_text(), turn) and chat.scroll_y > 0)
    await press(pilot, "ctrl+up")
    await until(pilot, lambda: chat.scroll_y == 0)


@scenario
async def test_a_long_walk_draws_its_last_four_turns_and_slides_back_and_forward_unchanged(
    tmp_path: Path,
) -> None:
    h = await long_walk(tmp_path, 7)
    before = h.nodes()
    async with running(h, tmp_path) as (app, pilot):
        # a long walk draws its last four turns and counts the rest
        text = app.screen_text()
        assert [drawn(text, t) for t in range(1, 8)] == [False] * 3 + [True] * 4
        assert "⋯ 9 earlier nodes" in text
        assert "turn 1" in text.splitlines()[0], "the header's title is the walk's first message"
        assert "⋯" not in text.split("] turn 7")[1], "nothing is hidden below"
        # scrolling against the top slides the window back one turn
        await slide_back(pilot, app, 3)
        text = app.screen_text()
        assert [drawn(text, t) for t in range(1, 8)] == [
            False,
            False,
            True,
            True,
            True,
            True,
            False,
        ]
        assert "⋯ 7 earlier nodes" in text
        assert "⋯ 2 later nodes" in text
        await press(pilot, "ctrl+down")  # at the bottom of the page the window slides forward
        await press(pilot, "ctrl+down")
        await press(pilot, "ctrl+down")
        await until(pilot, lambda: drawn(app.screen_text(), 7))
        assert "later nodes" not in app.screen_text()
        assert h.nodes() == before, "the walk is unchanged by sliding"
        # a message sent while slid back brings the window to the tail
        await slide_back(pilot, app, 3)
        await type_line(pilot, "and now")
        await press(pilot, "enter")
        await shows(pilot, app, "[User] and now")
        await shows(pilot, app, "[Assistant] re 8")
        text = app.screen_text()
        assert "later nodes" not in text
        assert not drawn(text, 3), "the window is the last four turns again"
    await h.close()


@scenario
async def test_the_window_trims_its_head_as_turns_arrive(tmp_path: Path) -> None:
    h = await long_walk(tmp_path, 4)
    async with running(h, tmp_path) as (app, pilot):
        assert drawn(app.screen_text(), 1), "a short walk draws whole"
        assert "earlier" not in app.screen_text()
        await type_line(pilot, "turn 5")
        await press(pilot, "enter")
        await shows(pilot, app, "[Assistant] re 5")
        await until(pilot, lambda: "⋯ 5 earlier nodes" in app.screen_text())
        text = app.screen_text()
        assert not drawn(text, 1)
        assert drawn(text, 2)
        assert drawn(text, 5)
        users = [n.body.text for n in h.nodes() if isinstance(n.body, Body.User)]
        assert users == [f"turn {i}" for i in range(1, 6)], "nothing left the session"
    await h.close()
