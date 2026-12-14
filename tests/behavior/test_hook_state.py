"""A hook runs from the state its script left (D39 section 4, proposed), and a first definition
hangs under an unset `Config` where its cursor was made (D39 section 1, proposed).

The hooks one `code` call installs are a group: they share the state that call left, kept on
the cursor's reference walk, never on the line where the cursor stands. A firing that changes the
state writes a `code_state` node and a `code_hooks` node naming it under the reference, as values,
and moves the reference; one that changes nothing writes nothing."""

import json
from pathlib import Path

from fakes import FakeProvider, FakeTool, Gate, Reply
from harness import Harness, say, scenario
from test_jobs_edges import asks, call, script, users

from tau import Agents, Author, Body, CodeMode, CursorView, Jobs, Node, Outcome, Part, model_config


def text_of(h: Harness, cursor: int) -> tuple[str, str]:
    """Who wrote the reply the cursor is on (`hook` or `model`), and its text."""
    node = h.session.tree.node(h.session.cursor(cursor).at)
    assert isinstance(node.body, Body.Assistant), node.body
    text = "".join(p.text for p in node.body.parts if isinstance(p, Part.Text))
    return ("model" if node.by == Author.Provider() else "hook"), text


async def told(h: Harness, text: str, cursor: int) -> tuple[str, str]:
    await h.send(text, cursor=cursor)
    await h.settle()
    return text_of(h, cursor)


def reference_walk(h: Harness, cursor: int) -> list[Node]:
    reference = h.session.cursor(cursor).reference
    assert reference is not None, f"cursor {cursor} has no reference"
    return h.session.tree.walk(reference)


def kinds(walk: list[Node]) -> list[str]:
    return [
        n.body.kind if isinstance(n.body, Body.Custom) else type(n.body).__name__.lower()
        for n in walk
    ]


def unset_first(walk: list[Node]) -> bool:
    """Whether the nearest `Config` on a reference walk, read from its end, is unset."""
    configs = [n.body for n in reversed(walk) if isinstance(n.body, Body.Config)]
    return bool(configs) and configs[0].config.data is None


def hook_groups(node: Node) -> list[dict[str, object]]:
    assert isinstance(node.body, Body.Custom), node.body
    assert node.body.kind == "code_hooks", node.body
    return json.loads(node.body.data)


def code_states_under(h: Harness, node: int) -> list[int]:
    tree = h.session.tree
    return [
        c
        for c in tree.children(node)
        if isinstance(tree.node(c).body, Body.Custom) and tree.node(c).body.kind == "code_state"  # pyright: ignore[reportAttributeAccessIssue]
    ]


def hook_batches(h: Harness, cursor: int) -> list[int]:
    """The ids of the hooks' `code` calls on the cursor's walk."""
    return [
        n.id
        for n in h.session.tree.walk(h.session.cursor(cursor).at)
        if n.by == Author.Extension("code") and isinstance(n.body, Body.Assistant)
        if any(isinstance(p, Part.Call) for p in n.body.parts)
    ]


async def harness(tmp_path: Path, *replies: object, **more: object) -> Harness:
    return await Harness.create(
        tmp_path,
        provider=FakeProvider([*replies]),  # pyright: ignore[reportArgumentType]
        extensions=[CodeMode(), Jobs()],
        **more,  # pyright: ignore[reportArgumentType]
    )


# a bot moved to another line

COUNTER_BOT = """
heard = []
bots_own = "the bot's"

def listen(messages):
    heard.append(messages[-1]["text"])
    return ", ".join(heard)

pre_sample(listen)
"""


@scenario
async def test_a_moved_bot_keeps_growing_its_scripts_list_across_firings_and_a_restart(
    tmp_path: Path,
) -> None:
    h = await harness(tmp_path, script(COUNTER_BOT, background=True), say("started"))
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.go_to(h.session.cursor(h.cursor).at, cursor=bot)
    assert await told(h, "one", bot) == ("hook", "one")
    assert await told(h, "two", bot) == ("hook", "one, two")
    await h.crash()
    await h.settle()
    assert await told(h, "three", bot) == ("hook", "one, two, three")
    assert len(h.provider.requests) == 2, "the bot asked no model"
    await h.close()


