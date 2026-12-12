"""An unset config (D39 section 2, proposed): a new session's root is an unset `Config`, a session
may start with no model, and a sample where none is configured fails, naming the unset node, the
way any sample that cannot be made fails. What reads the branch's model handles it."""

import json
from pathlib import Path

from fakes import FAKE_MODEL, FakeProvider, Reply
from harness import Harness, say, scenario
from shipped import shipped

from tau import (
    Author,
    Body,
    Config,
    Cursor,
    Ending,
    Jobs,
    Part,
    Stop,
    Unconfigured,
    model_config,
)


def sample_errors(h: Harness) -> list[str]:
    bodies = [n.body for n in h.nodes()]
    return [b.data for b in bodies if isinstance(b, Body.Custom) and b.kind == "sample_error"]


@scenario
async def test_a_new_sessions_root_is_unset_and_its_config_is_under_it(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path)
    root, config, system = h.nodes()[:3]
    assert root.parent is None
    assert root.body == Body.Config(Config(None))
    assert config.parent == root.id
    assert config.body == Body.Config(model_config(FAKE_MODEL))
    assert system.parent == config.id
    assert isinstance(system.body, Body.System)
    assert h.session.tree.config_at(root.id).data is None
    assert (await h.view()).model == FAKE_MODEL
    await h.close()


@scenario
async def test_a_sample_with_no_model_configured_fails_naming_the_unset_node(
    tmp_path: Path,
) -> None:
    """The existing path for a sample that cannot be made: a `sample_error`, the step `Failed`,
    auto-step off, no request. The error names the node and says `/model` sets one."""
    h = await Harness.create(tmp_path, unconfigured=True, provider=FakeProvider([say("no")]))
    assert [type(n.body) for n in h.nodes()] == [Body.Config, Body.System]
    view = await h.view()
    assert view.model is None, "a client shows it as unset"
    await h.send("hello")
    await h.settle()
    want = (
        "no model is configured: the Config at node 0 is unset; /model sets one "
        "(`--model NAME` or the `default_model` setting starts with one)"
    )
    assert sample_errors(h) == [want]
    view = await h.view()
    assert view.ending == Ending.Failed(want)
    assert not view.auto
    assert h.provider.requests == [], "no model was asked"
    await h.close()


@scenario
async def test_model_sets_one_and_the_line_then_samples(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, unconfigured=True, provider=FakeProvider([say("hi")]))
    await h.run("model", {"model": FAKE_MODEL})
    await h.settle()
    assert (await h.view()).model == FAKE_MODEL
    await h.send("hello")
    await h.settle()
    assert sample_errors(h) == []
    assert (await h.view()).ending == Ending.Done()
    assert len(h.provider.requests) == 1
    await h.close()


async def read_model(cursor: Cursor) -> str:
    """Say the branch's model, or the error that reading it raises."""
    try:
        return cursor.model()
    except Unconfigured as e:
        return f"Unconfigured({e.node}): {e}"


class Reader:
    name = "reader"
    commands = (read_model,)


@scenario
async def test_a_handles_model_raises_unconfigured_naming_the_node(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, unconfigured=True, extensions=[Reader()])
    assert await h.run("read_model") == (
        "Unconfigured(0): no model is configured: the Config at node 0 is unset"
    )
    await h.settle()
    await h.run("model", {"model": FAKE_MODEL})
    await h.settle()
    assert await h.run("read_model") == FAKE_MODEL
    await h.close()


@scenario
async def test_an_unset_config_below_a_model_unsets_it_and_its_options(tmp_path: Path) -> None:
    """On a context walk an unset `Config` means nothing is configured from there down: the model
    above it and the branch's options above it no longer count."""
    h = await Harness.create(tmp_path, extensions=[Reader(), shipped("step_limit")])
    await h.configure("step_limit", {"limit": 3})
    await h.settle()
    tip = h.session.cursor(h.cursor).at
    unset = h.session.append(tip, Body.Config(Config(None)), Author.Tools(), 0)
    await h.go_to(unset)
    await h.settle()
    assert (await h.view()).model is None
    assert await h.run("read_model") == (
        f"Unconfigured({unset}): no model is configured: the Config at node {unset} is unset"
    )
    await h.close()


@scenario
async def test_a_session_with_no_model_reloads_with_none(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, unconfigured=True)
    await h.close()
    again = await Harness.load(tmp_path, provider=FakeProvider([say("back")]))
    await again.settle()
    assert (await again.view()).model is None
    await again.run("model", {"model": FAKE_MODEL})
    await again.settle()
    await again.send("hi")
    await again.settle()
    assert (await again.view()).ending == Ending.Done()
    await again.close()


