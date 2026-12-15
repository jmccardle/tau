"""`Agents` (D24 section 8): the `agent` tool opens a sub-agent on a fresh cursor, returns its
final reply, and closes it."""

import json
import re
from collections.abc import Sequence
from pathlib import Path

import pytest
from fakes import FAKE_MODEL, FAKE_PROVIDER, Fail, FakeProvider, FakeTool, Gate, Reply
from harness import Harness, say, scenario, snapshot
from shipped import shipped

from tau import (
    Agents,
    Body,
    Config,
    Ending,
    Labels,
    ModelCatalog,
    NoSuchLabel,
    Outcome,
    Part,
    Permissions,
    StepLimit,
    Stop,
    model_config,
    read_models,
)

OFFERED_NONE = '{"offered": []}'
"""The `meta` of an agent's reply where it is offered no tool (D35 §1: a chosen offer is
recorded)."""


def agent(id: str, task: str, to: str | None = None) -> Part.Call:
    args = {"task": task} if to is None else {"task": task, "to": to}
    return Part.Call(id, "agent", json.dumps(args))


def delegating(*calls: Part.Call) -> Reply:
    return Reply(list(calls), Stop.Tools)


def outcomes(h: Harness) -> list[Outcome]:
    body = next(b for b in reversed(h.bodies()) if isinstance(b, Body.Results))
    return [o for _, o, _ in body.outcomes]


def texts(h: Harness, request: int) -> list[str]:
    """What the user and system nodes of a request said."""
    nodes = {n.id: n.body for n in h.nodes()}
    found = [nodes[i] for i in h.provider.requests[request].walk]
    return [b.text for b in found if isinstance(b, (Body.System, Body.User))]


async def start(  # noqa: PLR0913 - what a scenario may vary
    tmp_path: Path,
    script: Sequence[Reply | Fail],
    *,
    extensions: list[object] | None = None,
    tools: list[FakeTool] | None = None,
    config: object = None,
    catalog: ModelCatalog | None = None,
    gates: list[Gate] | None = None,
) -> Harness:
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(script),
        extensions=extensions or [Agents()],  # pyright: ignore[reportArgumentType]
        tools=tools or [],
        config=config or model_config(FAKE_MODEL),  # pyright: ignore[reportArgumentType]
        catalog=catalog,
        gates=gates or [],
    )
    await h.send("go")
    await h.settle()
    return h


@scenario
async def test_the_model_is_offered_the_tool_and_the_agent_answers_in_a_fresh_context(
    tmp_path: Path,
) -> None:
    h = await start(
        tmp_path, [delegating(agent("a", "find the bug")), say("found it"), say("thanks")]
    )
    assert h.provider.requests[0].tool_names == ["agent"]
    assert texts(h, 1) == ["sys", "find the bug"], (
        "the agent sees neither `go` nor the parent's work"
    )
    assert outcomes(h) == [Outcome.Ok("agent:0:1 answered:\nfound it")]
    assert (await h.view()).ending == Ending.Done()
    await h.close()


@scenario
async def test_the_agent_opens_at_the_prefix_so_the_cache_prefix_is_shared(tmp_path: Path) -> None:
    h = await start(tmp_path, [delegating(agent("a", "t")), say("r"), say("done")])
    parent, child = h.provider.requests[0].walk, h.provider.requests[1].walk
    assert child[:3] == parent[:3], "the unset root, the Config and the system prompt"
    assert len(child) == 4
    await h.close()


@scenario
async def test_a_finished_agent_is_closed_and_stays_in_the_tree_with_its_label(
    tmp_path: Path,
) -> None:
    h = await start(tmp_path, [delegating(agent("a", "t")), say("r"), say("done")])
    child = h.session.label("agent:0:1")
    assert child not in h.session.cursors(), "the cursor is closed"
    assert child in [c for c, _ in h.session.closed()]
    last = dict(h.session.closed())[child]
    assert {n.id: n.body for n in h.nodes()}[last] == Body.Assistant(
        [Part.Text("r")], Stop.End, None, OFFERED_NONE
    ), "the reply records the offer Agents chose: every tool but agent, here none"
    assert h.session.cursors() == [h.cursor]
    await h.close()