@scenario
async def test_a_moved_bot_runs_its_own_function_where_the_line_defines_another_of_its_name(
    tmp_path: Path,
) -> None:
    h = await harness(
        tmp_path,
        script("def listen(messages):\n    return 'the line'\n\nheard = 'the line'"),
        say("defined"),
        script(COUNTER_BOT, "c2", background=True),
        say("started"),
    )
    await h.send("define")
    await h.settle()
    await h.send("start")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.go_to(h.session.cursor(h.cursor).at, cursor=bot)
    assert await told(h, "ping", bot) == ("hook", "ping")
    await h.close()


@scenario
async def test_a_hooks_variables_are_not_the_lines_and_a_firing_leaves_the_lines_alone(
    tmp_path: Path,
) -> None:
    """The bot fires on the line where cursor 0 defined `heard`. A script there afterwards sees
    the line's `heard`, not the bot's, and not the bot's other names. The firing wrote no
    `code_state` beside its call."""
    probe = "try:\n    bots_own\nexcept NameError:\n    print('no bots_own')\nheard"
    h = await harness(
        tmp_path,
        script("heard = 'the line'"),
        say("defined"),
        script(COUNTER_BOT, "c2", background=True),
        say("started"),
        script(probe, "c3"),
        say("probed"),
    )
    await h.send("define")
    await h.settle()
    await h.send("start")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.go_to(h.session.cursor(h.cursor).at, cursor=bot)
    assert await told(h, "ping", bot) == ("hook", "ping")
    (firing,) = hook_batches(h, bot)
    assert code_states_under(h, firing) == [], "a firing writes no state on the line"
    await h.go_to(h.session.cursor(bot).at)
    await h.send("probe")
    await h.settle()
    results = [b for b in h.bodies() if isinstance(b, Body.Results)]
    assert results[-1].outcomes[0][1] == Outcome.Ok("no bots_own\nthe line")
    await h.close()


# what a firing writes


COUNTING = (
    "count = 0\ndef counter(messages):\n    global count\n    count += 1\n"
    "    return str(count)\n\npre_sample(counter)"
)


@scenario
async def test_a_hook_that_changes_nothing_writes_nothing_on_the_reference_walk(
    tmp_path: Path,
) -> None:
    still = "def same(messages):\n    return 'pong'\n\npre_sample(same)"
    h = await harness(tmp_path, script(still), say("installed"))
    await h.send("install")
    await h.settle()
    reference = h.session.cursor(h.cursor).reference
    assert reference is not None
    nodes = len(h.session.tree)
    assert await told(h, "ping", h.cursor) == ("hook", "pong")
    assert h.session.cursor(h.cursor).reference == reference
    assert h.session.tree.children(reference) == []
    assert len(h.session.tree) - nodes == 4, "the message, the call, its results, the reply"
    await h.close()


ADDED = [864, 394, 776, 911, 430, 41, 265, 988, 523, 497, 414, 940, 802, 849, 310, 991, 488, 366]
ADDED += [597, 913, 929, 223, 516, 142, 288, 143, 773, 97, 633, 818]
DISCARDED = [366, 633, 849, 913, 776, 223, 394, 143, 142, 414, 523, 988]
"""A set built from `ADDED` then cut by `DISCARDED` pickles, once restored, to other bytes than
the ones it was stored with (found by trying seeds; the set is not special otherwise)."""


