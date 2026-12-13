"""Several cursors under one app: the cursor bar, switching the viewed cursor, labels, editing the
last message, and taking back a pending line (D23 sections 2 and 10, 8C-2)."""

from pathlib import Path

import pytest
from fakes import FakeProvider, FakeTool, Gate, Reply
from harness import Harness, scenario
from textual.app import App
from textual.pilot import Pilot
from textual.widgets import Tree
from tuikit import Gatekeeper, answer, click, press, rest, running, say, shows, type_line, until

from tau import Attachments, Author, Body, ItemData, Part, Stop, TextDelta

SYS = 2  # the system node: the unset root 0, the Config 1, the System 2 (D39)


def users(h: Harness) -> list[tuple[int | None, str, Author]]:
    return [(n.parent, n.body.text, n.by) for n in h.nodes() if isinstance(n.body, Body.User)]


async def tree_up(pilot: Pilot[None], app: App[None]) -> None:
    """Wait for the tree screen with its rows built: the highlight is on one."""
    await until(pilot, lambda: bool(app.screen.query(Tree)))
    await until(pilot, lambda: app.screen.query_one(Tree).cursor_node is not None)


@scenario
async def test_the_cursor_bar_shows_the_cursors_and_alt_arrows_and_ctrl_z_say_when_they_cannot(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([]))
    async with running(h, tmp_path) as (app, pilot):
        # a single cursor has nowhere to go
        await press(pilot, "alt+right")
        await until(pilot, lambda: "there is only one cursor" in app.toasts)
        assert app.cursor == h.cursor
        # Ctrl+Z with no message says so
        await press(pilot, "ctrl+z")
        await until(pilot, lambda: "there is no message to edit" in app.toasts)
        assert app.draft == ""
        # closing the viewed cursor moves the view to another
        scout = await h.client.open(SYS)
        await h.set_auto(False, scout)
        await shows(pilot, app, "[0] 1 ")
        await press(pilot, "alt+right")
        await shows(pilot, app, " 0 [1]")
        await h.client.close_cursor(scout)
        await until(pilot, lambda: app.cursor == h.cursor)
        assert any("was closed" in t for t in app.toasts)
        # the cursor bar appears with a second cursor, and shows labels
        await until(pilot, lambda: "[0]" not in app.screen_text())  # one cursor needs no tabs
        other = await h.client.open(SYS)
        await h.set_auto(False, other)
        await shows(pilot, app, f"[0] {other} ")
        await h.client.set_label(other, "scout")
        await shows(pilot, app, f"[0] {other} scout ")
        await h.client.set_label(h.cursor, "main")
        await shows(pilot, app, f"[0 main] {other} scout ")
        await h.client.close_cursor(other)
        await until(pilot, lambda: "scout" not in app.screen_text())  # a closed cursor has no tab
    await h.close()


@scenario
async def test_alt_arrows_view_the_next_cursor_and_its_walk(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first"), say("second")]))
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "one")
        await press(pilot, "enter")
        await shows(pilot, app, "first")
        scout = await h.client.open(SYS)
        await h.set_auto(False, scout)
        await shows(pilot, app, "[0] 1 ")
        await press(pilot, "alt+right")
        await shows(pilot, app, " 0 [1]")
        assert "[User] one" not in app.screen_text(), "cursor 1 is at the system prompt"
        assert app.cursor == scout
        await type_line(pilot, "two")
        await press(pilot, "enter")
        await shows(pilot, app, "second")
        assert [(p, t) for p, t, _ in users(h)] == [(SYS, "one"), (SYS, "two")]
        await press(pilot, "alt+left")
        await shows(pilot, app, "[User] one")
        assert app.cursor == h.cursor
        assert "second" not in app.screen_text()
    await h.close()


