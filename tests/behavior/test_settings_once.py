"""A `Config` is a value, written once under a node (D39 sections 1 and 3), wherever it is written:
`Cursor.set_model` and `Cursor.set_options`, `/config`, the router, compaction's summarizer, and
the line rewrites (compaction, prune, `/clear`), whose leading settings reuse an equal `Config`
child instead of a copy. No point of the tree gets two equal `Config` children."""

import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from fakes import FAKE_MODEL, FAKE_PROVIDER, Fail, FakeProvider, FakeTool, Reply
from harness import Harness, say, scenario
from shipped import shipped
from test_compaction import bill
from test_prune import conversation
from test_router import catalog as router_catalog

from tau import (
    Body,
    CommandFailed,
    Compaction,
    Cursor,
    Model,
    ModelCatalog,
    Node,
    Prune,
    model_config,
    read_models,
)

CHEAP = "cheap"


def two_models(extensions: dict[str, object] | None = None) -> ModelCatalog:
    models = {
        n: {"model": n, "provider": FAKE_PROVIDER, "context_window": 40_000}
        for n in (FAKE_MODEL, CHEAP)
    }
    return read_models(cli={"models": models, "extensions": extensions or {}})


@dataclass(frozen=True)
class Options:
    size: int = 1


def pick(cursor: Cursor, name: str) -> str:
    """Set this branch's model; say the node the cursor stands on."""
    return str(cursor.set_model(Model(name)))


def tune(cursor: Cursor, size: int) -> str:
    """Set this extension's size; say the node the cursor stands on."""
    return str(cursor.set_options(size=size))


class Picker:
    name = "picker"
    options = Options
    commands = (pick, tune)


def at(h: Harness) -> int:
    return h.session.cursor(h.cursor).at


def config_children(h: Harness, parent: int) -> list[Node]:
    tree = h.session.tree
    return [n for c in tree.children(parent) if isinstance((n := tree.node(c)).body, Body.Config)]


def settings(node: Node) -> object:
    assert isinstance(node.body, Body.Config)
    data = node.body.config.data
    return None if data is None else json.loads(data)


async def picker(tmp_path: Path) -> Harness:
    h = await Harness.create(
        tmp_path, provider=FakeProvider([say("r")]), catalog=two_models(), extensions=[Picker()]
    )
    await h.settle()
    return h


async def run(h: Harness, command: str, **args: object) -> str | None:
    out = await h.run(command, args)
    await h.settle()
    return out


@scenario
async def test_set_model_to_the_model_in_force_writes_nothing(tmp_path: Path) -> None:
    h = await picker(tmp_path)
    here, nodes = at(h), len(h.nodes())
    assert await run(h, "pick", name=FAKE_MODEL) == str(here)
    assert len(h.nodes()) == nodes, "the line is on it already"
    assert at(h) == here
    await h.close()


@scenario
async def test_set_model_moves_to_an_equal_config_child(tmp_path: Path) -> None:
    h = await picker(tmp_path)
    here, nodes = at(h), len(h.nodes())
    written = await run(h, "pick", name=CHEAP)
    assert len(h.nodes()) == nodes + 1
    assert settings(h.session.tree.node(at(h))) == {"model": CHEAP}
    assert h.session.tree.node(at(h)).body.config.data == '{"model":"cheap"}', "canonical"  # type: ignore[union-attr]
    await h.go_to(here)
    await h.settle()
    assert await run(h, "pick", name=CHEAP) == written
    assert len(h.nodes()) == nodes + 1, "an equal Config child is stood on"
    assert str(at(h)) == written
    assert h.equal_config_children() == []
    await h.close()


@scenario
async def test_set_options_writes_once(tmp_path: Path) -> None:
    h = await picker(tmp_path)
    here, nodes = at(h), len(h.nodes())
    written = await run(h, "tune", size=4)
    assert len(h.nodes()) == nodes + 1
    assert await run(h, "tune", size=4) == written, "the settings in force say it already"
    assert len(h.nodes()) == nodes + 1
    await h.go_to(here)
    await h.settle()
    assert await run(h, "tune", size=4) == written, "an equal Config child is stood on"
    assert len(h.nodes()) == nodes + 1
    assert str(at(h)) == written
    assert await run(h, "tune", size=5) != written
    assert len(h.nodes()) == nodes + 2
    assert h.equal_config_children() == []
    await h.close()


@scenario
async def test_config_twice_with_the_same_value_writes_one_node(tmp_path: Path) -> None:
    h = await picker(tmp_path)
    here, nodes = at(h), len(h.nodes())
    await h.configure("picker", {"size": 3})
    await h.settle()
    written = at(h)
    await h.configure("picker", {"size": 3})
    await h.settle()
    assert len(h.nodes()) == nodes + 1
    assert at(h) == written
    await h.go_to(here)
    await h.settle()
    await h.configure("picker", {"size": 3})
    await h.settle()
    assert len(h.nodes()) == nodes + 1, "an equal Config child is stood on"
    assert at(h) == written
    assert h.equal_config_children() == []
    await h.close()


