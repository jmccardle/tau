"""`router` (the built-in, off by default): four fake models, chosen by the text of the input."""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeProvider, FakeTool, Gate, Reply
from harness import Harness, say, scenario
from shipped import shipped

from tau import (
    Appended,
    Author,
    Body,
    Client,
    ConfigError,
    Cursor,
    Event,
    Model,
    Notice,
    Part,
    Stop,
    model_config,
    read_models,
)

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def load_chat() -> Any:
    """The line client of examples/chat.py (it imports readline, which Windows lacks)."""
    sys.path.insert(0, str(EXAMPLES))  # chat.py imports `common`
    try:
        spec = importlib.util.spec_from_file_location("speculative_chat", EXAMPLES / "chat.py")
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(EXAMPLES))


IDS = {"main": "main-1", "cheap": "tiny-1", "think": "reason-1", "coder": "code-1"}
TABLE = {
    "when": ["```", r"(?i)\b(prove|derive)\b", "^.{0,24}$", "(?s)."],
    "use": ["coder", "think", "cheap", "main"],
}
NARROW = {"when": ["prove"], "use": ["think"]}


def catalog(**options: object) -> Any:
    models = {name: {"model": id_, "provider": "fake"} for name, id_ in IDS.items()}
    return read_models(cli={"models": models, "extensions": {"router": {**TABLE, **options}}})


async def start(tmp_path: Path, replies: int, **options: object) -> tuple[Harness, FakeProvider]:
    provider = FakeProvider([say(f"reply {i}") for i in range(replies)])
    h = await Harness.create(
        tmp_path,
        config=model_config("main"),
        provider=provider,
        extensions=[shipped("router")],
        catalog=catalog(**options),
    )
    return h, provider


async def say_to(h: Harness, text: str) -> None:
    await h.send(text)
    await h.settle()


def used(provider: FakeProvider) -> list[str]:
    """The provider's model id of each sample so far, by the name the catalog gave it."""
    names = {v: k for k, v in IDS.items()}
    return [names[r.model.model] for r in provider.requests]


def story(h: Harness) -> list[str]:
    """The walk as one short line per node."""
    out: list[str] = []
    for node in h.session.tree.walk(h.session.cursor(h.cursor).at):
        match node.body:
            case Body.Config(config=config):
                out.append(f"{node.by.__class__.__name__} config {config.data}")
            case Body.Custom(kind=kind, data=data):
                out.append(f"custom {kind} {data}")
            case Body.User(text=text):
                out.append(f"user {text!r}")
            case Body.Assistant():
                out.append("assistant")
            case _:
                out.append(type(node.body).__name__)
    return out


def own(h: Harness) -> list[str]:
    """The cursor's reference walk below its unset `Config` (its configuration branch), as
    `story` gives a walk."""
    reference = h.session.cursor(h.cursor).reference
    assert reference is not None, "the cursor has no reference"
    walk = h.session.tree.walk(reference)
    start = max(
        i
        for i, n in enumerate(walk)
        if isinstance(n.body, Body.Config) and n.parent is not None and n.body.config.data is None
    )
    out: list[str] = []
    for node in walk[start + 1 :]:
        match node.body:
            case Body.Config(config=config):
                out.append(f"config {config.data}")
            case Body.Custom(kind=kind, data=data):
                out.append(f"custom {kind} {data}")
            case _:
                out.append(type(node.body).__name__)
    return out


def routers(h: Harness) -> list[str]:
    """The nodes on the cursor's line that the router wrote: its `Config` and `route` nodes."""
    walk = h.session.tree.walk(h.session.cursor(h.cursor).at)
    return [
        f"{type(n.body).__name__} {n.body.config.data if isinstance(n.body, Body.Config) else ''}"
        for n in walk
        if n.by == Author.Extension("router")
    ]


async def listen(client: Client, heard: list[Event]) -> None:
    async for event in client:
        heard.append(event)