@pytest.mark.wire
@scenario
async def test_switching_watches_the_new_cursor_and_its_sample_in_flight(tmp_path: Path) -> None:
    gate = Gate()
    reply = Reply(
        [TextDelta("par"), TextDelta("tial"), Part.Text("partial")], gate=gate, gate_after=2
    )
    h = await Harness.create(tmp_path, provider=FakeProvider([reply]))
    async with running(h, tmp_path) as (app, pilot):
        scout = await h.client.open(SYS)
        await h.client.send(scout, "go")
        await shows(pilot, app, "1 …")
        assert "[Assistant, live]" not in app.screen_text(), "an unwatched cursor streams nothing"
        await press(pilot, "alt+right")
        await shows(pilot, app, "[Assistant, live] partial")
        await press(pilot, "alt+left")
        await shows(pilot, app, " 1 …")
        assert "[Assistant, live]" not in app.screen_text()
        gate.release()
        await press(pilot, "alt+right")
        await shows(pilot, app, "[Assistant] partial")
        assert "[Assistant, live]" not in app.screen_text()
    await h.close()


@scenario
async def test_a_question_on_another_cursor_shows_when_that_cursor_is_viewed(
    tmp_path: Path,
) -> None:
    gate = Gatekeeper()
    script = [Reply([Part.Call("a", "ta", "{}")], Stop.Tools), say("done")]
    h = await Harness.create(
        tmp_path, provider=FakeProvider(script), tools=[FakeTool("ta", "ran")], extensions=[gate]
    )
    async with running(h, tmp_path) as (app, pilot):
        scout = await h.client.open(SYS)
        await h.client.send(scout, "go")
        await shows(pilot, app, "1 …?")  # its tab marks a working cursor with an open question
        assert "run ta?" not in app.screen_text(), "its question shows when it is viewed"
        await press(pilot, "alt+right")
        await shows(pilot, app, "run ta?")
        await answer(pilot, app)  # the switch draws that cursor's walk again
        await shows(pilot, app, "done")
        assert gate.verdicts == ["allow"]
        await press(pilot, "alt+left")
        await shows(pilot, app, "[0] 1")  # the switch back has drawn its cursor bar, its last step
        assert "run ta?" not in app.screen_text()
    await h.close()


# Ctrl+Z: edit the last message


@scenario
async def test_ctrl_z_undoes_typing_and_on_an_empty_editor_goes_before_the_last_message(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first"), say("second")]))
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "one")
        await press(pilot, "enter")
        await shows(pilot, app, "first")
        # on a half-typed line, Ctrl+Z is the editor's undo
        at = (await h.view()).at
        await type_line(pilot, "half typed")
        await rest(pilot)
        await press(pilot, "ctrl+z")
        await until(pilot, lambda: app.draft != "half typed")
        assert (await h.view()).at == at, "undo is the editor's: the cursor stayed"
        await press(pilot, "ctrl+c")  # empty the editor
        await until(pilot, lambda: app.draft == "")
        # on an empty editor it goes before the last message and puts its text in the editor
        await press(pilot, "ctrl+z")
        await until(pilot, lambda: app.draft == "one")
        await until(pilot, lambda: "[User] one" not in app.screen_text())
        assert "first" not in app.screen_text()
        assert (await h.view()).at == SYS
        await type_line(pilot, " again")
        await press(pilot, "enter")
        await shows(pilot, app, "second")
        assert [(p, t) for p, t, _ in users(h)] == [(SYS, "one"), (SYS, "one again")], (
            "the old turn stays in the tree as a branch"
        )
    await h.close()


@scenario
async def test_ctrl_z_puts_back_what_was_typed_so_resending_attaches_each_file_once(
    tmp_path: Path,
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.txt").write_text("alpha", encoding="utf-8")
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([say("first"), say("second")]),
        extensions=[Attachments(work)],
    )
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "explain @a.txt")
        await press(pilot, "enter")
        await shows(pilot, app, "first")
        assert "[User] explain @a.txt" in app.screen_text(), "the transcript shows the line"
        assert "<attachment" not in app.screen_text(), "not the files a hook inlined"
        await press(pilot, "ctrl+z")
        await until(pilot, lambda: app.draft == "explain @a.txt")
        await press(pilot, "enter")
        await shows(pilot, app, "second")
        sent = [text for _, text, _ in users(h)]
        assert [t.count("<attachment") for t in sent] == [1, 1]
    await h.close()


