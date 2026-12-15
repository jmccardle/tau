"""A cursor's own config (D39 section 3): `/cursor_model` sets it on the cursor's reference, and
the cursor places it on its line before it samples. `/cursor_model none` clears its model alone,
so its hooks and other settings stay. `/model` follows the same steps: nothing is
written where the line already has the config, and an equal `Config` child is stood on."""

import json
from pathlib import Path

import pytest
from fakes import FAKE_MODEL, FAKE_PROVIDER, FakeProvider
from harness import Harness, say, scenario
from test_hook_state import reference_walk, told
from test_jobs_edges import script

from tau import (
    Author,
    Body,
    CodeMode,
    Config,
    Cursor,
    Ending,
    ModelCatalog,
    StepLimit,
    read_models,
)

CHEAP = "cheap"
OTHER = "other"


def three_models() -> ModelCatalog:
    names = (FAKE_MODEL, CHEAP, OTHER)
    return read_models(cli={"models": {n: {"model": n, "provider": FAKE_PROVIDER} for n in names}})


async def start(tmp_path: Path, replies: int = 8, *, unconfigured: bool = False) -> Harness:
    h = await Harness.create(
        tmp_path,
        catalog=three_models(),
        provider=FakeProvider([say(f"r{i}") for i in range(replies)]),
        unconfigured=unconfigured,
    )
    await h.settle()
    return h


def settings(body: Body) -> str | None:
    """The model a `Config` body names (`unset` for an unset one), else `None`."""
    if not isinstance(body, Body.Config):
        return None
    data = body.config.data
    return "unset" if data is None else json.loads(data).get("model")


def placed(h: Harness) -> list[tuple[int, int | None, str]]:
    """Every `Config` node that names a model: id, parent, and the model."""
    return [
        (n.id, n.parent, m)
        for n in h.nodes()
        if (m := settings(n.body)) is not None and m != "unset"
    ]


def models_asked(h: Harness) -> list[str]:
    return [r.model.model for r in h.provider.requests]


def children(h: Harness, parent: int) -> list[int]:
    return h.session.tree.children(parent)


async def command(h: Harness, name: str, model: str | None, cursor: int | None = None) -> None:
    await h.run(name, {"model": model}, cursor)
    await h.settle()


async def ask(h: Harness, text: str, cursor: int | None = None) -> None:
    await h.send(text, cursor)
    await h.settle()
    assert (await h.view(cursor)).ending == Ending.Done()


@scenario
async def test_an_overriding_cursors_first_reply_at_a_place_is_preceded_by_one_config(
    tmp_path: Path,
) -> None:
    h = await start(tmp_path)
    await command(h, "cursor_model", CHEAP)
    before = len(h.nodes())
    await ask(h, "one")
    first = placed(h)[-1]
    assert first[2] == CHEAP
    assert first[0] >= before
    after_first = len(placed(h))
    await ask(h, "two")
    assert len(placed(h)) == after_first, "its second reply there adds no Config"
    assert models_asked(h) == [CHEAP, CHEAP]
    await h.close()


@scenario
async def test_a_move_and_cursor_model_alone_make_no_model_request(tmp_path: Path) -> None:
    h = await start(tmp_path)
    await command(h, "cursor_model", CHEAP)
    await h.go_to(0)
    await h.settle()
    assert h.provider.requests == []
    assert [m for _, _, m in placed(h)] == [FAKE_MODEL, CHEAP]
    await h.close()


@scenario
async def test_regenerating_from_the_same_node_reuses_the_config_child(tmp_path: Path) -> None:
    h = await start(tmp_path)
    await command(h, "cursor_model", CHEAP)
    await ask(h, "question")
    user = next(n.id for n in h.nodes() if isinstance(n.body, Body.User))
    node = next(p[0] for p in placed(h) if p[0] > user)
    await h.go_to(user)
    await h.settle()
    await h.step()
    await h.settle()
    assert [p for p in placed(h) if p[0] > user] == [(node, user, CHEAP)]
    assert len(children(h, node)) == 2, "the two replies are siblings under one Config"
    await h.close()