@scenario
async def test_each_input_is_routed_by_its_text_and_a_node_is_written_only_on_a_change(
    tmp_path: Path,
) -> None:
    h, provider = await start(tmp_path, 6)
    for text in [
        "hi",
        "hello again",  # still cheap: nothing is written
        "prove that the square root of 2 is irrational",
        "```py\nprint(1)\n```",
        "now explain what that code does, in detail please",
        "ok",
    ]:
        await say_to(h, text)
    assert used(provider) == ["cheap", "cheap", "think", "coder", "main", "cheap"]
    assert story(h) == [
        "Core config None",  # the unset root (D39)
        'Core config {"model": "main"}',
        "System",
        'Extension config {"model": "cheap"}',
        'custom route {"model": "cheap", "why": "/^.{0,24}$/", "was": "main", "on": "line"}',
        "user 'hi'",
        "assistant",
        "user 'hello again'",
        "assistant",
        'Extension config {"model": "think"}',
        'custom route {"model": "think", "why": "/(?i)\\\\b(prove|derive)\\\\b/", '
        '"was": "cheap", "on": "line"}',
        "user 'prove that the square root of 2 is irrational'",
        "assistant",
        'Extension config {"model": "coder"}',
        'custom route {"model": "coder", "why": "/```/", "was": "think", "on": "line"}',
        "user '```py\\nprint(1)\\n```'",
        "assistant",
        'Extension config {"model": "main"}',
        'custom route {"model": "main", "why": "/(?s)./", "was": "coder", "on": "line"}',
        "user 'now explain what that code does, in detail please'",
        "assistant",
        'Extension config {"model": "cheap"}',
        'custom route {"model": "cheap", "why": "/^.{0,24}$/", "was": "main", "on": "line"}',
        "user 'ok'",
        "assistant",
    ]
    await h.close()


@scenario
async def test_every_client_is_told_and_sees_the_nodes(tmp_path: Path) -> None:
    h, _ = await start(tmp_path, 1)
    watcher = await h.connect("watcher@phone:web", watching=[h.cursor])
    heard: list[Event] = []
    listener = asyncio.ensure_future(listen(watcher, heard))
    await say_to(h, "prove it")
    await asyncio.sleep(0)
    assert h.notices() == ["now on think (/(?i)\\b(prove|derive)\\b/)"]
    told = [(e.extension, e.text) for e in heard if isinstance(e, Notice)]
    assert told == [("router", h.notices()[0])], "the watcher too, and the notice names the router"
    nodes = [n.body for e in heard if isinstance(e, Appended) for n in e.nodes]
    assert [type(b) for b in nodes[:4]] == [Body.Config, Body.Custom, Body.User, Body.Assistant]
    listener.cancel()
    await h.close()


# Overrides


@scenario
async def test_a_prefix_forces_a_model_and_is_not_sent(tmp_path: Path) -> None:
    h, provider = await start(tmp_path, 4)
    await say_to(h, "!think what is 2+2?")
    await say_to(h, "!think and 3+3?")  # already there: stripped, nothing written
    await say_to(h, "!oops what is this")  # not a model: text, routed by the table
    await say_to(h, "!main hello there")  # a prefix is a model name, not a rule
    assert used(provider) == ["think", "think", "cheap", "main"]
    users = [line for line in story(h) if line.startswith("user")]
    assert users == [
        "user 'what is 2+2?'",
        "user 'and 3+3?'",
        "user '!oops what is this'",
        "user 'hello there'",
    ]
    assert 'custom route {"model": "think", "why": "prefix", "was": "main", "on": "line"}' in story(
        h
    )
    await h.close()


@scenario
async def test_route_off_stops_the_table_but_not_the_prefix(tmp_path: Path) -> None:
    h, provider = await start(tmp_path, 4)
    assert await h.run("route", {"mode": "off"}) == "routing off"
    await say_to(h, "prove it")
    await say_to(h, "!coder fix this")
    await say_to(h, "hi")
    assert await h.run("route", {"mode": "on"}) == "routing on"
    await say_to(h, "prove it again")
    assert used(provider) == ["main", "coder", "coder", "think"]
    await h.configure("router", {"enabled": False})  # what /config router enabled=false does
    options = await h.client.options(h.cursor, "router")
    assert options.schema["properties"]["enabled"]["default"] is False  # type: ignore[index]
    await h.close()