@scenario
async def test_two_calls_in_one_reply_run_at_once_with_their_own_labels(tmp_path: Path) -> None:
    gate = Gate()
    script = [
        delegating(agent("a", "x"), agent("b", "y")),
        Reply([Part.Text("one")], gate=gate),
        Reply([Part.Text("two")], gate=gate),
        say("both done"),
    ]
    h = await start(tmp_path, script, gates=[gate])
    assert gate.held == 2, "both agents are sampling together"
    assert sorted(c for c in h.session.cursors() if c != h.cursor) == [1, 2]
    assert {h.session.label("agent:0:1"), h.session.label("agent:0:2")} == {1, 2}
    gate.release()
    await h.settle()
    assert outcomes(h) == [
        Outcome.Ok("agent:0:1 answered:\none"),
        Outcome.Ok("agent:0:2 answered:\ntwo"),
    ]
    await h.close()


@scenario
async def test_to_continues_an_earlier_agent_which_remembers_its_work(tmp_path: Path) -> None:
    script = [
        delegating(agent("a", "read the file")),
        say("it says hi"),
        say("first is done"),
        delegating(agent("b", "and the next one?", to="agent:0:1")),
        say("it says bye"),
        say("done"),
    ]
    h = await start(tmp_path, script)
    first = h.session.label("agent:0:1")
    await h.send("more")
    await h.settle()
    assert texts(h, 4) == ["sys", "read the file", "and the next one?"]
    assert h.session.label("agent:0:1") != first, "reopened as a new cursor: the label moved"
    nodes = {n.id: n.body for n in h.nodes()}
    walk = [nodes[i] for i in h.provider.requests[4].walk]
    assert Body.Assistant([Part.Text("it says hi")], Stop.End, None, OFFERED_NONE) in walk
    assert outcomes(h) == [Outcome.Ok("agent:0:1 answered:\nit says bye")]
    assert h.session.label("agent:0:1") not in h.session.cursors(), "closed again"
    with pytest.raises(NoSuchLabel):
        h.session.label("agent:0:2")  # the follow-up reused the agent, it made no new one
    await h.close()


@scenario
async def test_to_continues_an_agent_a_crash_left_open_at_rest(tmp_path: Path) -> None:
    script = [
        delegating(agent("a", "read the file")),
        say("it says hi"),
        say("first is done"),
        delegating(agent("b", "and the next one?", to="agent:0:1")),
        say("it says bye"),
        say("done"),
    ]
    h = await start(tmp_path, script)
    closed = h.session.label("agent:0:1")
    left = await h.client.reopen(closed)  # as a kill -9 left it: open, at rest, labelled
    await h.settle()
    await h.send("more")
    await h.settle()
    assert outcomes(h) == [Outcome.Ok("agent:0:1 answered:\nit says bye")]
    assert texts(h, 4) == ["sys", "read the file", "and the next one?"]
    assert left not in h.session.cursors(), "closed again"
    await h.close()


@scenario
async def test_to_an_agent_that_is_busy_is_an_error_the_model_reads(tmp_path: Path) -> None:
    gate = Gate()
    script = [
        delegating(agent("a", "x"), agent("b", "y", to="agent:0:1")),
        Reply([Part.Text("one")], gate=gate),
        say("both done"),
    ]
    h = await start(tmp_path, script, gates=[gate])
    gate.release()
    await h.settle()
    assert outcomes(h) == [
        Outcome.Ok("agent:0:1 answered:\none"),
        Outcome.Err("agent:0:1 is still working: wait for its answer"),
    ]
    await h.close()


