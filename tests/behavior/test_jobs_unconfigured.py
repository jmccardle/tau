"""A job's line stays configured (D39 section 4) in a session that started with no model and
had one set by `/model` after the `System` node: the job's line carries the caller's model."""

from pathlib import Path

from fakes import FAKE_MODEL, FakeProvider, FakeTool, Gate
from harness import Harness, say, scenario
from test_jobs_edges import asks, call, let_go, script

from tau import Author, Body, CodeMode, Ending, Jobs, Part

NONE_BOT = """
def listen(messages):
    return None

pre_sample(listen)
"""


@scenario
async def test_a_cursor_on_a_jobs_line_is_answered_when_the_session_started_with_no_model(
    tmp_path: Path,
) -> None:
    slow = FakeTool("slow", "slow done", gate=Gate())
    provider = FakeProvider(
        [asks(call("slow", background=True)), say("started"), say("a model's answer"), say("read")]
    )
    h = await Harness.create(
        tmp_path, unconfigured=True, provider=provider, tools=[slow], extensions=[Jobs()]
    )
    await h.run("model", {"model": FAKE_MODEL})
    await h.send("go")
    await h.settle()
    job = h.session.label("job:0:1")
    asked = h.session.tree.walk(h.session.cursor(job).at)[-2].id
    other = await h.client.open(asked)
    await h.send("what is this line?", cursor=other)
    await h.settle()
    assert (await h.view(other)).ending == Ending.Done()
    node = h.session.tree.node(h.session.cursor(other).at)
    assert node.by == Author.Provider()
    let_go(slow)
    await h.settle()
    await h.close()


@scenario
async def test_a_bot_whose_hook_returns_none_works_when_the_session_started_with_no_model(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([script(NONE_BOT, background=True), say("started"), say("model said")])
    h = await Harness.create(
        tmp_path, unconfigured=True, provider=provider, extensions=[CodeMode(), Jobs()]
    )
    await h.run("model", {"model": FAKE_MODEL})
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.send("ping", cursor=bot)
    await h.settle()
    assert (await h.view(bot)).ending == Ending.Done()
    node = h.session.tree.node(h.session.cursor(bot).at)
    assert (await h.view(bot)).model == FAKE_MODEL
    node = h.session.tree.node(h.session.cursor(bot).at)
    assert node.by == Author.Extension("jobs"), "the hook let it pass: the job reports its call"
    assert isinstance(node.body, Body.Assistant)
    assert [p.text for p in node.body.parts if isinstance(p, Part.Text)] == [
        "(the script printed nothing and its last line has no value)"
    ]
    await h.close()