@scenario
async def test_two_inputs_in_one_step_are_routed_each_but_sampled_once(tmp_path: Path) -> None:
    h, provider = await start(tmp_path, 1)
    await h.input("prove it")
    await h.input("hi")
    await h.settle()  # each input woke the cursor, which rested again: auto-step is off
    await h.step()
    await h.settle()
    assert used(provider) == ["cheap"], "the last input's route, for both"
    assert (
        'custom route {"model": "think", "why": "/(?i)\\\\b(prove|derive)\\\\b/", '
        '"was": "main", "on": "line"}'
    ) in story(h)
    await h.close()


@scenario
async def test_a_later_gate_that_refuses_the_input_leaves_the_routers_nodes_behind(
    tmp_path: Path,
) -> None:
    class Refuses:
        name = "refuses"

        async def pre_input(self, cursor: Any, subject: Any) -> str | None:
            return "not today"

    h = await Harness.create(
        tmp_path,
        config=model_config("main"),
        provider=FakeProvider([]),
        extensions=[shipped("router"), Refuses()],
        catalog=catalog(),
    )
    await say_to(h, "prove it")
    assert "not today" in h.notices()
    assert [line.split()[0] for line in story(h)] == [
        "Core",
        "Core",
        "System",
        "Extension",
        "custom",
    ]
    assert not [n for n in h.nodes() if isinstance(n.body, Body.User)], "no input was delivered"
    await h.close()


# One turn, or until told otherwise


@scenario
async def test_once_puts_the_branch_back_after_the_turns_last_reply(tmp_path: Path) -> None:
    provider = FakeProvider(
        [Reply([Part.Call("c", "t", "{}")], Stop.Tools), say("done"), say("ok")]
    )
    h = await Harness.create(
        tmp_path,
        config=model_config("main"),
        provider=provider,
        tools=[FakeTool("t", "result")],
        extensions=[shipped("router")],
        catalog=catalog(once=True),
    )
    await say_to(h, "prove it")
    assert used(provider) == ["think", "think"], "a tool batch is the same turn"
    assert story(h)[-3:] == ["Results", "assistant", 'Extension config {"model": "main"}']
    await say_to(h, "tell me a long story about the sea")
    assert used(provider) == ["think", "think", "main"]
    assert len([line for line in story(h) if "config" in line]) == 4, "unset root, root, go, back"
    await h.close()


@scenario
async def test_once_puts_a_line_that_had_no_model_back_on_none(tmp_path: Path) -> None:
    provider = FakeProvider([say("done"), say("again")])
    h = await Harness.create(
        tmp_path,
        provider=provider,
        extensions=[shipped("router")],
        catalog=catalog(once=True),
        unconfigured=True,
    )
    await say_to(h, "prove it")
    assert story(h) == [
        "Core config None",
        "System",
        'Extension config {"model": "think"}',
        'custom route {"model": "think", "why": "/(?i)\\\\b(prove|derive)\\\\b/", '
        '"was": null, "on": "line"}',
        "user 'prove it'",
        "assistant",
        'Extension config {"model":null}',
    ], "back to no model: a Config that clears the one the router set"
    await say_to(h, "tell me a long story about the sea")
    assert used(provider) == ["think", "main"], "the next turn is routed from no model again"
    assert story(h)[-1] == 'Extension config {"model":null}'
    await h.close()


@scenario
async def test_once_puts_back_a_route_of_an_earlier_turn_when_turned_on_later(
    tmp_path: Path,
) -> None:
    h, provider = await start(tmp_path, 2, **NARROW)
    await say_to(h, "prove it")  # no `once`: the route stays
    await h.configure("router", {"once": True})
    await say_to(h, "tell me more about it")
    assert used(provider) == ["think", "think"]
    assert story(h)[-1] == 'Extension config {"model": "main"}', "the route is put back now"
    await h.close()