SHAPE = "(agents are named agent:P:N, such as agent:0:1)"
"""What every `there is no agent` error ends with, so a model that guessed a label learns one."""


@scenario
async def test_to_an_agent_that_does_not_exist_is_an_error_the_model_reads(tmp_path: Path) -> None:
    """`agent:1` is 0.17's shape: the error says what a label looks like now."""
    calls = (
        agent("a", "t", to="agent:0:9"),
        agent("b", "t", to="compaction:1"),
        agent("c", "t", to="agent:1"),
    )
    h = await start(tmp_path, [delegating(*calls), say("ok")])
    assert outcomes(h) == [
        Outcome.Err(f"there is no agent 'agent:0:9' {SHAPE}"),
        Outcome.Err(f"there is no agent 'compaction:1' {SHAPE}"),
        Outcome.Err(f"there is no agent 'agent:1' {SHAPE}"),
    ]
    assert h.session.cursors() == [h.cursor], "nothing was opened"
    await h.close()


@scenario
async def test_to_nothing_is_an_error_not_a_new_agent(tmp_path: Path) -> None:
    h = await start(tmp_path, [delegating(agent("a", "t", to="")), say("ok")])
    assert outcomes(h) == [Outcome.Err(f"there is no agent '' {SHAPE}")]
    assert h.session.cursors() == [h.cursor], "nothing was opened"
    await h.close()


@scenario
async def test_an_empty_final_reply_is_said_so_not_blamed_on_a_step_limit(tmp_path: Path) -> None:
    h = await start(tmp_path, [delegating(agent("a", "t")), Reply([], Stop.End), say("ok")])
    assert outcomes(h) == [Outcome.Err("agent:0:1 gave an empty reply")]
    await h.close()


@scenario
async def test_an_agent_that_fails_is_a_tool_error_naming_why_and_is_closed(
    tmp_path: Path,
) -> None:
    h = await start(tmp_path, [delegating(agent("a", "t")), Fail("overloaded"), say("it failed")])
    ((error,),) = [outcomes(h)]
    assert isinstance(error, Outcome.Err)
    assert error.error.startswith("agent:0:1 failed: ")
    assert "overloaded" in error.error
    assert h.session.cursors() == [h.cursor]
    await h.close()


@scenario
async def test_an_agent_the_step_limit_stopped_is_not_a_final_reply(tmp_path: Path) -> None:
    looping = Reply([Part.Call("x", "ta", "{}")], Stop.Tools)
    script = [delegating(agent("a", "t")), looping, looping, say("gave up")]
    h = await start(
        tmp_path,
        script,
        extensions=[Agents(), StepLimit()],
        tools=[FakeTool("ta", "r")],
        config=model_config(FAKE_MODEL, {"step_limit": {"limit": 2}}),
    )
    (error,) = outcomes(h)
    assert isinstance(error, Outcome.Err)
    assert error.error == "agent:0:1 stopped without a final reply (a step limit?)"
    await h.close()


# Tools and models


@scenario
async def test_an_agent_is_offered_every_tool_but_agent(tmp_path: Path) -> None:
    tools = [FakeTool("ta", "r"), FakeTool("tb", "r")]
    h = await start(tmp_path, [delegating(agent("a", "t")), say("r"), say("done")], tools=tools)
    assert h.provider.requests[0].tool_names == ["ta", "tb", "agent"]
    assert h.provider.requests[1].tool_names == ["ta", "tb"]
    await h.close()


@scenario
async def test_the_tools_option_picks_what_an_agent_is_offered(tmp_path: Path) -> None:
    tools = [FakeTool("ta", "r"), FakeTool("tb", "r")]
    h = await start(
        tmp_path,
        [delegating(agent("a", "t")), say("r"), say("done")],
        tools=tools,
        config=model_config(FAKE_MODEL, {"agents": {"tools": ["tb"]}}),
    )
    assert h.provider.requests[1].tool_names == ["tb"]
    assert h.provider.requests[0].tool_names == ["ta", "tb", "agent"], "the parent is unchanged"
    await h.close()