@scenario
async def test_compaction_and_usage_leave_the_failure_to_the_sample(tmp_path: Path) -> None:
    """`compaction`'s `pre_sample` and `usage`'s budget read the model; with none configured they
    do nothing, so the client sees the sample's own failure, not a hook's."""
    h = await Harness.create(
        tmp_path,
        unconfigured=True,
        extensions=[shipped("compaction"), shipped("usage")],
        provider=FakeProvider([]),
    )
    await h.configure("usage", {"max_usd": 1.0})
    await h.settle()
    await h.send("hello")
    await h.settle()
    view = await h.view()
    assert view.hook_error is None
    assert isinstance(view.ending, Ending.Failed)
    assert "no model is configured" in view.ending.error
    await h.close()


@scenario
async def test_clear_under_an_unset_root_keeps_a_model_set_after_the_system(
    tmp_path: Path,
) -> None:
    """The prefix of a session started with no model is root (unset), System; `/model` then
    writes the `Config` after it. `/clear` keeps that model on its new line."""
    h = await Harness.create(
        tmp_path,
        unconfigured=True,
        extensions=[shipped("session")],
        provider=FakeProvider([say("one"), say("two")]),
    )
    await h.run("model", {"model": FAKE_MODEL})
    await h.settle()
    model = h.session.cursor(h.cursor).at
    await h.send("hello")
    await h.settle()
    await h.run("clear")
    await h.settle()
    walk = h.session.tree.walk(h.session.cursor(h.cursor).at)
    assert [type(n.body) for n in walk] == [Body.Config, Body.System, Body.Config, Body.Custom]
    assert walk[2].id == model, "the /model node itself: a leading setting is reused, not copied"
    assert walk[2].copied_from is None
    assert (await h.view()).model == FAKE_MODEL
    await h.send("again")
    await h.settle()
    assert (await h.view()).ending == Ending.Done()
    await h.close()


@scenario
async def test_an_agent_on_a_branch_whose_prefix_has_no_model_gets_one(tmp_path: Path) -> None:
    """An agent opens at the end of the prefix; where the prefix has no model (it was set after
    the System) a `Config` naming the branch's model is put there first, as a value (D39 section
    1): the one `/model` wrote there is equal, so the agent's line starts under it."""
    call = json.dumps({"task": "look"})
    h = await Harness.create(
        tmp_path,
        unconfigured=True,
        extensions=[shipped("agents")],
        provider=FakeProvider(
            [
                Reply([Part.Call("a1", "agent", call)], Stop.Tools),
                say("looked"),
                say("done"),
            ]
        ),
    )
    await h.run("model", {"model": FAKE_MODEL})
    await h.settle()
    await h.send("go")
    await h.settle()
    assert (await h.view()).ending == Ending.Done()
    assert sample_errors(h) == []
    agent_walk = [h.session.tree.node(i) for i in h.provider.requests[1].walk]
    assert [type(n.body) for n in agent_walk[:3]] == [Body.Config, Body.System, Body.Config]
    assert agent_walk[2].body == Body.Config(
        Config(json.dumps({"model": FAKE_MODEL}, separators=(",", ":")))
    )
    assert agent_walk[2].id in h.provider.requests[0].walk, "the Config `/model` wrote"
    await h.close()


def shout(text: str) -> str:
    """Upper-case `text`."""
    return text.upper()


@scenario
async def test_a_job_runs_in_a_session_that_started_with_no_model(tmp_path: Path) -> None:
    """A job's node hangs at the end of the prefix, which is under the unset root when the model
    was set after the System; its cursor asks no model, so it runs and reports as ever."""
    call = Part.Call("c1", "shout", json.dumps({"text": "a", "background": True}))
    provider = FakeProvider([Reply([call], Stop.Tools), say("started"), say("got it")])
    h = await Harness.create(
        tmp_path, unconfigured=True, provider=provider, tools=[shout], extensions=[Jobs()]
    )
    await h.run("model", {"model": FAKE_MODEL})
    await h.settle()
    await h.send("go")
    await h.settle()
    users = [b.text for b in h.bodies() if isinstance(b, Body.User)]
    assert users == ["go", "[job:0:1] shout finished:\nA"]
    assert sample_errors(h) == []
    assert len(provider.requests) == 3, "the job's cursor asked no model"
    await h.close()
