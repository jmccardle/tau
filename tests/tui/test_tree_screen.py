"""The tree screen (D23 section 6, TUI follow-up 1): the viewed cursor's walk straight down, every
other branch one folded stub, closed cursors dimmed, and the highlight following the viewed
cursor."""

from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeProvider, Gate, Reply
from harness import Harness, scenario
from rich.text import Text
from textual.app import App
from textual.pilot import Pilot
from textual.widgets import Static, Tree
from tuikit import SIZE, key_event, press, rest, running, say, shows, type_line, until

from tau import Part, Progress
from tau.tui import TauApp

SYS = 2  # the system node: the unset root 0, the Config 1, the System 2 (D39)


def rows(app: App[None]) -> list[str]:
    """The rows the tree screen has built, in order: a folded row's content has no widgets."""
    out: list[str] = []
    stack = list(reversed(app.screen.query_one(Tree).root.children))
    while stack:
        node = stack.pop()
        out.append(str(node.label))
        stack.extend(reversed(node.children))
    return out


def highlighted(app: App[None]) -> Any:
    """The row under the highlight: its `node`, its `kind` (`node`, `turn` or `stub`)."""
    node = app.screen.query_one(Tree).cursor_node
    assert node is not None
    assert node.data is not None
    return node.data


def under_highlight(app: App[None]) -> str:
    """The text of the row under the highlight: the screen places it after the rows are laid
    out, a refresh after it draws them."""
    node = app.screen.query_one(Tree).cursor_node
    return "" if node is None else str(node.label)


def title(app: App[None]) -> str:
    return str(app.screen.query_one(".tau-dialog-title", Static).render())


async def send(pilot: Pilot[None], app: TauApp, text: str, shown: str) -> None:
    """Send `text` on the viewed cursor and wait for its step to end with `shown` on the screen:
    a reply of a letter is on the screen before it is sent."""
    before = app.session.views[app.cursor].at
    await type_line(pilot, text)
    await press(pilot, "enter")
    await until(pilot, lambda: at_rest_past(app, before))
    await shows(pilot, app, shown)


def at_rest_past(app: TauApp, before: int) -> bool:
    """Whether the viewed cursor has moved on from `before` and its step has ended."""
    view = app.session.views[app.cursor]
    return view.at != before and not view.busy


async def open_tree(pilot: Pilot[None], app: TauApp) -> None:
    await press(pilot, "ctrl+g")
    await until(pilot, lambda: bool(app.screen.query(Tree)))
    await until(pilot, lambda: app.screen.query_one(Tree).cursor_node is not None)