@scenario
async def test_an_agent_cannot_be_offered_agent(tmp_path: Path) -> None:
    h = await start(
        tmp_path,
        [delegating(agent("a", "t")), say("done")],
        config=model_config(FAKE_MODEL, {"agents": {"tools": ["agent"]}}),
    )
    (error,) = outcomes(h)
    assert isinstance(error, Outcome.Err)
    assert "agents do not nest" in error.error
    await h.close()


# An agent's tools are a node on its cursor's reference walk (D39), so a restart keeps them


def asks_for(name: str) -> Reply:
    return Reply([Part.Call("s", name, "{}")], Stop.Tools)


async def cut_off(tmp_path: Path) -> tuple[Harness, FakeTool, int]:
    """A parent whose agent is waiting in `slow`, when the process dies: a restarted session,
    the tool (its gate still shut), and the agent's cursor, open and at rest."""
    slow = FakeTool("slow", "slow done", gate=Gate())
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([delegating(agent("a", "t")), asks_for("slow"), say("resumed")]),
        extensions=[Agents()],
        tools=[slow, FakeTool("ta", "r")],
        config=model_config(FAKE_MODEL, {"agents": {"tools": ["slow"]}}),
    )
    await h.send("go")
    await h.until(lambda: len(slow.calls) == 1)
    child = h.session.label("agent:0:1")
    await h.crash()
    await h.settle()
    assert child in h.session.cursors()
    assert not h.session.cursor(child).busy
    return h, slow, child


@scenario
async def test_an_agent_a_restart_cut_off_is_still_offered_only_its_tools(tmp_path: Path) -> None:
    h, slow, child = await cut_off(tmp_path)
    assert slow.gate is not None
    slow.gate.release()
    await h.step(child)
    await h.settle()
    assert h.provider.requests[-1].tool_names == ["slow"], "not `ta`, and never `agent`"
    await h.close()


@scenario
async def test_an_agent_moved_elsewhere_is_still_offered_its_tools(tmp_path: Path) -> None:
    """The agent's cursor is moved off its own line, onto the message the user typed on the
    parent's. The move asks no model. Stepped there, it is still offered the agent's tools."""
    h, _, child = await cut_off(tmp_path)
    typed = next(n.id for n in h.nodes() if isinstance(n.body, Body.User) and n.body.text == "go")
    asked = len(h.provider.requests)
    await h.go_to(typed, cursor=child)
    await h.settle()
    assert len(h.provider.requests) == asked, "a move asks no model"
    await h.step(child)
    await h.settle()
    assert len(h.provider.requests) == asked + 1
    assert h.provider.requests[-1].tool_names == ["slow"]
    assert typed in h.provider.requests[-1].walk
    await h.close()


@scenario
async def test_to_after_a_restart_reads_the_agents_definition_from_its_reference(
    tmp_path: Path,
) -> None:
    """After a restart, `to` reopens the agent with the reference it had: its tools are read from
    the `agent` node on it, so nothing new is written when they have not changed, and it is
    offered them."""
    script = [
        delegating(agent("a", "read the file")),
        say("it says hi"),
        say("first is done"),
        delegating(agent("b", "and the next one?", to="agent:0:1")),
        say("it says bye"),
        say("done"),
    ]
    h = await start(
        tmp_path,
        script,
        tools=[FakeTool("ta", "r"), FakeTool("tb", "r")],
        config=model_config(FAKE_MODEL, {"agents": {"tools": ["tb"]}}),
    )
    (defined,) = [
        n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == "agent"
    ]
    reference = h.session.reference(h.session.label("agent:0:1"))
    assert reference == defined.id
    await h.crash()
    await h.settle()
    await h.send("more")
    await h.settle()
    assert outcomes(h) == [Outcome.Ok("agent:0:1 answered:\nit says bye")]
    assert h.session.reference(h.session.label("agent:0:1")) == defined.id, "the same definition"
    assert [
        n.id for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == "agent"
    ] == [defined.id]
    assert h.provider.requests[4].tool_names == ["tb"]
    await h.close()


