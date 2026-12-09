"""A cursor's hooks are read from an index of the `code_hooks` nodes (TAU-l,
`tau._parents.nearest_beside`): the answer must be the one the cursor's own history gives after
a move to another node, a fork, an undo, a prune and a resume."""

import json
from pathlib import Path

from fakes import FakeProvider, FakeTool, Reply
from harness import Harness, say, scenario

from tau import Body, CodeMode, Jobs, Part, Prune, Stop
from tau._code_hooks import hooks_on


def script(source: str, id: str = "c1") -> Reply:
    return Reply([Part.Call(id, "code", json.dumps({"source": source}))], Stop.Tools)


def hook(name: str, answer: str) -> str:
    return f"""
def {name}(messages):
    return {answer!r}

pre_sample({name})
"""


def replies(h: Harness) -> list[str]:
    found = (b for b in h.bodies() if isinstance(b, Body.Assistant))
    return [
        "".join(p.text for p in b.parts if isinstance(p, Part.Text))
        for b in found
        if b.stop != Stop.Tools
    ]


def hooks(h: Harness) -> tuple[str, ...]:
    return hooks_on(h.session.tree, h.session.cursor(h.cursor).at)


async def made(tmp_path: Path, *replies_: Reply, tools: list[FakeTool] | None = None) -> Harness:
    provider = FakeProvider([*replies_])
    return await Harness.create(
        tmp_path, provider=provider, tools=tools or [], extensions=[CodeMode(), Jobs(), Prune()]
    )


@scenario
async def test_no_hook_until_a_script_installs_one_and_the_next_step_sees_it(
    tmp_path: Path,
) -> None:
    h = await made(tmp_path, script(hook("greet", "pong")), say("installed"), say("model"))
    await h.send("go")
    await h.settle()
    assert hooks(h) == ("greet",), "asked before and after the node was written: not a stale None"
    await h.close()


@scenario
async def test_an_undo_before_the_hook_has_none_and_a_move_back_has_it_again(
    tmp_path: Path,
) -> None:
    h = await made(tmp_path, script(hook("greet", "pong")), say("installed"), say("the model"))
    before = h.session.cursor(h.cursor).at
    assert hooks(h) == ()
    await h.send("go")
    await h.settle()
    tip = h.session.cursor(h.cursor).at
    assert hooks(h) == ("greet",)
    await h.go_to(before)
    assert hooks(h) == (), "before the install: the hook node is on no walk of this cursor"
    await h.send("ping")
    await h.settle()
    assert replies(h)[-1] == "the model", "no hook there: the model answers"
    await h.go_to(tip)
    assert hooks(h) == ("greet",)
    await h.send("ping")
    await h.settle()
    assert replies(h)[-1] == "pong"
    await h.close()


@scenario
async def test_a_fork_installs_its_own_hooks_and_the_other_branch_keeps_its_own(
    tmp_path: Path,
) -> None:
    h = await made(
        tmp_path,
        script(hook("first", "one")),
        say("installed"),
        script(hook("second", "two")),
        say("installed again"),
    )
    await h.send("go")
    await h.settle()
    tip = h.session.cursor(h.cursor).at
    await h.go_to(h.session.tree.walk(tip)[1].id)  # back to the first node of the line
    assert hooks(h) == ()
    await h.send("go again")
    await h.settle()
    assert hooks(h) == ("second",)
    await h.go_to(tip)
    assert hooks(h) == ("first",), "the other branch's hook is not this one's"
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
    assert hooks(h) == ("greet",)
    pruned_from = h.session.cursor(h.cursor).at
    await h.run("prune")
    await h.settle()
    assert h.session.cursor(h.cursor).at != pruned_from
    assert hooks(h) == ("greet",), "kept by `derived_from`/`copied_from`, read from the index"
    await h.close()

    resumed = await Harness.load(
        tmp_path, provider=FakeProvider([say("never asked")]), extensions=[CodeMode(), Jobs()]
    )
    assert hooks(resumed) == ("greet",), "a new tree, indexed from what the store holds"
    await resumed.send("ping")
    await resumed.settle()
    assert replies(resumed)[-1] == "pong"
    await resumed.close()
