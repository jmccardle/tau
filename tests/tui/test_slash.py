"""`/` commands: the popup, Tab, the form for missing arguments, results and refusals (D23)."""

import os
import sys
from pathlib import Path

from fakes import FakeProvider
from harness import Harness, scenario
from textual import events
from textual.pilot import Pilot
from textual.widgets import Input
from tuikit import (
    Greeter,
    click,
    key_event,
    opened,
    press,
    rest,
    running,
    say,
    shows,
    type_line,
    until,
)
from world import World, loaded

from tau import Body, Skills
from tau.tui import TauApp


async def harness(tmp_path: Path) -> Harness:
    return await Harness.create(
        tmp_path, provider=FakeProvider([say("ok")]), extensions=[Greeter()]
    )


async def clear(pilot: Pilot[None], app: TauApp) -> None:
    """Empty the editor (Ctrl+C on a draft), to start the next case from nothing."""
    await press(pilot, "ctrl+c")
    await until(pilot, lambda: app.draft == "")


@scenario
async def test_the_popup_lists_narrows_completes_and_cycles_the_commands(tmp_path: Path) -> None:
    h = await harness(tmp_path)
    async with running(h, tmp_path) as (app, pilot):
        # `/` lists the commands, and a prefix narrows them
        await press(pilot, "slash")
        await shows(pilot, app, "/greet  Greet someone.")
        assert "/explode  A command that fails." in app.screen_text()
        await press(pilot, "g")
        await until(pilot, lambda: "/explode" not in app.screen_text())
        assert "/greet" in app.screen_text()
        await clear(pilot, app)
        # a slash word that is no command says it goes to the model
        await type_line(pilot, "/nope")
        await shows(pilot, app, "/nope is not a command: this line goes to the model as text")
        await clear(pilot, app)
        # Tab completes a command name
        await type_line(pilot, "/gr")
        await press(pilot, "tab")
        await until(pilot, lambda: app.draft == "/greet ")
        await clear(pilot, app)
        # Tab cycles through the candidates
        await type_line(pilot, "/")
        await press(pilot, "tab")
        await until(pilot, lambda: app.draft.startswith("/"))
        first = app.draft
        await press(pilot, "tab")
        await until(pilot, lambda: app.draft != first)
        assert "▸" in app.screen_text()
    await h.close()


@scenario
async def test_a_line_runs_its_command_or_is_refused_or_is_sent_as_text(tmp_path: Path) -> None:
    h = await harness(tmp_path)
    async with running(h, tmp_path) as (app, pilot):
        # an unknown qualified command is an error and stays in the editor
        await type_line(pilot, "/skills:nope")
        await shows(pilot, app, "/skills:nope is not a command")
        assert "goes to the model" not in app.screen_text()
        await press(pilot, "enter")
        await until(pilot, lambda: "no command /skills:nope" in app.toasts)
        await until(pilot, lambda: app.draft == "/skills:nope")
        assert [b for b in h.bodies() if isinstance(b, Body.User)] == []
        await clear(pilot, app)
        # a command with its arguments runs, and its result is a toast
        await type_line(pilot, "/greet world")
        await press(pilot, "enter")
        await until(pilot, lambda: "/greet: hello world" in app.toasts)
        assert app.draft == ""
        assert not [n for n in h.nodes() if isinstance(n.body, Body.User)], "nothing is sent"
        # a failing command is an error toast
        await type_line(pilot, "/explode")
        await press(pilot, "enter")
        await until(pilot, lambda: any("it blew up" in t for t in app.toasts))
        await until(pilot, lambda: app.draft == "/explode")  # a line not taken goes back
        await clear(pilot, app)
        # an unknown command is sent as text
        await type_line(pilot, "/nope at all")
        await press(pilot, "enter")
        await shows(pilot, app, "[User] /nope at all")
        assert "no command /nope: sent as text" in app.toasts
    await h.close()