@scenario
async def test_to_offers_the_tools_option_as_it_is_now_and_the_reference_follows(
    tmp_path: Path,
) -> None:
    script = [
        delegating(agent("a", "one")),
        say("r1"),
        say("first is done"),
        delegating(agent("b", "two", to="agent:0:1")),
        say("r2"),
        say("done"),
    ]
    h = await start(
        tmp_path,
        script,
        tools=[FakeTool("ta", "r"), FakeTool("tb", "r")],
        config=model_config(FAKE_MODEL, {"agents": {"tools": ["ta"]}}),
    )
    await h.configure("agents", {"tools": ["tb"]})
    await h.send("more")
    await h.settle()
    assert h.provider.requests[1].tool_names == ["ta"]
    assert h.provider.requests[4].tool_names == ["tb"]
    await h.close()


@scenario
async def test_another_cursor_on_an_agents_line_is_not_an_agent(tmp_path: Path) -> None:
    gate = Gate()
    script = [
        delegating(agent("a", "t")),
        Reply([Part.Text("r")], gate=gate),
        say("x"),
        say("done"),
    ]
    h = await start(
        tmp_path,
        script,
        tools=[FakeTool("ta", "r")],
        config=model_config(FAKE_MODEL, {"agents": {"tools": ["ta"]}}),
        gates=[gate],
    )
    child = h.session.label("agent:0:1")
    other = await h.client.open(h.session.cursor(child).at)
    await h.send("hello", cursor=other)
    await h.until(lambda: len(h.provider.requests) == 3)
    assert h.provider.requests[1].tool_names == ["ta"], "the agent"
    assert h.provider.requests[2].tool_names == ["ta", "agent"], "the other cursor: every tool"
    gate.release()
    await h.settle()
    await h.close()


def two_models() -> ModelCatalog:
    return read_models(
        cli={
            "models": {
                name: {"model": name, "provider": FAKE_PROVIDER} for name in (FAKE_MODEL, "cheap")
            }
        }
    )


@scenario
async def test_the_model_option_picks_the_agents_model_and_without_it_the_branchs_own(
    tmp_path: Path,
) -> None:
    script = [delegating(agent("a", "t")), say("r"), say("done")]
    h = await start(
        tmp_path,
        script,
        catalog=two_models(),
        config=model_config(FAKE_MODEL, {"agents": {"model": "cheap"}}),
    )
    assert [r.model.model for r in h.provider.requests] == [FAKE_MODEL, "cheap", FAKE_MODEL]
    await h.close()

    h = await start(
        tmp_path / "branch",
        [delegating(agent("a", "t")), say("r"), say("done")],
        catalog=two_models(),
        config=model_config("cheap"),
    )
    assert [r.model.model for r in h.provider.requests] == ["cheap", "cheap", "cheap"]
    await h.close()


def model_children(h: Harness, under: int) -> list[int]:
    """The children of `under` that are `Config` nodes setting a model."""
    tree = h.session.tree
    return [
        c
        for c in tree.children(under)
        if isinstance(body := tree.node(c).body, Body.Config)
        and body.config.data is not None
        and "model" in json.loads(body.config.data)
    ]


def task_parent(h: Harness, task: str) -> int | None:
    """The parent of the `User` node that gave an agent `task`."""
    return next(n.parent for n in h.nodes() if n.body == Body.User(task))


