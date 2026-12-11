"""Where a cursor's script hooks are found (D37 section 1, D39 sections 1 and 4; proposed): on its
reference walk, so they go where the cursor goes and no other cursor has them. Each is seen by
what answers a message: the hook (no model asked) or the model. A hook runs from the state its
installing script left, whatever the line where the cursor now stands defines."""

import json
from pathlib import Path

from fakes import FakeProvider, FakeTool, Reply
from harness import Harness, say, scenario

from tau import Author, Body, CodeMode, Jobs, Outcome, Part, Prune, Stop


def script(source: str, id: str = "c1") -> Reply:
    return Reply([Part.Call(id, "code", json.dumps({"source": source}))], Stop.Tools)


def hook(name: str, answer: str) -> str:
    return f"""
def {name}(messages):
    return {answer!r}

pre_sample({name})
"""


def answer(h: Harness, cursor: int | None = None) -> tuple[str, str]:
    """Who wrote the reply the cursor is on (`hook` or `model`), and its text."""
    node = h.session.tree.node(h.session.cursor(h.cursor if cursor is None else cursor).at)
    assert isinstance(node.body, Body.Assistant), node.body
    text = "".join(p.text for p in node.body.parts if isinstance(p, Part.Text))
    return ("model" if node.by == Author.Provider() else "hook"), text


async def made(tmp_path: Path, *replies_: Reply, tools: list[FakeTool] | None = None) -> Harness:
    provider = FakeProvider([*replies_])
    return await Harness.create(
        tmp_path, provider=provider, tools=tools or [], extensions=[CodeMode(), Jobs(), Prune()]
    )


async def said(h: Harness, text: str, cursor: int | None = None) -> tuple[str, str]:
    await h.send(text, cursor=cursor)
    await h.settle()
    return answer(h, cursor)


@scenario
async def test_no_hook_until_a_script_installs_one_and_the_next_message_runs_it(
    tmp_path: Path,
) -> None:
    h = await made(tmp_path, say("the model"), script(hook("greet", "pong")), say("installed"))
    assert await said(h, "hi") == ("model", "the model")
    assert await said(h, "install") == ("model", "installed")
    assert await said(h, "ping") == ("hook", "pong")
    await h.close()


@scenario
async def test_a_cursor_moved_back_before_the_install_keeps_its_hook(tmp_path: Path) -> None:
    """Moving is inert. Before the install the hook's function is not defined (no script ran
    there); the hook runs from the state its script left."""
    h = await made(tmp_path, script(hook("greet", "pong")), say("installed"))
    before = h.session.cursor(h.cursor).at
    await h.send("go")
    await h.settle()
    tip = h.session.cursor(h.cursor).at
    await h.go_to(before)
    assert await said(h, "ping") == ("hook", "pong")
    await h.go_to(tip)
    assert await said(h, "ping") == ("hook", "pong")
    await h.close()


@scenario
async def test_a_cursor_opened_where_another_installed_a_hook_has_none(tmp_path: Path) -> None:
    h = await made(tmp_path, script(hook("greet", "pong")), say("installed"), say("the model"))
    await h.send("go")
    await h.settle()
    other = await h.client.open(h.session.cursor(h.cursor).at)
    assert await said(h, "ping", other) == ("model", "the model")
    assert await said(h, "ping") == ("hook", "pong"), "the cursor that installed it still has it"
    await h.close()