@scenario
async def test_a_command_missing_an_argument_opens_a_form_that_refuses_empty_and_reads_a_switch(
    tmp_path: Path,
) -> None:
    h = await harness(tmp_path)
    async with running(h, tmp_path) as (app, pilot):
        # the form refuses an empty required field, and cancel runs nothing
        await type_line(pilot, "/greet")
        await press(pilot, "enter")
        await opened(pilot, "#form-dialog")
        await click(pilot, "#form-run")
        await until(
            pilot,
            lambda: any(
                "a value is needed" in str(w.render()) for w in app.screen.query(".form-error")
            ),
        )
        assert app.screen.query("#form-dialog"), "the form stays"
        await press(pilot, "escape")
        await until(pilot, lambda: not app.screen.query("#form-dialog"))
        assert app.toasts == []
        await until(pilot, lambda: app.draft == "/greet")  # the cancelled line, to run again
        # a command missing an argument opens the form, and its field is the argument
        await press(pilot, "enter")
        await opened(pilot, "#form-dialog")
        await type_line(pilot, "ada")
        await click(pilot, "#form-run")
        await until(pilot, lambda: "/greet: hello ada" in app.toasts)
        assert not app.screen.query("#form-dialog")
        # the form reads a switch
        await type_line(pilot, "/greet who=ada")
        await press(pilot, "enter")
        await until(pilot, lambda: app.toasts.count("/greet: hello ada") == 2)
        await type_line(pilot, "/greet")
        await press(pilot, "enter")
        await opened(pilot, "#form-dialog")
        await type_line(pilot, "bob")
        await click(pilot, "#form-shout Switch")
        await click(pilot, "#form-run")
        await until(pilot, lambda: "/greet: HELLO BOB" in app.toasts)
    await h.close()


@scenario
async def test_what_is_typed_as_the_form_opens_goes_to_the_form(tmp_path: Path) -> None:
    """Each case is one burst, as a terminal delivers keys typed ahead of the form."""
    h = await harness(tmp_path)
    async with running(h, tmp_path) as (app, pilot):
        # an escape typed as the form opens cancels it
        await type_line(pilot, "/greet")
        for key in ("enter", "b", "escape"):
            app.post_message(key_event(key))
        await until(pilot, lambda: bool(app.draft))  # the cancelled line is back in the editor
        await rest(pilot)
        assert app.draft == "/greet"
        assert not app.screen.query("#form-dialog")
        assert app.toasts == []
        # keys typed as the form opens are its fields
        for key in ("enter", "b", "o", "b"):
            app.post_message(key_event(key))
        await opened(pilot, "#form-dialog")
        await rest(pilot)
        assert app.screen.query_one("#form-who Input", Input).value == "bob"
        assert app.draft == "", "nothing went to the editor"
        await click(pilot, "#form-run")
        await until(pilot, lambda: "/greet: hello bob" in app.toasts)
        # a paste among the keys typed as the form opens keeps its place
        await type_line(pilot, "/greet")
        burst: list[events.Event] = [key_event(k) for k in ("enter", "a", "d")]
        burst += [events.Paste("a lo"), key_event("v"), key_event("e")]
        for event in burst:  # keys, a bracketed paste, keys
            app.post_message(event)
        await opened(pilot, "#form-dialog")
        await rest(pilot)
        assert app.screen.query_one("#form-who Input", Input).value == "ada love"
        assert app.draft == "", "nothing went to the editor"
    await h.close()


@scenario
async def test_a_name_two_extensions_share_is_refused_and_keys_typed_after_follow_it(
    tmp_path: Path,
) -> None:
    class Twin:
        name = "twin"
        commands = (tuikit_greet,)

    def refusals() -> int:
        return sum("is two commands" in t for t in app.toasts)

    h = await Harness.create(tmp_path, provider=FakeProvider([]), extensions=[Greeter(), Twin()])
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "/greet ada")
        await press(pilot, "enter")
        await until(pilot, lambda: refusals() == 1)
        assert app.draft == "/greet ada", "the refused line stays to be edited"
        assert not [n for n in h.nodes() if isinstance(n.body, Body.User)], "nothing is sent"
        await clear(pilot, app)
        # keys typed after a line that is refused follow it
        await type_line(pilot, "/greet")
        for key in ("enter", " ", "a", "d", "a"):  # in one burst, for the form that never opens
            app.post_message(key_event(key))
        await until(pilot, lambda: refusals() == 2)
        await rest(pilot)
        assert app.draft == "/greet ada", "the line back in the editor, then what was typed after"
    await h.close()


from tuikit import greet as tuikit_greet  # noqa: E402


@scenario
async def test_tab_on_an_at_word_quotes_spaces_and_offers_no_link_to_nothing_or_fifo(
    tmp_path: Path,
) -> None:
    where = tmp_path / "files"
    where.mkdir()
    (where / "a b.txt").write_bytes(b"x")
    specials = sys.platform != "win32"  # Windows has no os.mkfifo
    if specials:
        (where / "dangling").symlink_to(where / "nowhere")
        os.mkfifo(where / "fifo")
    h = await harness(tmp_path)
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, f"see @{where}/a")
        await press(pilot, "tab")
        await until(pilot, lambda: app.draft == f'see @"{where}/a b.txt"')
        for name in ("d", "f") if specials else ():
            await clear(pilot, app)
            await type_line(pilot, f"@{where}/{name}")
            await press(pilot, "tab")
            await rest(pilot)
            assert app.draft == f"@{where}/{name}", f"{name} would not attach, so it is not offered"
    await h.close()