@scenario
async def test_once_puts_back_nothing_where_something_else_changed_the_model(
    tmp_path: Path,
) -> None:
    h, provider = await start(tmp_path, 3, **NARROW)
    await say_to(h, "prove it")
    await h.run("model", {"model": "coder"})
    await h.settle()
    await h.configure("router", {"once": True})
    await say_to(h, "tell me more about it")
    await h.run("model", {"model": "think"})  # the routed model again, but set by /model
    await h.settle()
    await say_to(h, "and the rest of it")
    assert used(provider) == ["think", "coder", "think"]
    assert story(h)[-1] == "assistant", "the router did not set the model in force: no restore"
    assert len(routers(h)) == 2, "the route's two nodes, and nothing since"
    await h.close()


@scenario
async def test_once_puts_back_nothing_for_a_route_node_that_records_nothing(
    tmp_path: Path,
) -> None:
    """A session written before `route` nodes said what they replaced."""

    class OldRoute:
        name = "old_route"

        def __init__(self) -> None:
            self.commands = (self.old,)

        async def old(self, cursor: Cursor) -> None:
            """Write a route as the router once did."""
            cursor.set_model(Model("think"))
            cursor.write(Body.Custom("route", json.dumps({"model": "think", "why": "/prove/"})))

    provider = FakeProvider([say("done")])
    h = await Harness.create(
        tmp_path,
        config=model_config("main"),
        provider=provider,
        extensions=[shipped("router"), OldRoute()],
        catalog=catalog(**NARROW, once=True),
    )
    await h.run("old")
    await h.settle()
    await say_to(h, "tell me more about it")
    assert used(provider) == ["think"]
    assert story(h)[-1] == "assistant", "nothing recorded, so nothing to put back"
    await h.close()


@scenario
async def test_a_sticky_route_on_a_line_following_cursor_stays_on_its_line(
    tmp_path: Path,
) -> None:
    h, provider = await start(tmp_path, 2, **NARROW)
    await say_to(h, "prove it")
    await h.go_to(system(h))
    await h.settle()
    await say_to(h, "start over somewhere else")
    assert used(provider) == ["think", "main"], "the route belongs to the line it was written on"
    await h.close()


# A cursor with its own model (`/cursor_model`, D39 section 3)


async def with_own_model(
    tmp_path: Path, replies: int, **options: object
) -> tuple[Harness, FakeProvider]:
    """Session model `main`; the cursor's own model `coder`; `prove` routes to `think`."""
    h, provider = await start(tmp_path, replies, **{**NARROW, **options})
    await h.run("cursor_model", {"model": "coder"})
    await h.settle()
    return h, provider


def system(h: Harness) -> int:
    return next(n.id for n in h.nodes() if isinstance(n.body, Body.System))


def route(model: str, why: str, was: str) -> str:
    return f'custom route {{"model": "{model}", "why": "{why}", "was": "{was}", "on": "cursor"}}'


@scenario
async def test_a_cursor_with_its_own_model_is_routed_on_its_reference_and_once_puts_it_back(
    tmp_path: Path,
) -> None:
    h, provider = await with_own_model(tmp_path, 4, once=True)
    await say_to(h, "prove it")
    await say_to(h, "tell me more about it")
    await say_to(h, "!think and again")
    await say_to(h, "and the rest of it")
    assert used(provider) == ["think", "coder", "think", "coder"]
    assert own(h) == [
        'config {"model":"coder"}',
        'config {"model":"think"}',
        route("think", "/prove/", "coder"),
        'config {"model":"coder"}',
        'config {"model":"think"}',
        route("think", "prefix", "coder"),
        'config {"model":"coder"}',
    ]
    assert routers(h) == [], "nothing on the line: the session's model is as it was"
    assert h.notices() == ["now on think (/prove/)", "now on think (prefix)"]
    await h.close()


