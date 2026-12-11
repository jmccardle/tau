"""A session with no model configured (D39), as the TUI shows it: `model: unset` on the status bar,
and a message sent there fails saying so and that `/model` sets one."""

from pathlib import Path

from fakes import FAKE_MODEL, FakeProvider
from harness import Harness, scenario
from tuikit import press, running, say, shows, type_line


@scenario
async def test_the_status_bar_says_unset_and_a_send_fails_naming_model(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, unconfigured=True, provider=FakeProvider([say("hi")]))
    async with running(h, tmp_path) as (app, pilot):
        await shows(pilot, app, "model: unset  ·  idle")
        await type_line(pilot, "hello")
        await press(pilot, "enter")
        await shows(pilot, app, "no model is configured")
        await shows(pilot, app, "/model sets one")
        await type_line(pilot, f"/model {FAKE_MODEL}")
        await press(pilot, "enter")
        await shows(pilot, app, f"model: {FAKE_MODEL}")
    await h.close()