@scenario
async def test_a_hook_that_only_reads_a_set_built_with_deletions_writes_nothing(
    tmp_path: Path,
) -> None:
    """A firing that changed nothing is judged against the restored state saved again, not against
    the stored bytes. (A reload in one process keeps its hash seed, so what only differs between
    processes is not reached here.)"""
    source = (
        f"s = set({ADDED})\n[s.discard(i) for i in {DISCARDED}]\n"
        "def look(messages):\n    return str(len(s))\n\npre_sample(look)"
    )
    h = await harness(tmp_path, script(source), say("installed"))
    await h.send("install")
    await h.settle()
    reference = h.session.cursor(h.cursor).reference
    assert reference is not None
    nodes = len(h.session.tree)
    assert await told(h, "one", h.cursor) == ("hook", "18")
    assert await told(h, "two", h.cursor) == ("hook", "18")
    await h.crash()
    await h.settle()
    assert await told(h, "three", h.cursor) == ("hook", "18")
    assert h.session.cursor(h.cursor).reference == reference
    assert h.session.tree.children(reference) == []
    assert len(h.session.tree) - nodes == 12, "three firings: the message, call, results, reply"
    await h.close()


@scenario
async def test_a_hook_that_changes_its_state_writes_a_state_and_a_hooks_node(
    tmp_path: Path,
) -> None:
    h = await harness(tmp_path, script(COUNTING), say("installed"))
    await h.send("install")
    await h.settle()
    before = h.session.cursor(h.cursor).reference
    assert before is not None
    assert await told(h, "ping", h.cursor) == ("hook", "1")
    walk = reference_walk(h, h.cursor)
    state, hooks = walk[-2], walk[-1]
    assert state.parent == before
    assert kinds(walk[-2:]) == ["code_state", "code_hooks"]
    [group] = hook_groups(hooks)
    assert group == {"hooks": ["counter"], "state": state.id, "reach": group["reach"]}
    reach = group["reach"]
    assert isinstance(reach, list)
    assert "code" in reach, "the tools the installing call could call (D40)"
    assert h.session.tree.children(before) == [state.id], "nothing else under the old one"
    await h.close()


@scenario
async def test_two_hooks_of_one_script_share_a_variable_and_two_scripts_hooks_do_not(
    tmp_path: Path,
) -> None:
    one = (
        "n = []\ndef a(messages):\n    n.append('a')\n\n"
        "def b(messages):\n    n.append('b')\n    print(n)\n\npre_sample(a)\npre_sample(b)"
    )
    two = "n = ['other']\ndef c(messages):\n    return str(n)\n\npre_sample(c)"
    h = await harness(
        tmp_path,
        asks(call("code", "c1", source=one), call("code", "c2", source=two)),
        say("installed"),
    )
    await h.send("install")
    await h.settle()
    (hooks,) = [n for n in reference_walk(h, h.cursor) if n.id == h.session.cursor(0).reference]
    assert [g["hooks"] for g in hook_groups(hooks)] == [["a", "b"], ["c"]]
    assert await told(h, "ping", h.cursor) == ("hook", "['a', 'b']\n['other']")
    assert await told(h, "ping", h.cursor) == ("hook", "['a', 'b', 'a', 'b']\n['other']")
    await h.close()


# a hook that unhooks or installs


@scenario
async def test_a_moved_bot_that_unhooks_itself_is_over_and_reports(tmp_path: Path) -> None:
    once = "def once(messages):\n    unhook(once)\n    return 'bye'\n\npre_sample(once)"
    h = await harness(
        tmp_path, script(once, background=True), say("started"), say("read"), say("x")
    )
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    await h.go_to(h.session.cursor(h.cursor).at, cursor=bot)
    await h.send("ping", cursor=bot)
    await h.settle()
    assert bot not in h.session.cursors()
    assert users(h)[-1] == "[job:0:1] code finished:\nbye"
    await h.close()