@scenario
async def test_a_sticky_route_on_a_cursor_with_its_own_model_follows_the_cursor(
    tmp_path: Path,
) -> None:
    h, provider = await with_own_model(tmp_path, 3)
    await say_to(h, "prove it")
    await say_to(h, "tell me more about it")
    await h.go_to(system(h))
    await h.settle()
    await say_to(h, "start over somewhere else")
    assert used(provider) == ["think", "think", "think"]
    assert own(h) == [
        'config {"model":"coder"}',
        'config {"model":"think"}',
        route("think", "/prove/", "coder"),
    ]
    assert routers(h) == []
    await h.close()


@scenario
async def test_once_puts_back_nothing_where_the_cursors_own_model_was_changed(
    tmp_path: Path,
) -> None:
    h, provider = await with_own_model(tmp_path, 2)
    await say_to(h, "prove it")
    await h.run("cursor_model", {"model": "main"})
    await h.settle()
    await h.configure("router", {"once": True})
    await say_to(h, "tell me more about it")
    assert used(provider) == ["think", "main"]
    assert own(h)[-1] == 'config {"model":"main"}', "nothing appended after /cursor_model"
    await h.close()


@scenario
async def test_an_abort_in_the_tool_phase_leaves_the_branch_on_the_routed_model(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([Reply([Part.Call("c", "t", "{}")], Stop.Tools)])
    h = await Harness.create(
        tmp_path,
        config=model_config("main"),
        provider=provider,
        tools=[FakeTool("t", "result", gate=Gate())],
        extensions=[shipped("router")],
        catalog=catalog(once=True),
    )
    await h.send("prove it")
    await h.settle()
    await h.abort()
    await h.settle()
    assert story(h)[-3:] == ["user 'prove it'", "assistant", "Results"], "no reply, so no restore"
    assert [line for line in story(h) if "config" in line][
        -1
    ] == 'Extension config {"model": "think"}'
    await h.close()


@scenario
async def test_routing_survives_a_reload_because_it_is_in_the_tree(tmp_path: Path) -> None:
    h, _ = await start(tmp_path, 1)
    await say_to(h, "hi")
    await h.close()
    provider = FakeProvider([say("again")])
    h = await Harness.load(
        tmp_path, provider=provider, extensions=[shipped("router")], catalog=catalog()
    )
    before = len(h.nodes())
    await say_to(h, "hi")
    assert used(provider) == ["cheap"]
    assert len(h.nodes()) == before + 2, "already on cheap: only the user and assistant nodes"
    await h.close()


# The options


@scenario
async def test_the_table_is_checked_when_it_is_configured(tmp_path: Path) -> None:
    h, _ = await start(tmp_path, 0)
    with pytest.raises(ConfigError, match="same length"):
        await h.configure("router", {"when": ["a"], "use": []})
    with pytest.raises(ConfigError, match=r"pattern '\(': "):
        await h.configure("router", {"when": ["("], "use": ["main"]})
    with pytest.raises(ConfigError, match="configured model, not 'gpt-9'"):
        await h.configure("router", {"when": ["a"], "use": ["gpt-9"]})
    await h.configure("router", {"when": ["x"], "use": ["coder"]})
    await h.close()


# A chat line client over the same extension


@scenario
@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows: the example imports readline, which Python on Windows does not have",
)
async def test_a_chat_line_client_shows_the_notice_and_takes_the_command(tmp_path: Path) -> None:
    chat = load_chat()
    h, provider = await start(tmp_path, 2)
    client = await h.connect("chat:line", watching=[h.cursor])
    screen: list[str] = []

    async def never(prompt: str) -> str:
        raise AssertionError(f"asked for {prompt}")

    window = chat.Chat(client, h.cursor, screen.append, never)
    await window.refresh()
    listener = asyncio.ensure_future(window.listen())
    await window.line("/")
    assert "/route <mode>  Turn the router's table on or off on this branch.\n" in "".join(screen)
    await window.line("/route off")
    await window.finished()
    await h.settle()
    await window.line("prove it")  # off: no notice
    await h.settle()
    await window.line("!think prove it")
    await h.settle()
    assert "[routing off]" in "".join(screen)
    assert "[now on think (prefix)]" in "".join(screen)
    assert used(provider) == ["main", "think"]
    listener.cancel()
    await client.close()
    await h.close()