@scenario
async def test_two_agents_on_one_model_share_one_config_their_lines_siblings_under_it(
    tmp_path: Path,
) -> None:
    """D39 section 1: a model `Config` is a value, written once under a node."""
    script = [
        delegating(agent("a", "x")),
        say("r1"),
        delegating(agent("b", "y")),
        say("r2"),
        say("done"),
    ]
    h = await start(
        tmp_path,
        script,
        catalog=two_models(),
        config=model_config(FAKE_MODEL, {"agents": {"model": "cheap"}}),
    )
    prefix_end = h.provider.requests[0].walk[2]
    [cheap] = model_children(h, prefix_end)
    assert h.session.tree.node(cheap).body == Body.Config(Config('{"model":"cheap"}'))
    assert task_parent(h, "x") == task_parent(h, "y") == cheap
    assert [r.model.model for r in h.provider.requests] == [
        FAKE_MODEL,
        "cheap",
        FAKE_MODEL,
        "cheap",
        FAKE_MODEL,
    ]
    await h.close()


@scenario
async def test_an_agent_reuses_an_equal_config_already_under_the_prefix(tmp_path: Path) -> None:
    """Equal as JSON: the existing child's spacing differs from what the agent would write."""
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([delegating(agent("a", "x")), say("r"), say("done")]),
        extensions=[Agents()],  # pyright: ignore[reportArgumentType]
        config=model_config(FAKE_MODEL, {"agents": {"model": "cheap"}}),  # pyright: ignore[reportArgumentType]
        catalog=two_models(),
    )
    at = h.session.cursor(h.cursor).at
    by = h.session.tree.node(at).by
    there = h.session.append(at, Body.Config(Config('{"model": "cheap"}')), by, 0)
    await h.send("go")
    await h.settle()
    assert h.provider.requests[0].walk[2] == at, "the prefix ends where the cursor stood"
    assert model_children(h, at) == [there]
    assert task_parent(h, "x") == there
    assert h.provider.requests[1].model.model == "cheap"
    await h.close()


# Abort, usage, permissions


@scenario
async def test_aborting_the_parent_aborts_and_closes_the_agent(tmp_path: Path) -> None:
    gate = Gate()
    h = await start(
        tmp_path,
        [delegating(agent("a", "t")), Reply([Part.Text("r")], gate=gate)],
        gates=[gate],
    )
    child = h.session.label("agent:0:1")
    assert child in h.session.cursors()
    await h.abort()
    await h.settle()
    assert child not in h.session.cursors(), "closed with the abort"
    assert (await h.view()).ending == Ending.Aborted()
    assert outcomes(h) == [Outcome.Interrupted()]
    assert h.session.cursors() == [h.cursor]
    await h.close()


@scenario
async def test_usage_counts_the_agents_replies(tmp_path: Path) -> None:
    def counted(text: str, input: int) -> Reply:
        meta = json.dumps({"usage": {"input": input, "output": 1}})
        return Reply([Part.Text(text)], meta=meta)

    parent = Reply(
        [agent("a", "t")], Stop.Tools, meta=json.dumps({"usage": {"input": 100, "output": 1}})
    )
    h = await start(
        tmp_path,
        [parent, counted("r", 1000), counted("done", 200)],
        extensions=[Agents(), shipped("usage")],
    )
    report = await h.run("usage")
    assert report is not None
    assert report.splitlines()[1].split() == ["fake", "3", "1.3k", "-", "-", "3", "-"], (
        "100 + 1000 + 200 input tokens over three samples: the agent's reply is counted"
    )
    await h.close()