@scenario
async def test_two_cursors_with_one_override_at_a_node_share_the_config_child(
    tmp_path: Path,
) -> None:
    h = await start(tmp_path)
    at = h.session.append(h.session.cursor(h.cursor).at, Body.User("q"), Author.Tools(), 0)
    a, b, c = [await h.client.open(at) for _ in range(3)]
    await h.settle()
    for cursor, model in ((a, CHEAP), (b, CHEAP), (c, OTHER)):
        await command(h, "cursor_model", model, cursor)
    for cursor in (a, b, c):
        await h.step(cursor)
        await h.settle()
    under = [p for p in placed(h) if p[1] == at]
    assert sorted(m for _, _, m in under) == [CHEAP, OTHER], "equal overrides share, others differ"
    await h.close()


@scenario
async def test_a_plain_cursor_afterwards_uses_the_placed_config(tmp_path: Path) -> None:
    h = await start(tmp_path)
    await command(h, "cursor_model", CHEAP)
    await ask(h, "one")
    other = await h.client.open(h.session.cursor(h.cursor).at)
    await h.settle()
    await ask(h, "two", other)
    assert models_asked(h) == [CHEAP, CHEAP]
    await h.close()


@scenario
async def test_an_overriding_cursor_samples_under_an_unset_root_and_a_plain_one_fails(
    tmp_path: Path,
) -> None:
    h = await start(tmp_path, unconfigured=True)
    plain = await h.client.open(h.session.cursor(h.cursor).at)
    await h.settle()
    await h.send("plain", plain)
    await h.settle()
    failure = (await h.view(plain)).ending
    assert failure == Ending.Failed(
        "no model is configured: the Config at node 0 is unset; /model sets one "
        "(`--model NAME` or the `default_model` setting starts with one)"
    )
    assert h.provider.requests == []
    await command(h, "cursor_model", CHEAP)
    await ask(h, "mine")
    assert models_asked(h) == [CHEAP]
    await h.close()


@scenario
async def test_the_override_travels_with_the_cursor(tmp_path: Path) -> None:
    h = await start(tmp_path)
    await command(h, "cursor_model", CHEAP)
    await ask(h, "one")
    system = 1
    await h.go_to(system)
    count = len(placed(h))
    await ask(h, "elsewhere")
    assert len(placed(h)) == count + 1
    _, parent, model = placed(h)[-1]
    assert model == CHEAP
    assert parent is not None
    assert h.session.tree.node(parent).parent == system, "it follows the new message"
    assert models_asked(h) == [CHEAP, CHEAP]
    await h.close()


@scenario
async def test_cursor_model_twice_with_one_model_adds_no_node_and_a_b_a_makes_three(
    tmp_path: Path,
) -> None:
    h = await start(tmp_path)
    await command(h, "cursor_model", CHEAP)
    once = len(h.nodes())
    await command(h, "cursor_model", CHEAP)
    assert len(h.nodes()) == once
    await command(h, "cursor_model", OTHER)
    await command(h, "cursor_model", CHEAP)
    reference = h.session.cursor(h.cursor).reference
    assert reference is not None
    walk = [settings(n.body) for n in h.session.tree.walk(reference)]
    assert [m for m in walk if m is not None] == ["unset", FAKE_MODEL, "unset", CHEAP, OTHER, CHEAP]
    await h.close()


@scenario
async def test_cursor_model_refuses_a_model_the_catalog_lacks(tmp_path: Path) -> None:
    h = await start(tmp_path)
    nodes = len(h.nodes())
    with pytest.raises(ValueError, match=r"configured model, not 'nope'"):
        await command(h, "cursor_model", "nope")
    assert len(h.nodes()) == nodes
    assert h.session.cursor(h.cursor).reference is None
    await h.close()


@scenario
async def test_model_writes_nothing_on_the_line_and_stands_on_an_equal_child(
    tmp_path: Path,
) -> None:
    h = await start(tmp_path)
    start_at = h.session.cursor(h.cursor).at
    nodes = len(h.nodes())
    await command(h, "model", FAKE_MODEL)
    assert len(h.nodes()) == nodes, "the line is on it already"
    await command(h, "model", CHEAP)
    assert len(h.nodes()) == nodes + 1
    await h.go_to(start_at)
    await h.settle()
    await command(h, "model", CHEAP)
    assert len(h.nodes()) == nodes + 1, "an equal Config child is stood on"
    assert settings(h.session.tree.node(h.session.cursor(h.cursor).at).body) == CHEAP
    await h.close()