@scenario
async def test_a_route_again_from_one_node_to_one_model_shares_its_config(tmp_path: Path) -> None:
    provider = FakeProvider([say("one"), say("two"), say("three")])
    h = await Harness.create(
        tmp_path,
        config=model_config("main"),
        provider=provider,
        extensions=[shipped("router")],
        catalog=router_catalog(once=True),
    )
    await h.settle()
    start = at(h)
    for text in ("prove it", "derive it"):
        await h.go_to(start)
        await h.settle()
        await h.send(text)
        await h.settle()
        assert settings(h.session.tree.node(at(h))) == {"model": "main"}, "once put it back"
    (routed,) = config_children(h, start)
    assert settings(routed) == {"model": "think"}
    routes = h.session.tree.children(routed.id)
    assert len(routes) == 2, "each route is an event: one node each, under the shared Config"
    assert h.equal_config_children() == []
    await h.send("tell me a long story about the sea")
    await h.settle()
    assert [r.model.model for r in provider.requests] == ["reason-1", "reason-1", "main-1"]
    await h.close()


def edge(*then: Reply | Fail) -> list[Reply | Fail]:
    """Three turns that bill 25,020 tokens, then what the summarizer and later turns get."""
    return [
        bill("one", 1000, 8000),
        bill("two", 9010, 8000, 1000),
        bill("three", 17_020, 8000, 9010),
        *then,
    ]


async def compacting(tmp_path: Path, replies: list[Reply | Fail], **options: object) -> Harness:
    compaction = {"reserve": 2000, "soft": 36_000, "keep": 1000, **options}
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(replies),
        extensions=[Compaction()],
        catalog=two_models({"compaction": compaction}),
    )
    await h.settle()
    return h


async def a_model_after_the_system_prompt(h: Harness) -> int:
    """`/model cheap` before anything is said: its `Config` hangs under the `System` node."""
    await run(h, "model", model=CHEAP)
    chosen = at(h)
    assert isinstance(
        h.session.tree.node(h.session.tree.node(chosen).parent or 0).body, Body.System
    )
    return chosen


def the_new_line_reuses(h: Harness, chosen: int, old_child: int) -> None:
    """The rewritten line runs through `chosen` itself, not a copy of it, beside the old line."""
    walk = h.session.tree.walk(at(h))
    assert walk[3].id == chosen
    assert walk[3].copied_from is None, "a reused setting gains no copy mark"
    assert walk[4].parent == chosen
    assert old_child in h.session.tree.children(chosen), "the old line is still there beside it"
    parent = h.session.tree.node(chosen).parent
    assert parent is not None
    assert [n.id for n in config_children(h, parent)] == [chosen]
    assert h.equal_config_children() == []


@scenario
async def test_compact_hangs_the_new_line_under_the_leading_setting_it_reuses(
    tmp_path: Path,
) -> None:
    h = await compacting(tmp_path, edge(bill("Goal: finish.", 25_100, 50)))
    chosen = await a_model_after_the_system_prompt(h)
    for text in ("go 1", "go 2", "go 3"):
        await h.send(text)
        await h.settle()
    (old_child,) = h.session.tree.children(chosen)
    out = await run(h, "compact")
    assert out is not None
    assert out.startswith("compacted"), out
    the_new_line_reuses(h, chosen, old_child)
    await h.close()


@scenario
async def test_a_retried_compact_leaves_one_summarizer_config(tmp_path: Path) -> None:
    replies = edge(Fail("the server fell over"), bill("Goal: finish.", 25_100, 50))
    h = await compacting(tmp_path, replies, model=CHEAP)
    for text in ("go 1", "go 2", "go 3"):
        await h.send(text)
        await h.settle()
    tip = at(h)
    with pytest.raises(CommandFailed, match="the server fell over"):
        await h.run("compact")
    await h.settle()
    assert at(h) == tip
    out = await run(h, "compact")
    assert out is not None
    assert out.startswith("compacted"), out
    summarizers = [n for n in config_children(h, tip) if settings(n) == {"model": CHEAP}]
    assert len(summarizers) == 1, "the retry's summarizer stands on the first one's Config"
    assert h.equal_config_children() == []
    await h.close()


@scenario
async def test_prune_hangs_the_new_line_under_the_leading_setting_it_reuses(
    tmp_path: Path,
) -> None:
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(conversation()),
        tools=[FakeTool("work", "the result is long enough to see")],
        extensions=[Prune()],
        catalog=two_models(),
    )
    await h.settle()
    chosen = await a_model_after_the_system_prompt(h)
    h.session.set_auto(h.cursor, True)
    for text in ("task one", "task two", "task three", "task four"):
        await h.send(text)
        await h.settle()
    (old_child,) = h.session.tree.children(chosen)
    out = await run(h, "prune")
    assert out is not None
    assert out.startswith("pruned"), out
    the_new_line_reuses(h, chosen, old_child)
    await h.close()


@scenario
async def test_clear_hangs_the_new_line_under_the_leading_setting_it_reuses(
    tmp_path: Path,
) -> None:
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider([say("one")]),
        extensions=[shipped("session")],
        catalog=two_models(),
    )
    await h.settle()
    chosen = await a_model_after_the_system_prompt(h)
    await h.send("hello")
    await h.settle()
    (old_child,) = h.session.tree.children(chosen)
    out = await run(h, "clear")
    assert out is not None
    assert out.startswith("cleared"), out
    the_new_line_reuses(h, chosen, old_child)
    await h.close()