@scenario
async def test_a_template_is_listed_with_its_argument_hint_and_one_announced_later_too(
    tmp_path: Path, world: World
) -> None:
    (world.tau / "prompts").mkdir(parents=True)
    (world.tau / "prompts" / "review.md").write_text(
        "---\ndescription: Review a file\nargument-hint: <file> [focus]\n---\nReview $1",
        encoding="utf-8",
    )
    h = await Harness.create(
        tmp_path, provider=FakeProvider([say("ok")]), extensions=[Skills.of(loaded(world))]
    )
    async with running(h, tmp_path) as (app, pilot):
        # the argument hint is in the list and after the name
        await press(pilot, "slash")
        await shows(pilot, app, "/review <file> [focus]  Review a file")
        await type_line(pilot, "review ")
        await until(pilot, lambda: app.draft == "/review ")
        await shows(pilot, app, "/review <file> [focus]  Review a file")
        await press(pilot, "x")
        await until(pilot, lambda: "<file> [focus]" not in app.screen_text())
        await clear(pilot, app)
        # a template the session announces after the app began is in the list
        (world.tau / "prompts" / "late.md").write_text("Late $1", encoding="utf-8")
        await h.client.commands()  # a line call rescans, and the session announces what it found
        await until(pilot, lambda: any(c.name == "late" for c in app.session.commands))
        await press(pilot, "slash")
        await shows(pilot, app, "/late")
    await h.close()


@scenario
async def test_a_toast_shows_square_brackets_as_they_are(tmp_path: Path) -> None:
    class Brackets:
        name = "brackets"

        def say(self) -> str:
            """Fails with a bracket."""
            raise ValueError("no [draft] [/bold] here")

        @property
        def commands(self) -> tuple[object, ...]:
            return (self.say,)

    h = await Harness.create(tmp_path, provider=FakeProvider([say("ok")]), extensions=[Brackets()])
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, "/say")
        await press(pilot, "enter")
        await until(pilot, lambda: any("no [draft] [/bold] here" in t for t in app.toasts))
        assert any("[draft] [/bold]" in t for t in app.toasts), "its brackets are shown as typed"
    await h.close()


@scenario
async def test_the_popup_shows_each_candidates_label_and_detail_and_inserts_its_value(
    tmp_path: Path,
) -> None:
    where = tmp_path / "files"
    where.mkdir()
    (where / "one.txt").write_bytes(b"abc")
    (where / "two.txt").write_bytes(b"x" * 2000)
    h = await harness(tmp_path)
    async with running(h, tmp_path) as (app, pilot):
        await type_line(pilot, f"see @{where}/")
        await press(pilot, "tab")
        await shows(pilot, app, "▸ one.txt  3 B")
        assert "  two.txt  2.0 kB" in app.screen_text(), "the label is the name, not the path"
        assert str(where) not in app.screen_text()
        assert app.draft == f"see @{where}/one.txt", "the value, the whole path, is inserted"
        await press(pilot, "tab")
        await until(pilot, lambda: app.draft == f"see @{where}/two.txt")
        await shows(pilot, app, "▸ two.txt  2.0 kB")
    await h.close()


@scenario
async def test_the_palette_follows_a_reload_without_asking(tmp_path: Path) -> None:
    class Later:
        name = "later"
        commands = (tuikit_greet,)

    h = await Harness.create(tmp_path, provider=FakeProvider([say("ok")]))
    async with running(h, tmp_path) as (app, pilot):
        await press(pilot, "slash")
        await shows(pilot, app, "/model")
        assert "/greet" not in app.screen_text()
        await press(pilot, "backspace")
        await h.driver.reload([Later()])  # pyright: ignore[reportArgumentType]
        await until(pilot, lambda: any(c.name == "greet" for c in app.session.commands))
        await press(pilot, "slash")
        await shows(pilot, app, "/greet")
        await h.driver.reload([])
        await until(pilot, lambda: all(c.name != "greet" for c in app.session.commands))
        await press(pilot, "backspace", "slash")
        await until(pilot, lambda: "/greet" not in app.screen_text())
    await h.close()