@scenario
async def test_a_hook_that_installs_another_hands_it_its_variables(tmp_path: Path) -> None:
    """`pre_sample(g)` in a firing installs `g` beside the hook that called it, in its group:
    `g` runs at the next firing, with the variables the first left."""
    source = (
        "said = []\n"
        "def later(messages):\n    said.append('later')\n    return ', '.join(said)\n\n"
        "def first(messages):\n    said.append('first')\n    unhook(first)\n"
        "    pre_sample(later)\n    return 'swapped'\n\npre_sample(first)"
    )
    h = await harness(tmp_path, script(source), say("installed"))
    await h.send("install")
    await h.settle()
    assert await told(h, "one", h.cursor) == ("hook", "swapped")
    assert await told(h, "two", h.cursor) == ("hook", "first, later")
    (group,) = hook_groups(reference_walk(h, h.cursor)[-1])
    assert group["hooks"] == ["later"]
    await h.close()


@scenario
async def test_pre_sample_is_a_decorator(tmp_path: Path) -> None:
    source = "@pre_sample\ndef greet(messages):\n    return 'pong'\n\ngreet.__name__"
    h = await harness(tmp_path, script(source), say("installed"))
    await h.send("install")
    await h.settle()
    results = [b for b in h.bodies() if isinstance(b, Body.Results)]
    assert results[-1].outcomes[0][1] == Outcome.Ok("greet")
    assert await told(h, "ping", h.cursor) == ("hook", "pong")
    await h.close()


@scenario
async def test_a_script_that_fails_installs_nothing(tmp_path: Path) -> None:
    source = "def greet(messages):\n    return 'pong'\n\npre_sample(greet)\n1 / 0"
    h = await harness(tmp_path, script(source), say("failed"), say("the model"))
    await h.send("install")
    await h.settle()
    assert "code_hooks" not in kinds(reference_walk(h, h.cursor)), "only job_can_read is noted"
    assert await told(h, "ping", h.cursor) == ("model", "the model")
    await h.close()


# two cursors that share a reference


@scenario
async def test_two_cursors_sharing_a_reference_branch_it_and_meet_on_the_same_change(
    tmp_path: Path,
) -> None:
    h = await harness(tmp_path, script(COUNTING), say("installed"))
    await h.send("install")
    await h.settle()
    shared = h.session.cursor(h.cursor).reference
    assert shared is not None
    other = await h.client.open(h.session.cursor(h.cursor).at)
    await h.client.set_reference(other, shared)
    assert await told(h, "ping", h.cursor) == ("hook", "1")
    first = h.session.cursor(h.cursor).reference
    assert first != shared
    assert h.session.cursor(other).reference == shared, "the other cursor's is untouched"
    assert await told(h, "ping", h.cursor) == ("hook", "2")
    assert await told(h, "ping", other) == ("hook", "1"), "its state is untouched"
    assert h.session.cursor(other).reference == first, "the same change: the same node"
    await h.close()


# first definitions: an unset Config where the cursor was made


@scenario
async def test_a_hooked_cursors_definition_starts_with_an_unset_config_where_it_was_opened(
    tmp_path: Path,
) -> None:
    h = await harness(tmp_path, script("def f(m):\n    pass\n\npre_sample(f)"), say("ok"))
    await h.send("install")
    await h.settle()
    walk = reference_walk(h, h.cursor)
    opened = next(m.to for m in h.session.cursor(h.cursor).moves if m.from_ is None)
    assert unset_first(walk)
    unset = [n for n in walk if isinstance(n.body, Body.Config) and n.body.config.data is None][-1]
    assert unset.parent == opened
    assert kinds(walk[walk.index(unset) :]) == ["config", "code_reads", "code_hooks"]
    await h.close()


@scenario
async def test_a_jobs_reference_walk_has_an_unset_config_and_its_line_does_not(
    tmp_path: Path,
) -> None:
    """D39 section 4: the job's line stays configured. Its definition goes on under an unset
    `Config` hung under the `job` node, beside the line."""
    h = await harness(tmp_path, script(COUNTER_BOT, background=True), say("started"))
    await h.send("go")
    await h.settle()
    bot = h.session.label("job:0:1")
    walk = reference_walk(h, bot)
    assert unset_first(walk)
    assert kinds(walk)[-5:] == ["job", "config", "job_called", "code_reads", "code_hooks"]
    line = h.session.tree.walk(h.session.cursor(bot).at)
    assert not unset_first(line), "the job's line is configured"
    await h.close()