@scenario
async def test_settings_equal_in_another_key_order_are_equal(tmp_path: Path) -> None:
    h = await start(tmp_path)
    at = h.session.cursor(h.cursor).at
    other = await h.client.open(at)
    written = h.session.append(
        at,
        Body.Config(Config('{ "extensions": {}, "model": "cheap" }')),
        h.session.tree.node(at).by,
        0,
    )
    await h.settle()
    await command(h, "cursor_model", CHEAP, other)
    await h.send("go", other)
    await h.settle()
    assert [p for p in placed(h) if p[1] == at] == [(written, at, CHEAP)]
    await h.close()


@scenario
async def test_the_override_survives_a_restart(tmp_path: Path) -> None:
    h = await start(tmp_path)
    await command(h, "cursor_model", CHEAP)
    await h.settle()
    await h.close()
    again = await Harness.load(
        tmp_path, catalog=three_models(), provider=FakeProvider([say("back")])
    )
    await ask(again, "after")
    assert models_asked(again) == [CHEAP]
    await again.close()


def line_configs(h: Harness) -> list[Body]:
    """The `Config` bodies on the walk of the cursor's node, root first."""
    walk = h.session.tree.walk(h.session.cursor(h.cursor).at)
    return [n.body for n in walk if isinstance(n.body, Body.Config)]


async def read_limit(cursor: Cursor) -> str:
    """The step limit in force where the cursor stands."""
    return str(cursor.options_of("step_limit").limit)


class Reader:
    name = "reader"
    commands = (read_limit,)


async def with_limit(tmp_path: Path) -> Harness:
    h = await Harness.create(
        tmp_path,
        catalog=three_models(),
        provider=FakeProvider([say(f"r{i}") for i in range(4)]),
        extensions=[StepLimit(), Reader()],
    )
    await h.configure("step_limit", {"limit": 7})
    await h.settle()
    return h


@scenario
async def test_an_override_the_line_already_says_writes_nothing_after_an_unrelated_option(
    tmp_path: Path,
) -> None:
    """The line says model fake, then a later node sets an option: the settings in force are
    the same with or without the cursor's, so no node is placed."""
    h = await with_limit(tmp_path)
    await command(h, "cursor_model", FAKE_MODEL)
    before = line_configs(h)
    await ask(h, "go")
    assert line_configs(h) == before
    assert models_asked(h) == [FAKE_MODEL]
    await h.close()


@scenario
async def test_a_model_only_override_keeps_the_options_of_the_line_it_stands_on(
    tmp_path: Path,
) -> None:
    h = await with_limit(tmp_path)
    await command(h, "cursor_model", CHEAP)
    await ask(h, "go")
    reply = h.session.tree.node(h.session.cursor(h.cursor).at)
    assert reply.parent is not None
    node = h.session.tree.node(reply.parent)
    assert isinstance(node.body, Body.Config)
    assert node.body.config.data == '{"model":"cheap"}', "just the cursor's settings, canonical"
    assert models_asked(h) == [CHEAP]
    assert await h.run("read_limit") == "7"
    await h.close()


@scenario
async def test_a_redundant_model_after_an_unrelated_option_writes_nothing(tmp_path: Path) -> None:
    h = await with_limit(tmp_path)
    nodes = len(h.nodes())
    await command(h, "model", FAKE_MODEL)
    assert len(h.nodes()) == nodes, "the line's merged settings say it already"
    await command(h, "model", CHEAP)
    assert len(h.nodes()) == nodes + 1
    await command(h, "model", CHEAP)
    assert len(h.nodes()) == nodes + 1
    await h.close()


@scenario
async def test_the_configs_this_writes_are_canonical_text(tmp_path: Path) -> None:
    h = await start(tmp_path)
    await command(h, "model", CHEAP)
    data = [n.body.config.data for n in h.nodes()[3:] if isinstance(n.body, Body.Config)]
    assert data == ['{"model":"cheap"}']
    await h.close()