@scenario
async def test_a_reply_moves_the_highlight_while_the_tree_follows(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first"), say("second")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "first")
        await open_tree(pilot, app)
        await until(pilot, lambda: highlighted(app).node.id == 4)
        assert title(app).endswith("following")
        await h.client.send(h.cursor, "two")
        await until(pilot, lambda: highlighted(app).node.id == 6)
        assert rows(app)[-1].startswith("assistant: second  ◂ [0]")
    await h.close()


@scenario
async def test_moving_by_hand_pauses_following_and_f_resumes(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first"), say("second")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "first")
        await open_tree(pilot, app)
        await until(pilot, lambda: highlighted(app).node.id == 4)
        await press(pilot, "up")
        await until(pilot, lambda: highlighted(app).node.id == 3)
        assert "paused" in title(app)
        await h.client.send(h.cursor, "two")
        await until(pilot, lambda: any(r.startswith("assistant: second") for r in rows(app)))
        assert highlighted(app).node.id == 3, "the highlight stayed where the person put it"
        await press(pilot, "f")
        await until(pilot, lambda: highlighted(app).node.id == 6)
        assert title(app).endswith("following")
    await h.close()


@scenario
async def test_a_second_clients_branch_is_a_stub_with_its_cursor(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first"), say("second")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "first")
        scout = await h.client.open(SYS)
        await h.client.set_label(scout, "scout")
        await h.client.send(scout, "side")
        await until(pilot, lambda: len(h.nodes()) == 7)
        await open_tree(pilot, app)
        await until(pilot, lambda: any("scout" in r for r in rows(app)))
        listed = rows(app)
        assert listed[3] == "├┄ 2 nodes, 1 turn  ◂ 1 scout", "hung off the system node"
        assert listed[4].startswith("user: one")
        assert listed[-1].startswith("assistant: first")
        assert "second" not in "".join(listed), "a folded stub builds none of its rows"
        await press(pilot, "up", "up")
        await until(pilot, lambda: highlighted(app).kind == "stub")
        await press(pilot, "right")
        await until(pilot, lambda: any(r.startswith("assistant: second") for r in rows(app)))
        assert [r for r in rows(app) if r.startswith("user")] == ["user: side  +1", "user: one  +1"]
    await h.close()


@scenario
async def test_v_views_the_cursor_under_the_highlight_and_redraws_its_line_as_the_spine(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first"), say("second")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "first")
        scout = await h.client.open(SYS)
        await h.client.send(scout, "side")
        await until(pilot, lambda: len(h.nodes()) == 7)
        await open_tree(pilot, app)
        await until(pilot, lambda: any(r.startswith("├┄") for r in rows(app)))
        await press(pilot, "v")
        await rest(pilot)
        assert app.cursor == h.cursor, "a folded branch with no highlight on it: nothing happens"
        await press(pilot, "up", "up")
        await until(pilot, lambda: highlighted(app).kind == "stub")
        await press(pilot, "v")
        await until(pilot, lambda: app.cursor == scout)
        await until(pilot, lambda: rows(app)[-1].startswith("assistant: second"))
        await until(pilot, lambda: under_highlight(app).startswith("assistant: second"))
        listed = rows(app)
        assert listed[3].startswith("├┄ 2 nodes, 1 turn  ◂ 0"), "cursor 0's branch is the stub now"
        assert listed[-1] == "assistant: second  ◂ [1]"
        assert title(app).endswith("following")
        before = (await h.view()).at
        await press(pilot, "up", "enter")  # the choice is made on the cursor now viewed
        await until(pilot, lambda: not app.screen.query(Tree))
        await until(pilot, lambda: app.session.views[scout].at != 6)  # the go, after the dismiss
        assert app.session.views[scout].at == 5, "the node above the one the highlight was on"
        assert (await h.view()).at == before
    await h.close()


@scenario
async def test_brackets_jump_between_cursor_marks_and_unfold_what_hides_them(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first"), say("second")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "first")
        scout = await h.client.open(SYS)
        await h.client.send(scout, "side")
        await until(pilot, lambda: len(h.nodes()) == 7)
        await open_tree(pilot, app)
        await until(pilot, lambda: highlighted(app).node.id == 4)
        await press(pilot, "right_square_bracket")
        await until(pilot, lambda: highlighted(app).node.id == 6)
        assert any(r.startswith("assistant: second") for r in rows(app)), "its stub unfolded"
        assert "paused" in title(app)
        await press(pilot, "left_square_bracket")
        await until(pilot, lambda: highlighted(app).node.id == 4)
    await h.close()


@scenario
async def test_a_key_typed_as_the_highlight_is_placed_moves_it_from_the_place(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first"), say("second")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "first")
        scout = await h.client.open(SYS)
        await h.client.send(scout, "side")
        await until(pilot, lambda: len(h.nodes()) == 7)
        await open_tree(pilot, app)
        await until(pilot, lambda: highlighted(app).node.id == 4)
        for key in ("right_square_bracket", "up"):  # in one burst: `]` places the highlight late
            app.post_message(key_event(key))
        await rest(pilot)
        assert highlighted(app).node.id == 5, "up from node 6, where `]` put the highlight"
    await h.close()


@scenario
async def test_enter_on_a_busy_cursor_asks_before_aborting_its_step(tmp_path: Path) -> None:
    gate = Gate()
    h = await Harness.create(
        tmp_path, provider=FakeProvider([Reply([Part.Text("never")], gate=gate)])
    )
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "go")
        await press(pilot, "enter")
        await shows(pilot, app, "working…")
        await open_tree(pilot, app)
        await press(pilot, "up")  # from the user message the step is working on, to the system node
        await until(pilot, lambda: highlighted(app).node.id == SYS)
        await press(pilot, "enter")
        await until(pilot, lambda: bool(app.screen.query("#confirm-yes")))
        await press(pilot, "escape")
        await until(pilot, lambda: not app.screen.query("#confirm-yes"))
        assert (await h.view()).busy, "the answer was no: the step goes on"
        gate.release()
    await h.close()


@scenario
async def test_a_closed_cursor_stays_in_the_tree_dimmed(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "first")
        scout = await h.client.open(SYS)
        await h.client.set_label(scout, "compaction:1")
        await h.client.close_cursor(scout)
        await open_tree(pilot, app)
        await until(pilot, lambda: any("○ 1 compaction:1" in r for r in rows(app)))
        tree = app.screen.query_one(Tree)
        node = next(n for n in tree.root.children if "○" in str(n.label))
        assert str(node.label) == "system: system prompt  ○ 1 compaction:1"
        assert node is not tree.cursor_node
        line = tree.render_label(node, tree.rich_style, tree.rich_style)
        assert isinstance(line, Text)
        dimmed = [s for s in line.spans if getattr(s.style, "dim", False)]
        assert dimmed, "the closed cursor's mark is styled dim"
        assert line.plain[dimmed[-1].start :].strip().startswith("○ 1")
    await h.close()


@scenario
async def test_the_detail_pane_says_how_long_the_viewed_walk_is(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("x" * 400)]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "xxxx")
        await open_tree(pilot, app)
        await until(pilot, lambda: highlighted(app).node.id == 4)
        detail = app.screen.query_one("#tree-detail-text", Static)
        await until(pilot, lambda: "a walk of 5 nodes" in str(detail.render()))
        assert "≤454 tokens" in str(detail.render()), (
            "no reply has reported, so the bytes: 19 + 19 + 416, each with its 16 for the node"
        )


@scenario
async def test_a_branch_made_by_editing_is_a_stub_and_older_turns_stay_folded(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("a"), say("b"), say("c")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "a")
        await send(pilot, app, "two", "b")
        await press(pilot, "ctrl+z")
        await until(pilot, lambda: app.draft == "two")
        await send(pilot, app, "three", "c")
        await open_tree(pilot, app)
        await until(pilot, lambda: highlighted(app).node.id == 8)
        listed = rows(app)
        assert "├┄ 2 nodes, 1 turn" in listed, "the turn that was edited away hangs as a stub"
        assert "user: one  +1" in listed
        assert "assistant: a" not in listed, "a folded turn is not built"
        assert [r for r in listed if r.startswith("assistant")] == ["assistant: c  ◂ [0]"]
    await h.close()


@scenario
async def test_a_folded_turn_lists_the_cursors_inside_it_and_v_works_on_it(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first"), say("second")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "first")
        scout = await h.client.open(4)  # at the answer, inside the first turn
        await send(pilot, app, "two", "second")
        await open_tree(pilot, app)
        await until(pilot, lambda: any("assistant: first  ◂ 1" in r for r in rows(app)))
        assert "user: one  +1" in rows(app), "an open turn shows only what is at its own node"
        await press(
            pilot, "home", "down", "down", "down", "left"
        )  # onto the first turn, and fold it
        await until(pilot, lambda: "user: one  +1  ◂ 1" in rows(app))
        await press(pilot, "v")
        await until(pilot, lambda: app.cursor == scout)
    await h.close()


@scenario
async def test_the_line_of_a_stub_goes_through_a_cursor_else_the_longest(tmp_path: Path) -> None:
    replies = [say(f"r{i}") for i in range(1, 6)]
    h = await Harness.create(tmp_path, provider=FakeProvider(replies))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "main", "r1")  # cursor 0: nodes 3 and 4
        short = await h.client.open(SYS)  # a branch of the system node: x, then y or z
        await h.client.send(short, "x")
        await until(pilot, lambda: len(h.nodes()) == 7)
        longer = await h.client.open(6)  # where x was answered: z, w, a longer line
        await h.client.send(longer, "z")
        await until(pilot, lambda: len(h.nodes()) == 9)
        await h.client.send(longer, "w")
        await until(pilot, lambda: len(h.nodes()) == 11)
        await h.client.go_to(short, 6)
        await h.client.send(short, "y")  # r5: the shorter line, with cursor `short` on it
        await until(pilot, lambda: len(h.nodes()) == 13)
        await open_tree(pilot, app)
        await press(pilot, "up", "up")
        await until(pilot, lambda: highlighted(app).kind == "stub")
        await press(pilot, "right")

        def turns() -> list[str]:
            return [r for r in rows(app) if r.startswith(("user", "├┄"))]

        await until(pilot, lambda: len(turns()) > 2)
        line = [r.split("  ")[0] for r in turns()[1:]]
        assert line == ["user: x", "├┄ 4 nodes, 2 turns", "user: y", "user: main"], (
            "the line goes through y, where cursor 1 is; the longer line of z and w is the stub"
        )
        await h.client.close_cursor(short)
        await h.client.close_cursor(longer)
        await until(pilot, lambda: not any("◂ 1" in r or "◂ 2" in r for r in rows(app)))
        await until(pilot, lambda: "user: z" in "".join(rows(app)))
        line = [r.split("  ")[0] for r in turns()[1:]]
        assert line == ["user: x", "├┄ 2 nodes, 1 turn", "user: z", "user: w", "user: main"], (
            "with no open cursor below, the longest line goes straight"
        )
    await h.close()


@scenario
async def test_the_highlight_stays_on_an_unfolded_stub_and_a_jump_survives_a_redraw(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("a"), say("b"), say("c")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "a")
        scout = await h.client.open(SYS)
        await h.client.send(scout, "side")
        await until(pilot, lambda: len(h.nodes()) == 7)
        await open_tree(pilot, app)
        await press(pilot, "up", "up")
        await until(pilot, lambda: highlighted(app).kind == "stub")
        await press(pilot, "right")
        await until(pilot, lambda: any(r.startswith("assistant: b") for r in rows(app)))
        await h.client.send(h.cursor, "two")  # a redraw, paused
        await until(pilot, lambda: any(r.startswith("assistant: c") for r in rows(app)))
        assert highlighted(app).kind == "stub", "not moved to the stub's first child"
        await press(pilot, "right_square_bracket")
        await h.client.set_label(h.cursor, "main")  # a redraw straight after the jump
        await until(pilot, lambda: any("main" in r for r in rows(app)))
        await rest(pilot)
        assert highlighted(app).node.id == (await h.view(scout)).at, "the jump was not undone"
    await h.close()


@scenario
async def test_when_the_viewed_cursor_closes_the_tree_follows_the_apps(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "first")
        scout = await h.client.open(SYS)
        await h.set_auto(False, scout)
        await shows(pilot, app, "[0] 1 ")
        await press(pilot, "alt+right")
        await shows(pilot, app, " 0 [1]")
        await open_tree(pilot, app)
        await until(pilot, lambda: highlighted(app).node.id == SYS)
        await h.client.close_cursor(scout)
        await until(pilot, lambda: app.cursor == h.cursor)
        await until(pilot, lambda: highlighted(app).node.id == 4)
        assert title(app).endswith("following")
        await press(pilot, "up", "enter")  # goes to the user message, on cursor 0
        await until(pilot, lambda: not app.screen.query(Tree))
        await until(pilot, lambda: app.session.views[h.cursor].at == 3)  # the go, after the dismiss
        assert (await h.view()).at == 3
    await h.close()


async def flood(progress: Progress) -> str:
    """Say a lot at once: a client that reads two events behind is cut off. A coroutine, so that
    it runs on the loop and says all of it before the client's reader gets a turn (a sync command
    runs in a worker thread, and a reader that is quick or a thread that is slow, as on a loaded
    runner, would keep up and never be cut off)."""
    for i in range(20):
        progress(f"line {i}")
    return "flooded"


class Floody:
    name = "floody"
    commands = (flood,)


@pytest.mark.wire
@scenario
async def test_after_a_reconnect_the_tree_reads_the_new_session_view(tmp_path: Path) -> None:
    h = await Harness.create(
        tmp_path, provider=FakeProvider([say("first"), say("second")]), extensions=[Floody()]
    )
    slow = await h.connect("me:tui", buffer=2)
    app = TauApp(
        slow,
        h.cursor,
        welcome=None,
        home=tmp_path / "home",
        cwd=tmp_path,
        reconnect=lambda: h.connect("me:tui"),
    )
    async with app.run_test(size=SIZE) as pilot:
        await shows(pilot, app, "idle")
        await send(pilot, app, "one", "first")
        await open_tree(pilot, app)
        await until(pilot, lambda: highlighted(app).node.id == 4)
        with suppress(ConnectionError):  # the flood is the app's own client's, and cuts it off
            await app.client.run(h.cursor, "flood", {})
        await until(pilot, lambda: app.client is not slow)
        await h.client.send(h.cursor, "two")
        await until(pilot, lambda: any(r.startswith("assistant: second") for r in rows(app)))
        await until(pilot, lambda: highlighted(app).node.id == 6)
    await h.close()


@scenario
async def test_an_only_child_below_the_viewed_node_is_a_stub(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("a"), say("b")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "a")
        await send(pilot, app, "two", "b")
        await h.client.go_to(h.cursor, 4)
        await until(pilot, lambda: app.session.views[h.cursor].at == 4)
        await open_tree(pilot, app)
        assert any(row.startswith("├┄") for row in rows(app)), rows(app)
    await h.close()


@scenario
async def test_another_clients_branch_from_the_viewed_node_shows_and_is_reached(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("a"), say("b")]))
    async with running(h, tmp_path) as (app, pilot):
        await send(pilot, app, "one", "a")
        other = await h.client.open(4)
        await h.client.set_label(other, "scout")
        await h.client.send(other, "side")
        await until(pilot, lambda: len(h.nodes()) == 7)
        await open_tree(pilot, app)
        assert any("scout" in row for row in rows(app)), rows(app)
        await press(pilot, "]")
        await until(pilot, lambda: "scout" in str(app.screen.query_one(Tree).cursor_node.label))  # type: ignore[union-attr]
    await h.close()