@scenario
async def test_hooks_installed_in_two_places_are_both_the_cursors(tmp_path: Path) -> None:
    """A second install, after a move back to the start of the line, adds to the hooks the cursor
    has (the definition grows by appending); it does not replace them with the line's. Both run,
    each with its own script's `seen`: what the first prints and what the second returns are the
    reply. (The first hears "go again" too, and says nothing, so the model answers it.)"""
    first = (
        "def first(messages):\n    seen.append(messages[-1]['text'])\n"
        "    if 'ping' in seen[-1]:\n        print(seen)\n\nseen = []\npre_sample(first)\n"
    )
    second = (
        "def second(messages):\n    return 'two, after ' + ', '.join(seen)\n\n"
        "seen = ['nothing']\npre_sample(second)\n"
    )
    h = await made(tmp_path, script(first), say("one"), script(second, "c2"), say("two"))
    await h.send("go")
    await h.settle()
    tip = h.session.cursor(h.cursor).at
    await h.go_to(h.session.tree.walk(tip)[1].id)
    await h.send("go again")
    await h.settle()
    assert await said(h, "ping") == ("hook", "['go again', 'ping']\ntwo, after nothing")
    assert await said(h, "ping") == ("hook", "['go again', 'ping', 'ping']\ntwo, after nothing")
    await h.close()


GREETER = """
def greet(messages):
    if "ping" in messages[-1]["text"]:
        return "pong"

pre_sample(greet)
"""


@scenario
async def test_unhook_on_a_moved_cursor_removes_the_hook_it_carries(tmp_path: Path) -> None:
    """Moved back before the install, where `greet` is not defined, a script there removes the
    hook by naming it with a function of its name, and the model answers from then on."""
    h = await made(
        tmp_path,
        script(GREETER),
        say("installed"),
        script("def greet(messages):\n    pass\n\nunhook(greet)", "c2"),
        say("removed"),
        say("the model"),
    )
    before = h.session.cursor(h.cursor).at
    await h.send("go")
    await h.settle()
    await h.go_to(before)
    assert await said(h, "remove your hook") == ("model", "removed")
    assert await said(h, "ping") == ("model", "the model")
    await h.close()


@scenario
async def test_a_hook_is_still_found_after_a_prune_and_after_a_resume(tmp_path: Path) -> None:
    work = FakeTool("work", "worked " * 50)
    provider = FakeProvider(
        [
            Reply(
                [
                    Part.Call("c1", "code", json.dumps({"source": hook("greet", "pong")})),
                    Part.Call("w", "work", "{}"),
                ],
                Stop.Tools,
            ),
            say("Done one."),
            say("Done two."),
            say("Done three."),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[work], extensions=[CodeMode(), Jobs(), Prune()]
    )
    for text in ("task one", "task two", "task three"):
        await h.send(text)
        await h.settle()
    pruned_from = h.session.cursor(h.cursor).at
    await h.run("prune")
    await h.settle()
    assert h.session.cursor(h.cursor).at != pruned_from
    assert await said(h, "ping") == ("hook", "pong"), "the reference did not move with the cursor"
    await h.close()

    resumed = await Harness.load(
        tmp_path, provider=FakeProvider([say("never asked")]), extensions=[CodeMode(), Jobs()]
    )
    assert await said(resumed, "ping") == ("hook", "pong"), "the reference is saved"
    await resumed.close()


@scenario
async def test_a_hook_runs_its_own_function_not_the_one_defined_where_the_cursor_stands(
    tmp_path: Path,
) -> None:
    """Where the cursor is moved, a script defined another function of the hook's name: the hook
    still runs its own, from its state (D39 section 4), and the line's is left as it was."""
    h = await made(
        tmp_path,
        script(hook("greet", "pong")),
        say("installed"),
        say("on the other cursor"),
        script("def greet(messages):\n    return 'the line here'\n", "c2"),
        say("defined"),
        script("greet([])", "c3"),
        say("asked"),
    )
    await h.send("go")
    await h.settle()
    start = h.session.tree.walk(h.session.cursor(h.cursor).at)[1].id
    other = await h.client.open(start)
    await h.send("hello", cursor=other)
    await h.settle()
    await h.send("define greet", cursor=other)
    await h.settle()
    await h.go_to(h.session.cursor(other).at)
    assert await said(h, "ping") == ("hook", "pong")
    await h.send("what does greet say here?", cursor=other)
    await h.settle()
    assert [b for b in h.bodies(other) if isinstance(b, Body.Results)][-1].outcomes[0][1] == (
        Outcome.Ok("the line here")
    )
    await h.close()