def after(h: Harness, cursor: int, node: int) -> list[str | None]:
    """The data of the `Config` nodes on the cursor's line below `node`."""
    walk = h.session.tree.walk(h.session.cursor(cursor).at)
    below = walk[[n.id for n in walk].index(node) + 1 :]
    return [n.body.config.data for n in below if isinstance(n.body, Body.Config)]


@scenario
async def test_a_setting_of_another_kind_than_the_lines_is_placed(tmp_path: Path) -> None:
    """`true` is not `1`: a cursor whose own settings say `flag: 1` where its line says `flag:
    true` is not on settings the line already has, so a `Config` holding them is placed."""
    h = await start(tmp_path)
    at = h.session.cursor(h.cursor).at
    by = h.session.tree.node(at).by

    def config(text: str | None, under: int) -> int:
        return h.session.append(under, Body.Config(Config(text)), by, 0)

    line = config('{"extensions":{"x":{"flag":true}}}', at)
    unset = config(None, at)
    own = config('{"extensions":{"x":{"flag":1}}}', unset)
    other = await h.client.open(line)
    await h.client.set_reference(other, own)
    await ask(h, "go", other)
    assert after(h, other, line) == ['{"extensions":{"x":{"flag":1}}}']
    await h.close()


@scenario
async def test_a_setting_equal_to_the_lines_in_another_key_order_is_not_placed(
    tmp_path: Path,
) -> None:
    h = await start(tmp_path)
    at = h.session.cursor(h.cursor).at
    by = h.session.tree.node(at).by

    def config(text: str | None, under: int) -> int:
        return h.session.append(under, Body.Config(Config(text)), by, 0)

    line = config('{"extensions":{"x":{"a":1.0,"b":[1,true]}}}', at)
    unset = config(None, at)
    own = config('{"extensions":{"x":{"b":[1,true],"a":1.0}}}', unset)
    other = await h.client.open(line)
    await h.client.set_reference(other, own)
    await ask(h, "go", other)
    assert after(h, other, line) == [], "nothing placed: the line says it already"
    await h.close()


@scenario
async def test_cursor_model_none_makes_the_cursor_follow_its_line_again(tmp_path: Path) -> None:
    h = await start(tmp_path)
    await command(h, "cursor_model", CHEAP)
    await ask(h, "one")
    assert models_asked(h) == [CHEAP]
    await command(h, "cursor_model", None)
    await command(h, "model", OTHER)
    configs = len(placed(h))
    await ask(h, "two")
    assert models_asked(h) == [CHEAP, OTHER], "the line's model, not the override"
    assert len(placed(h)) == configs, "no Config naming the old override is placed"
    await h.close()


@scenario
async def test_cursor_model_none_twice_writes_nothing_and_a_model_works_again(
    tmp_path: Path,
) -> None:
    h = await start(tmp_path)
    await command(h, "cursor_model", None)
    await command(h, "cursor_model", CHEAP)
    await command(h, "cursor_model", None)
    nodes, reference = len(h.nodes()), h.session.cursor(h.cursor).reference
    await command(h, "cursor_model", None)
    assert len(h.nodes()) == nodes
    assert h.session.cursor(h.cursor).reference == reference
    await command(h, "cursor_model", CHEAP)
    await ask(h, "go")
    assert models_asked(h) == [CHEAP]
    await h.close()


@scenario
async def test_cursor_model_none_on_a_cursor_with_no_reference_writes_nothing(
    tmp_path: Path,
) -> None:
    h = await start(tmp_path)
    nodes = len(h.nodes())
    await command(h, "cursor_model", None)
    assert len(h.nodes()) == nodes
    assert h.session.cursor(h.cursor).reference is None
    await h.close()


# /cursor_model none clears the model alone

ASKS_OR_PONGS = """
def ponger(messages):
    if messages[-1]["text"] == "ping":
        return "pong"

pre_sample(ponger)
"""