@scenario
async def test_ctrl_z_on_a_busy_cursor_asks_before_aborting(tmp_path: Path) -> None:
    gate = Gate()
    h = await Harness.create(
        tmp_path, provider=FakeProvider([Reply([Part.Text("slow")], gate=gate)])
    )
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "go")
        await press(pilot, "enter")
        await shows(pilot, app, "working…")
        await press(pilot, "ctrl+z")
        await until(pilot, lambda: bool(app.screen.query("#confirm-dialog")))
        await click(pilot, "#confirm-no")
        await until(pilot, lambda: not app.screen.query("#confirm-dialog"))
        assert (await h.view()).busy, "No leaves the step running"
        assert app.draft == ""
        await press(pilot, "ctrl+z")
        await until(pilot, lambda: bool(app.screen.query("#confirm-dialog")))
        await click(pilot, "#confirm-yes")
        await until(pilot, lambda: app.draft == "go")
        # The abort cancels the sample as a task: the step has ended a pass of the loop later.
        await until(pilot, lambda: not h.session.cursor(h.cursor).busy)
        assert (await h.view()).at == SYS
    await h.close()


# Taking a pending line back


@scenario
async def test_up_takes_back_a_pending_line_but_not_one_the_cursor_took(tmp_path: Path) -> None:
    gate = Gate()
    script = [Reply([Part.Text("one")], gate=gate), say("two")]
    h = await Harness.create(tmp_path, provider=FakeProvider(script))
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "go")
        await press(pilot, "enter")
        await shows(pilot, app, "working…")
        # Up on an empty editor takes back the pending line
        await type_line(pilot, "wait, no")
        await press(pilot, "enter")
        await shows(pilot, app, "> wait, no")
        await press(pilot, "up")
        await until(pilot, lambda: app.draft == "wait, no")
        await until(pilot, lambda: "> wait, no" not in app.screen_text())
        assert (await h.view()).items == ()
        # a line the cursor took is not taken back: the same line, sent again
        await press(pilot, "enter")
        await shows(pilot, app, "> wait, no")
        gate.release()  # the step ends and takes the line
        await shows(pilot, app, "[Assistant] one")
        await shows(pilot, app, "[User] wait, no")
        await press(pilot, "up")
        await until(pilot, lambda: app.draft == "wait, no")  # the history again, no reclaim
        assert [t for _, t, _ in users(h)] == ["go", "wait, no"], (
            "the line taken back was not sent then (else it would be here twice); the line the "
            "step took stays"
        )
    await h.close()


@pytest.mark.wire
@scenario
async def test_up_does_not_take_back_another_clients_line(tmp_path: Path) -> None:
    gate = Gate()
    h = await Harness.create(
        tmp_path, provider=FakeProvider([Reply([Part.Text("one")], gate=gate), say("two")])
    )
    other = await h.connect("me:other")
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "go")
        await press(pilot, "enter")
        await shows(pilot, app, "working…")
        await other.input(h.cursor, "theirs")
        await shows(pilot, app, "[me:other] theirs")
        await press(pilot, "up")
        await until(pilot, lambda: app.draft == "go")  # the history, not their line
        assert [
            i.data.text for i in (await h.view()).items if isinstance(i.data, ItemData.Input)
        ] == ["theirs"]
        gate.release()
    await other.close()
    await h.close()


# The tree screen


def tree_rows(app: App[None]) -> list[str]:
    """The tree screen's rows as text, in order (a folded branch's rows are listed too)."""
    rows: list[str] = []
    stack = list(reversed(app.screen.query_one(Tree).root.children))
    while stack:
        node = stack.pop()
        rows.append(str(node.label))
        stack.extend(reversed(node.children))
    return rows