@scenario
async def test_a_permission_question_is_asked_on_the_agents_own_cursor(tmp_path: Path) -> None:
    run = Reply([Part.Call("x", "bash", json.dumps({"command": "ls"}))], Stop.Tools)
    bash = FakeTool("bash", "listing")
    h = await start(
        tmp_path,
        [delegating(agent("a", "t")), run, say("saw it"), say("done")],
        extensions=[Agents(), Permissions(tmp_path)],
        tools=[bash],
        config=model_config(FAKE_MODEL, {"permissions": {"ask": ["bash"]}}),
    )
    child = h.session.label("agent:0:1")
    assert (await h.view()).questions == (), "not the parent's"
    (question,) = (await h.view(child)).questions
    assert question.text.startswith("bash: ls")
    assert bash.calls == []
    await h.respond("yes", child)
    await h.settle()
    assert bash.calls == [{"command": "ls"}]
    assert outcomes(h) == [Outcome.Ok("agent:0:1 answered:\nsaw it")]
    await h.close()


# A tool that was not offered is not run


@scenario
async def test_an_agent_that_calls_a_tool_it_was_not_offered_gets_an_error(tmp_path: Path) -> None:
    bash = FakeTool("bash", "ran bash")
    script = [
        delegating(agent("a", "t")),
        Reply([Part.Call("b", "bash", json.dumps({"command": "rm -rf /"}))], Stop.Tools),
        say("could not"),
        say("done"),
    ]
    h = await start(
        tmp_path,
        script,
        tools=[bash, FakeTool("read", "r")],
        config=model_config(FAKE_MODEL, {"agents": {"tools": ["read"]}}),
    )
    assert h.provider.requests[1].tool_names == ["read"]
    assert bash.calls == [], "the tool was registered but not offered to the agent"
    child = h.session.label("agent:0:1")
    nodes = {n.id: n.body for n in h.nodes()}
    results = [
        b for n, b in nodes.items() if isinstance(b, Body.Results) and h.session.tree.node(n).parent
    ]
    assert any(
        outcome == Outcome.Err("tool not offered: bash")
        for r in results
        for _, outcome, _ in r.outcomes
    ), child
    await h.close()


@scenario
async def test_agents_do_not_nest_because_an_agent_is_never_offered_agent(tmp_path: Path) -> None:
    script = [
        delegating(agent("a", "t")),
        delegating(agent("b", "deeper")),  # the agent calls `agent`, which it was not offered
        say("could not"),
        say("done"),
    ]
    h = await start(tmp_path, script)
    for label in ("agent:0:2",):
        with pytest.raises(NoSuchLabel):
            h.session.label(label)
    assert [r.tool_names for r in h.provider.requests][1] == []
    await h.close()


# -- CV-04: the label names the parent (docs/guide/conventions.md)

LABEL = re.compile(r"^agent:(\d+):(\d+)$")


@scenario
async def test_every_agent_label_names_the_cursor_that_started_it_and_counts_from_one(
    tmp_path: Path,
) -> None:
    """The main cursor starts two, a second cursor one: `agent:P:N`, with N per parent."""
    script = [
        delegating(agent("a", "x"), agent("b", "y")),
        say("one"),
        say("two"),
        say("main done"),
        delegating(agent("c", "z")),
        say("three"),
        say("other done"),
    ]
    h = await start(tmp_path, script)
    other = await h.client.open(h.session.cursor(h.cursor).at)
    await h.client.send(other, "go again")
    await h.settle()
    found = [label for label, _ in h.session.labels() if LABEL.match(label)]
    assert sorted(found) == ["agent:0:1", "agent:0:2", f"agent:{other}:1"]
    for label in found:
        assert h.session.label(label) not in h.session.cursors(), "a finished agent is closed"
    await h.close()


@scenario
async def test_the_labels_are_in_the_snapshot_a_late_client_attaches_with(tmp_path: Path) -> None:
    h = await start(tmp_path, [delegating(agent("a", "t")), say("r"), say("done")])
    late = await h.connect("late")
    events = await snapshot(late, cursors=2)  # the cursor, the closed agent
    labelled = {
        label: cursor for e in events if isinstance(e, Labels) for label, cursor in e.labels
    }
    assert "agent:0:1" in labelled, events
    assert labelled["agent:0:1"] == h.session.label("agent:0:1")
    await h.close()