@scenario
async def test_cursor_model_none_keeps_the_cursors_hook_and_clears_only_its_model(
    tmp_path: Path,
) -> None:
    h = await Harness.create(
        tmp_path,
        catalog=three_models(),
        provider=FakeProvider(
            [script(ASKS_OR_PONGS), say("installed"), say("cheap says"), say("fake says")]
        ),
        extensions=[CodeMode()],
    )
    await h.send("install")
    await h.settle()
    installed = h.session.cursor(h.cursor).at
    await h.run("cursor_model", {"model": CHEAP})
    await h.settle()
    assert await told(h, "ask", h.cursor) == ("model", "cheap says")
    await h.run("cursor_model", {"model": None})
    await h.go_to(installed)  # off the line its override was placed on
    await h.settle()
    end = reference_walk(h, h.cursor)[-1].body
    assert isinstance(end, Body.Config)
    assert end.config.data == '{"model":null}', "the model alone is cleared, as a value"
    assert await told(h, "ping", h.cursor) == ("hook", "pong"), "the hook is kept"
    assert await told(h, "ask", h.cursor) == ("model", "fake says")
    assert [r.model.model for r in h.provider.requests] == [
        FAKE_MODEL,
        FAKE_MODEL,
        CHEAP,
        FAKE_MODEL,
    ]
    nodes = len(h.session.tree)
    await h.run("cursor_model", {"model": None})
    await h.settle()
    assert len(h.session.tree) == nodes, "cleared already: nothing is written"
    await h.close()


@scenario
async def test_cursor_model_none_keeps_the_cursors_other_settings(tmp_path: Path) -> None:
    """The cursor's own settings name a model and an option; after `/cursor_model none` its
    settings are the option alone, placed on its line before it samples. (A line its model was
    placed on keeps that model, as any line keeps its `Config`: the cursor is moved off it.)"""
    h = await Harness.create(
        tmp_path, catalog=three_models(), provider=FakeProvider([say("one"), say("two")])
    )
    at = h.session.cursor(h.cursor).at
    by = h.session.tree.node(at).by
    unset = h.session.append(at, Body.Config(Config(None)), by, 0)
    own = '{"extensions":{"x":{"flag":true}},"model":"cheap"}'
    mine = h.session.append(unset, Body.Config(Config(own)), by, 0)
    await h.client.set_reference(h.cursor, mine)
    await h.send("go")
    await h.settle()
    await h.run("cursor_model", {"model": None})
    await h.go_to(at)  # off the line its settings were placed on
    await h.settle()
    await h.send("again")
    await h.settle()
    assert [r.model.model for r in h.provider.requests] == [CHEAP, FAKE_MODEL]
    walk = h.session.tree.walk(h.session.cursor(h.cursor).at)
    placed = [n.body.config.data for n in walk if isinstance(n.body, Body.Config)]
    assert placed[-1] == '{"extensions":{"x":{"flag":true}}}', "the option alone is placed"
    await h.close()


@scenario
async def test_a_config_that_clears_the_model_on_a_line_fails_a_sample_naming_it(
    tmp_path: Path,
) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("never")]))
    at = h.session.cursor(h.cursor).at
    by = h.session.tree.node(at).by
    cleared = h.session.append(at, Body.Config(Config('{"model":null}')), by, 0)
    await h.go_to(cleared)
    await h.send("go")
    await h.settle()
    assert (await h.view()).ending == Ending.Failed(
        f"no model is configured: the Config at node {cleared} clears the model; /model sets one "
        "(`--model NAME` or the `default_model` setting starts with one)"
    )
    assert h.provider.requests == []
    await h.close()


@scenario
async def test_model_none_names_the_command_as_typed_and_points_to_cursor_model(
    tmp_path: Path,
) -> None:
    """A frontend sends `/model none` as `tau:model`: the refusal says `/model`, the name the
    person typed, and that `/cursor_model none` is what clears a cursor's model."""
    h = await start(tmp_path)
    nodes = len(h.session.tree)
    said = (
        r"^/model: argument 'model' must be a configured model, not 'none'; "
        r"/cursor_model none clears this cursor's own model$"
    )
    for name in ("tau:model", "model"):
        with pytest.raises(ValueError, match=said):
            await h.run(name, {"model": "none"})
    with pytest.raises(
        ValueError, match=r"^/model: argument 'model' must be a configured model, not 'nope'$"
    ):
        await h.run("tau:model", {"model": "nope"})
    assert len(h.session.tree) == nodes, "a refused command writes nothing"
    await h.close()