@scenario
async def test_the_tree_screen_marks_the_cursor_and_o_opens_a_cursor_at_a_node(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first")]))
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "one")
        await press(pilot, "enter")
        await shows(pilot, app, "first")
        at = (await h.view()).at
        await press(pilot, "ctrl+g")
        await tree_up(pilot, app)
        # Ctrl+Z does nothing behind the tree
        await press(pilot, "ctrl+z")
        await rest(pilot)
        assert app.screen.query(Tree), "the tree is still up"
        assert (await h.view()).at == at
        assert app.draft == ""
        await press(pilot, "escape")
        await until(pilot, lambda: not app.screen.query(Tree))
        # Ctrl+G shows the nodes with the cursor marked, and leaving moves nothing
        await h.client.set_label(h.cursor, "main")
        await shows(pilot, app, "[0 main]")
        await press(pilot, "ctrl+g")
        await tree_up(pilot, app)
        rows = tree_rows(app)
        assert rows[0].startswith("config:")
        assert any(r.startswith("system:") for r in rows)
        assert any(r.startswith("user: one") for r in rows)
        assert rows[-1] == "assistant: first  ◂ [0] main", "the viewed cursor's mark and label"
        await press(pilot, "escape")
        await until(pilot, lambda: not app.screen.query(Tree))
        assert (await h.view()).at == len(h.nodes()) - 1, "leaving moved nothing"
        # o opens a cursor at the node under the highlight
        await press(pilot, "ctrl+g")
        await tree_up(pilot, app)
        await press(pilot, "up")  # the node before the cursor's: the user message
        await pilot.pause()
        await press(pilot, "o")
        await shows(pilot, app, "[0 main] 1 ")
        views = [e for e in h.heard if getattr(e, "cursor", None) == 1]
        assert views, "the session has a second cursor"
        assert (await h.view(1)).at == SYS + 1, "at the user message"
        assert app.cursor == h.cursor, "opening does not move the view"
    await h.close()


@scenario
async def test_l_in_the_tree_labels_the_viewed_cursor(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([]))
    async with running(h, tmp_path) as (app, pilot):
        await press(pilot, "ctrl+g")
        await tree_up(pilot, app)
        await press(pilot, "l")
        await until(pilot, lambda: bool(app.screen.query("#text-dialog")))
        await type_line(pilot, "mine")
        await press(pilot, "enter")
        await shows(pilot, app, "[0 mine]")
        assert [name for name, _ in h.session.labels()] == ["mine"]
    await h.close()


@scenario
async def test_enter_in_the_tree_goes_to_the_highlighted_node(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("first"), say("second")]))
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "one")
        await press(pilot, "enter")
        await shows(pilot, app, "first")
        await press(pilot, "ctrl+g")
        await tree_up(pilot, app)
        rows = tree_rows(app)
        for _ in range(len(rows) - 1 - rows.index(next(r for r in rows if r.startswith("system")))):
            await press(pilot, "up")
        await rest(pilot)
        await press(pilot, "enter")
        await until(pilot, lambda: not app.screen.query(Tree))
        await until(pilot, lambda: "[User] one" not in app.screen_text())
        assert (await h.view()).at == SYS
        await type_line(pilot, "two")
        await press(pilot, "enter")
        await shows(pilot, app, "second")
        assert [(p, t) for p, t, _ in users(h)] == [(SYS, "one"), (SYS, "two")]
    await h.close()


# Moves that wait on a dialog hold on to the cursor they began on


@scenario
async def test_ctrl_n_on_a_busy_cursor_asks_before_leaving(tmp_path: Path) -> None:
    gate = Gate()
    h = await Harness.create(
        tmp_path, provider=FakeProvider([Reply([Part.Text("slow")], gate=gate)])
    )
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "go")
        await press(pilot, "enter")
        await shows(pilot, app, "working…")
        await press(pilot, "ctrl+n")
        await until(pilot, lambda: bool(app.screen.query("#confirm-dialog")))
        await click(pilot, "#confirm-no")
        await until(pilot, lambda: not app.screen.query("#confirm-dialog"))
        assert app.is_running
        assert app.switch is None
        await press(pilot, "ctrl+n")
        await until(pilot, lambda: bool(app.screen.query("#confirm-dialog")))
        await click(pilot, "#confirm-yes")
        await until(pilot, lambda: not app.is_running)
        assert app.switch is not None
    await h.close()


@pytest.mark.wire
@scenario
async def test_a_line_that_met_a_lost_connection_may_have_been_delivered(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([]))
    async with running(h, tmp_path) as (app, pilot):
        await app.client.close()
        await type_line(pilot, "did this arrive")
        await press(pilot, "enter")
        await until(pilot, lambda: any("may have reached the session" in t for t in app.toasts))
        assert app.draft == "did this arrive", "kept, so nothing typed is lost"
    await h.close()