@scenario
async def test_agents_started_together_share_one_definition_and_start_with_an_unset_config(
    tmp_path: Path,
) -> None:
    gate = Gate()
    agent = '{{"task": "{}"}}'
    h = await Harness.create(
        tmp_path,
        provider=FakeProvider(
            [
                asks(
                    Part.Call("a", "agent", agent.format("one")),
                    Part.Call("b", "agent", agent.format("two")),
                ),
                Reply([Part.Text("r1")], gate=gate),
                say("r2"),
                say("both done"),
                asks(Part.Call("c", "agent", agent.format("three"))),
                say("r3"),
                say("done"),
            ]
        ),
        extensions=[Agents()],
        tools=[FakeTool("ta", "r"), FakeTool("tb", "r")],
        config=model_config("fake", {"agents": {"tools": ["ta"]}}),
        gates=[gate],
    )
    await h.send("go")
    await h.until(lambda: len(h.session.cursors()) == 3)
    one, two = (h.session.label(f"agent:0:{n}") for n in (1, 2))
    assert h.session.cursor(one).reference == h.session.cursor(two).reference
    walk = reference_walk(h, one)
    assert unset_first(walk)
    batch = h.session.cursor(h.cursor).at
    assert walk[-2].parent == batch, "the unset Config hangs where the caller stands"
    gate.release()
    await h.settle()
    await h.configure("agents", {"tools": ["tb"]})
    await h.send("again")
    await h.until(lambda: len(h.session.cursors()) == 2)
    three = h.session.label("agent:0:3")
    assert h.session.cursor(three).reference != walk[-1].id, "other tools, another node"
    await h.settle()
    await h.close()


# what a client sees


@scenario
async def test_a_client_is_sent_the_reference_an_extension_sets(tmp_path: Path) -> None:
    h = await harness(tmp_path, script(COUNTING), say("installed"))
    await h.send("install")
    await h.settle()

    def seen() -> int | None:
        views = [e for e in h.heard if isinstance(e, CursorView) and e.cursor == h.cursor]
        return views[-1].reference

    assert seen() == h.session.cursor(h.cursor).reference is not None
    installed = seen()
    await told(h, "ping", h.cursor)
    assert seen() == h.session.cursor(h.cursor).reference != installed
    await h.close()


@scenario
async def test_a_hook_that_cannot_take_the_messages_is_refused_when_installed(
    tmp_path: Path,
) -> None:
    """A hook is called with one argument: one that cannot take it fails the script that
    installs it, naming the signature, so nothing is installed to fail later."""
    bare = "def f():\n    return 'hi'\npre_sample(f)"
    decorated = "@pre_sample\ndef g(messages, more):\n    return 'hi'"
    spare = "def k(messages, more=1, *rest):\n    return 'hook'\npre_sample(k)"
    provider = FakeProvider(
        [
            script(bare, "c1"),
            script(decorated, "c2"),
            script(spare, "c3"),
            say("installed"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("go")
    await h.settle()
    found = [o for b in h.bodies() if isinstance(b, Body.Results) for _, o, _ in b.outcomes]
    assert found[:2] == [
        Outcome.Err(
            "TypeError: a hook is called with one argument, the new messages: def f(messages), "
            "not f() (line 3: pre_sample(f))"
        ),
        Outcome.Err(
            "TypeError: a hook is called with one argument, the new messages: def g(messages), "
            "not g(messages, more) (line 1: @pre_sample)"
        ),
    ]
    assert await told(h, "ping", h.cursor) == ("hook", "hook"), "one that can take it is kept"
    await h.close()
