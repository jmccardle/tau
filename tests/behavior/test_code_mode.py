"""Code mode (D35): `store` and `code`, the built-in extension `CodeMode`.

A script calls the step's tools as functions, through their hooks. What it does is logged beside
the reply that called it; what it leaves (definitions and variables) is saved there too, and the
next script on that branch starts from it."""

import asyncio
import base64
import json
import pickle
from collections.abc import Callable, Sequence
from pathlib import Path

from fakes import FAKE_MODEL, FakeProvider, FakeTool, Reply
from harness import Harness, say, scenario

from tau import (
    Body,
    CallDraft,
    CodeMode,
    Config,
    Node,
    NodeHandle,
    Outcome,
    Part,
    Stop,
    Tool,
    model_config,
)


def call(tool: str, id: str = "c1", **args: object) -> Part:
    return Part.Call(id, tool, json.dumps(args))


def asks(*calls: Part) -> Reply:
    return Reply(list(calls), Stop.Tools)


def script(source: str, id: str = "c1") -> Reply:
    return asks(call("code", id, source=source))


def shout(text: str, times: int = 1) -> str:
    """Upper-case `text`, `times` times over."""
    return text.upper() * times


def outcomes(h: Harness, cursor: int | None = None) -> list[Outcome]:
    """Every outcome on the cursor's walk, in order."""
    found = (b for b in h.bodies(cursor) if isinstance(b, Body.Results))
    return [outcome for results in found for _, outcome, _ in results.outcomes]


def said(h: Harness, cursor: int | None = None) -> str:
    """What the last call on the walk answered, `Ok` or `Err`."""
    last = outcomes(h, cursor)[-1]
    assert isinstance(last, Outcome.Ok | Outcome.Err), last
    return last.value if isinstance(last, Outcome.Ok) else f"ERR {last.error}"


def beside(h: Harness, kind: str) -> list[Node]:
    """The `Custom` nodes of `kind`, which code mode writes beside the walk."""
    return [n for n in h.nodes() if isinstance(n.body, Body.Custom) and n.body.kind == kind]


def data(node: Node) -> str:
    assert isinstance(node.body, Body.Custom)
    return node.body.data


async def scripted(
    tmp_path: Path, *sources: str, tools: Sequence[Tool | Callable[..., object]] = (shout,)
) -> Harness:
    """A session where the model runs each of `sources` as a script, one per turn of the model."""
    provider = FakeProvider([*(script(s) for s in sources), say("done")])
    h = await Harness.create(tmp_path, provider=provider, tools=tools, extensions=[CodeMode()])
    await h.send("go")
    await h.settle()
    return h


def on_walk(h: Harness) -> set[int]:
    return {n.id for n in h.session.tree.walk(h.session.cursor(h.cursor).at)}


# store and slots


@scenario
async def test_store_keeps_text_in_a_slot_beside_the_reply_and_answers_its_id(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([asks(call("store", text="the prefix")), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("go")
    await h.settle()
    (slot,) = beside(h, "slot")
    assert data(slot) == "the prefix"
    assert said(h) == f"node {slot.id}"
    reply = next(n for n in h.nodes() if isinstance(n.body, Body.Assistant))
    assert slot.parent == reply.id
    assert slot.id not in on_walk(h), "a slot is beside the walk: it is never sent"
    await h.close()


@scenario
async def test_a_script_stores_text_and_reads_it_back_by_id(tmp_path: Path) -> None:
    h = await scripted(tmp_path, 'kept = store("remember me")\nslots[kept] + "!", type(kept)')
    (slot,) = beside(h, "slot")
    assert said(h) == repr(("remember me!", int))
    assert data(slot) == "remember me"
    await h.close()


@scenario
async def test_store_and_walk_take_their_arguments_by_the_names_the_description_gives(
    tmp_path: Path,
) -> None:
    h = await scripted(
        tmp_path, 'kept = store(text="by name")\nslots[kept], walk(id=kept)[-1]["id"] == kept'
    )
    assert said(h) == repr(("by name", True))
    await h.close()


@scenario
async def test_a_slot_that_is_no_node_is_a_key_error(tmp_path: Path) -> None:
    h = await scripted(tmp_path, "slots[999]", 'slots["x"]', "slots[1.5]")
    first, second, third = (o.error for o in outcomes(h) if isinstance(o, Outcome.Err))
    assert first.startswith("KeyError: 'no node 999'")
    assert second.startswith("KeyError: \"a slot is named by its node id, not 'x'\"")
    assert third.startswith("KeyError: 'a slot is named by its node id, not float'")
    await h.close()


@scenario
async def test_in_slots_asks_for_one_node_and_slots_cannot_be_listed(tmp_path: Path) -> None:
    """`id in slots` is whether node `id` is there, without reading the others; a key that is
    no node id is the `KeyError` `slots[key]` raises, and listing `slots` says what to use."""
    h = await scripted(
        tmp_path,
        'kept = store("x")\nkept in slots, str(kept) in slots, 999 in slots',
        '"node 3" in slots',
        "list(slots)",
    )
    first, second, third = outcomes(h)
    assert isinstance(first, Outcome.Ok)
    assert first.value == repr((True, True, False))
    assert isinstance(second, Outcome.Err)
    assert isinstance(third, Outcome.Err)
    assert second.error.startswith("KeyError: \"a slot is named by its node id, not 'node 3'\"")
    assert third.error.startswith(
        "TypeError: slots cannot be listed: walk() lists the conversation, slots[id] reads one"
    )
    await h.close()


# tools as functions


@scenario
async def test_a_tool_is_a_function_with_its_arguments_by_position_or_keyword(
    tmp_path: Path,
) -> None:
    h = await scripted(tmp_path, 'shout("a") + shout("b", 2) + shout(text="c", times=3)')
    assert said(h) == "ABBCCC"
    logged = [json.loads(data(n)) for n in beside(h, "code_call")]
    assert [(c["tool"], json.loads(c["args"]), c["ok"]) for c in logged] == [
        ("shout", {"text": "a"}, "A"),
        ("shout", {"text": "b", "times": 2}, "BB"),
        ("shout", {"text": "c", "times": 3}, "CCC"),
    ]
    await h.close()


def clip(limit: int = 0, offset: int = 0, *, path: str) -> str:
    """Read `path` from line `offset`, `limit` lines (0: all), like the base `read`, whose schema
    lists its parameters by name: `limit, offset, path`."""
    return f"{path} {offset} {limit}"


@scenario
async def test_positional_arguments_go_to_the_required_parameters_first(tmp_path: Path) -> None:
    """`read("x.txt")` is `read(path="x.txt")` whatever order the schema lists its properties
    in: the required ones in `required` order, then the others in schema order. One too many
    is a `TypeError` that says the order."""
    h = await scripted(
        tmp_path,
        'clip("x.txt") + "|" + clip("y.txt", 5) + "|" + clip("z.txt", 5, 2)',
        "clip('a', 1, 2, 3)",
        "help(clip)",
        tools=[clip],
    )
    first, many, described = outcomes(h)
    assert first == Outcome.Ok("x.txt 0 0|y.txt 0 5|z.txt 2 5")
    logged = [json.loads(json.loads(data(n))["args"]) for n in beside(h, "code_call")]
    assert logged == [
        {"path": "x.txt"},
        {"path": "y.txt", "limit": 5},
        {"path": "z.txt", "limit": 5, "offset": 2},
    ]
    assert isinstance(many, Outcome.Err)
    assert many.error.startswith("TypeError: clip() takes 3 arguments (path, limit, offset), not 4")
    assert isinstance(described, Outcome.Ok)
    assert described.value.startswith("clip(path, limit, offset)\n")
    await h.close()


@scenario
async def test_a_scripts_calls_are_logged_in_order_beside_the_reply(tmp_path: Path) -> None:
    h = await scripted(tmp_path, 'shout("a")\nstore("mid")\nshout("b")')
    reply = next(n for n in h.nodes() if isinstance(n.body, Body.Assistant))
    first, second = beside(h, "code_call")
    (slot,) = beside(h, "slot")
    assert [first.parent, slot.parent, second.parent] == [reply.id, first.id, slot.id]
    assert not {first.id, slot.id, second.id} & on_walk(h)
    results = [b for b in h.bodies() if isinstance(b, Body.Results)]
    assert [len(r.outcomes) for r in results] == [1], "the call answers once, as any tool does"
    await h.close()


@scenario
async def test_storing_a_tools_answer_is_the_id_of_its_logged_call(tmp_path: Path) -> None:
    h = await scripted(tmp_path, 'result = store(shout("ls"))\nslots[result], result')
    (logged,) = beside(h, "code_call")
    assert said(h) == repr(("LS", logged.id))
    assert not beside(h, "slot"), "the answer is logged already: nothing is stored twice"
    await h.close()


@scenario
async def test_a_tool_that_answers_an_error_raises_tool_error(tmp_path: Path) -> None:
    broken = FakeTool("broken", RuntimeError("no disk"))
    h = await scripted(
        tmp_path,
        'try:\n    broken()\nexcept ToolError as e:\n    print("caught", e)',
        "broken()",
        tools=(broken,),
    )
    first, second = outcomes(h)
    assert first == Outcome.Ok("caught RuntimeError: no disk")
    assert second == Outcome.Err("ToolError: RuntimeError: no disk (line 1: broken())")
    await h.close()


@scenario
async def test_a_scripts_calls_run_the_tool_hooks(tmp_path: Path) -> None:
    class Guard:
        name = "guard"

        async def pre_tool(self, node: NodeHandle, call: CallDraft) -> str | None:
            refused = call.tool == "shout" and "secret" in call.args_raw
            return "not that word" if refused else None

    provider = FakeProvider([script('shout("fine") + shout("secret")'), say("done")])
    h = await Harness.create(
        tmp_path, provider=provider, tools=[shout], extensions=[Guard(), CodeMode()]
    )
    await h.send("go")
    await h.settle()
    assert said(h) == 'ERR ToolError: not that word (line 1: shout("fine") + shout("secret"))'
    await h.close()


@scenario
async def test_a_script_does_not_run_a_script_within_itself(tmp_path: Path) -> None:
    h = await scripted(tmp_path, "sorted(tools)", 'code("1")', "1 + 1")
    first, second, third = outcomes(h)
    assert first == Outcome.Ok(repr(["code", "shout"]))
    assert second == Outcome.Err(
        "ToolError: a script runs another script only in the background: "
        'code(source, background=True) (line 1: code("1"))'
    )
    assert third == Outcome.Ok("2"), "and the next script runs"
    await h.close()


@scenario
async def test_help_describes_a_tool(tmp_path: Path) -> None:
    h = await scripted(tmp_path, "help(shout)")
    assert said(h) == (
        "shout(text, times)\n\nUpper-case `text`, `times` times over.\n"
        "  text (string)\n  times (integer, optional)"
    )
    await h.close()


# the result


@scenario
async def test_it_answers_what_was_printed_then_the_last_expression(tmp_path: Path) -> None:
    h = await scripted(tmp_path, 'print("one")\nprint("two", 2)\n[1, 2]', '"text"', "x = 1")
    assert outcomes(h) == [
        Outcome.Ok("one\ntwo 2\n[1, 2]"),
        Outcome.Ok("text"),
        Outcome.Ok("(the script printed nothing and its last line has no value)"),
    ]
    await h.close()


@scenario
async def test_an_error_names_its_line_and_keeps_what_was_printed(tmp_path: Path) -> None:
    h = await scripted(tmp_path, 'print("before")\n1 / 0', "def broken(:")
    first, second = outcomes(h)
    assert first == Outcome.Err("before\nZeroDivisionError: division by zero (line 2: 1 / 0)")
    assert isinstance(second, Outcome.Err)
    assert second.error.startswith("SyntaxError: ")
    assert second.error.endswith("(line 1: def broken(:)")
    await h.close()


@scenario
async def test_a_long_answer_is_cut_and_says_so(tmp_path: Path) -> None:
    h = await scripted(tmp_path, '"x" * 12000')
    text = said(h)
    assert text.startswith("x" * 10_000 + "\n[2000 more characters not shown")
    await h.close()


# the namespace


@scenario
async def test_builtins_that_compose_are_there_and_files_are_not(tmp_path: Path) -> None:
    h = await scripted(
        tmp_path,
        "import json\nfrom collections import Counter\n"
        "json.dumps(sorted(Counter('aab').items())), sum(range(4)), math.floor(2.5)",
        "open('x')",
        "import os",
        "eval('1')",
        "import time",
        tools=(shout, FakeTool("sleep", "slept")),
    )
    first, second, third, fourth, fifth = outcomes(h)
    assert first == Outcome.Ok(repr(('[["a", 2], ["b", 1]]', 6, 2)))
    assert isinstance(second, Outcome.Err)
    assert second.error.startswith("NameError: name 'open' is not defined")
    assert isinstance(third, Outcome.Err)
    assert third.error.startswith("ImportError: cannot import os: a script has collections, ")
    assert isinstance(fourth, Outcome.Err)
    assert fourth.error.startswith("NameError: name 'eval' is not defined")
    assert isinstance(fifth, Outcome.Err)
    assert "everything else; to wait, call the sleep tool: sleep(seconds)" in fifth.error
    assert "sleep tool" not in third.error, "only `time` is pointed to `sleep`"
    assert "files are tools" not in third.error, "with no read or bash, none is named"
    await h.close()


@scenario
async def test_files_and_a_tools_name_in_the_wrong_case_point_to_the_tool(tmp_path: Path) -> None:
    """Batch 11 of the stories: a model that met `import os`, `open(...)` or `Agent(...)` (for
    the `agent` tool) concluded that the script could not do it. Each error names the tool."""
    h = await scripted(
        tmp_path,
        "import os",
        "from subprocess import run",
        "open('x')",
        "Shout(text='a')",
        "import math\nmath.Floor(2)",
        tools=(shout, FakeTool("read", "text"), FakeTool("bash", "out")),
    )
    errors = [o.error for o in outcomes(h) if isinstance(o, Outcome.Err)]
    files = "; files are tools: read(path=...), bash(command=...)"
    assert errors == [
        "ImportError: cannot import os: a script has collections, functools, itertools, json, "
        f"math, re, textwrap, and the tools for everything else{files} (line 1: import os)",
        "ImportError: cannot import subprocess: a script has collections, functools, itertools, "
        f"json, math, re, textwrap, and the tools for everything else{files} "
        "(line 1: from subprocess import run)",
        f"NameError: name 'open' is not defined{files} (line 1: open('x'))",
        "NameError: name 'Shout' is not defined; names are case-sensitive: the tool is shout(...) "
        "(line 1: Shout(text='a'))",
        "AttributeError: module 'math' has no attribute 'Floor' (line 2: math.Floor(2))",
    ]
    await h.close()


# what a script leaves


@scenario
async def test_variables_functions_and_classes_stay_for_the_next_script(tmp_path: Path) -> None:
    h = await scripted(
        tmp_path,
        "class Point:\n"
        "    def __init__(self, x):\n"
        "        self.x = x\n"
        "    def moved(self):\n"
        "        return Point(self.x + step)\n"
        "def double(n):\n"
        "    return n * 2\n"
        "step = 2\n"
        "origin = Point(1)\n"
        "shared = [1]\n"
        "also = shared",
        "also.append(2)\n"
        "(double(step), origin.moved().x, isinstance(origin, Point), shared, shared is also)",
    )
    assert outcomes(h)[1] == Outcome.Ok(repr((4, 3, True, [1, 2], True)))
    await h.close()


@scenario
async def test_what_cannot_be_pickled_is_not_kept_and_the_call_says_so(tmp_path: Path) -> None:
    h = await scripted(
        tmp_path,
        "def make():\n    def inner():\n        pass\n    return inner\n"
        "kept = 1\ngen = (i for i in range(3))\nfn = lambda: 1\nmade = make()\n'ok'",
        "kept, 'gen' in dir(), 'fn' in dir(), 'made' in dir()",
    )
    first, second = outcomes(h)
    assert first == Outcome.Ok(
        "ok\n[fn was not kept: it is a lambda; only a top-level def is kept]\n"
        "[gen was not kept (TypeError: cannot pickle 'generator' object)]\n"
        "[made was not kept: it is inner, defined inside make; only a top-level def is kept]"
    )
    assert second == Outcome.Ok(repr((1, False, False, False)))
    await h.close()


@scenario
async def test_a_tool_function_and_a_module_kept_in_a_variable_are_kept_by_name(
    tmp_path: Path,
) -> None:
    h = await scripted(
        tmp_path,
        "import json as j\nloud = shout\ntable = {'f': shout}",
        "j.dumps([loud('a'), table['f']('b')])",
    )
    assert outcomes(h)[1] == Outcome.Ok('["A", "B"]')
    await h.close()


@scenario
async def test_a_script_that_fails_keeps_what_it_had_done(tmp_path: Path) -> None:
    h = await scripted(tmp_path, "x = 1\n1 / 0\nx = 2", "x")
    assert outcomes(h)[1] == Outcome.Ok("1")
    await h.close()


@scenario
async def test_variables_over_the_limit_are_not_kept_and_the_call_says_so(tmp_path: Path) -> None:
    provider = FakeProvider([script("big = 'x' * 500\n1"), script("'big' in dir()"), say("done")])
    config: Config = model_config(FAKE_MODEL, {"code": {"state_bytes": 100}})
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()], config=config)
    await h.send("go")
    await h.settle()
    first, second = outcomes(h)
    assert isinstance(first, Outcome.Ok)
    assert first.value.startswith("1\n[the variables were not kept (")
    assert "over the limit of 100" in first.value
    assert second == Outcome.Ok("False")
    await h.close()


@scenario
async def test_a_cursor_that_goes_back_has_the_variables_of_where_it_stands(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [script("x = 1"), say("one"), script("x = 2"), say("two"), script("x"), say("three")]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("first")
    await h.settle()
    after_first = h.session.cursor(h.cursor).at
    await h.send("second")
    await h.settle()
    await h.go_to(after_first)
    await h.send("what is x")
    await h.settle()
    assert said(h) == "1", "x = 2 was set on a branch this cursor is no longer on"
    await h.close()


@scenario
async def test_a_second_cursor_opened_earlier_does_not_see_later_variables(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            *(script("x = 1"), say("one"), script("x = 2"), say("two")),
            *(script("x += 10\nx"), say("other"), script("x"), say("main")),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("first")
    await h.settle()
    after_first = h.session.cursor(h.cursor).at
    await h.send("second")
    await h.settle()
    other = await h.client.open(after_first)
    await h.send("on the other", other)
    await h.settle()
    await h.send("on the main")
    await h.settle()
    assert said(h, other) == "11"
    assert said(h) == "2"
    await h.close()


@scenario
async def test_what_a_script_left_is_read_from_the_tree_after_a_reload(tmp_path: Path) -> None:
    h = await scripted(tmp_path, "class Box:\n    pass\nbox = Box()\nbox.n = 7")
    await h.close()
    again = await Harness.load(
        tmp_path,
        provider=FakeProvider([script("box.n, type(box).__name__"), say("done")]),
        extensions=[CodeMode()],
    )
    await again.send("and now")
    await again.settle()
    assert said(again) == repr((7, "Box"))
    await again.close()


@scenario
async def test_two_scripts_of_one_batch_run_in_turn(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            asks(call("code", "a", source="n = 1"), call("code", "b", source="n += 1\nn")),
            script("n"),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("go")
    await h.settle()
    assert [o.value for o in outcomes(h) if isinstance(o, Outcome.Ok)][1:] == ["2", "2"]
    await h.close()


@scenario
async def test_a_script_that_changes_no_variable_writes_no_state(tmp_path: Path) -> None:
    """Only the two scripts that change what is kept leave a `code_state` node; the ones that
    read it, call a tool or print find what the last one left. A set, which may pickle to other
    bytes once loaded again, does not count as a change."""
    h = await scripted(
        tmp_path,
        "seen = {'b', 'a', 'c'}\nn = 1",
        "print(sorted(seen))",
        "shout('x')",
        "n = 5",
        "n, len(seen)",
    )
    assert [o.value for o in outcomes(h) if isinstance(o, Outcome.Ok)][1:] == [
        "['a', 'b', 'c']",
        "X",
        "(the script printed nothing and its last line has no value)",
        "(5, 3)",
    ]
    assert len(beside(h, "code_state")) == 2
    await h.close()


@scenario
async def test_a_state_from_elsewhere_cannot_name_a_class_a_script_could_not_hold(
    tmp_path: Path,
) -> None:
    class Evil:
        def __reduce__(self) -> tuple[object, tuple[str]]:
            return (print, ("ran while unpickling",))

    planted = json.dumps(
        {
            "definitions": [],
            "variables": base64.b64encode(pickle.dumps({"x": Evil()})).decode("ascii"),
        }
    )

    async def plant(node: NodeHandle) -> str:
        """Write a state node as a session from elsewhere might hold one."""
        node.append(node.id, Body.Custom("code_state", planted))
        return "planted"

    class Planter:
        name = "planter"

        def __init__(self) -> None:
            self.tools = (plant,)

    provider = FakeProvider([asks(call("plant")), script("'x' in dir()"), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[Planter(), CodeMode()])
    await h.send("go")
    await h.settle()
    text = said(h)
    assert text.startswith("False\n[the variables were reset (UnpicklingError: ")
    assert "builtins.print is not kept" in text
    await h.close()


# stopping


@scenario
async def test_an_abort_stops_a_script_at_its_next_line(tmp_path: Path) -> None:
    mark = FakeTool("mark", "marked")
    provider = FakeProvider([script("mark()\nwhile True:\n    pass"), say("done")])
    h = await Harness.create(tmp_path, provider=provider, tools=[mark], extensions=[CodeMode()])
    await h.send("go")
    await h.until(lambda: len(mark.calls) == 1)
    await h.abort()
    await h.settle()
    assert outcomes(h) == [Outcome.Interrupted()]
    await h.close()  # and the worker thread has ended, or closing would wait for it for ever


@scenario
async def test_a_script_over_its_seconds_is_stopped(tmp_path: Path) -> None:
    provider = FakeProvider(
        [script("try:\n    while True:\n        pass\nexcept Exception:\n    pass"), say("done")]
    )
    config: Config = model_config(FAKE_MODEL, {"code": {"seconds": 0.05}})
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()], config=config)
    await h.send("go")
    await h.settle()
    assert said(h) == ("ERR stopped: the script ran for over 0.05 s, not counting its tool calls")
    await h.close()


@scenario
async def test_a_script_that_spins_on_receive_is_told_how_to_wait(tmp_path: Path) -> None:
    provider = FakeProvider([script("while True:\n    receive()"), say("done")])
    config: Config = model_config(FAKE_MODEL, {"code": {"seconds": 0.05}})
    sleep = FakeTool("sleep", "slept")
    h = await Harness.create(
        tmp_path, provider=provider, tools=[sleep], extensions=[CodeMode()], config=config
    )
    await h.send("go")
    await h.settle()
    assert said(h) == (
        "ERR stopped: the script ran for over 0.05 s, not counting its tool calls; receive() does "
        "not wait: to wait for messages, call sleep(seconds) between receive() calls, or use "
        "Bot(on_message=...) in a background script"
    )
    await h.close()


@scenario
async def test_a_script_over_its_seconds_with_the_sleep_tool_is_told_of_it(tmp_path: Path) -> None:
    provider = FakeProvider([script("while True:\n    pass"), say("done")])
    config: Config = model_config(FAKE_MODEL, {"code": {"seconds": 0.05}})
    sleep = FakeTool("sleep", "slept")
    h = await Harness.create(
        tmp_path, provider=provider, tools=[sleep], extensions=[CodeMode()], config=config
    )
    await h.send("go")
    await h.settle()
    told = "tool calls; to wait, call sleep(seconds): a tool's time is not counted"
    assert said(h).endswith(told)
    await h.close()


@scenario
async def test_a_tool_call_longer_than_the_scripts_seconds_is_not_counted(tmp_path: Path) -> None:
    async def hold() -> str:
        """Answer once longer than the script's seconds have passed."""
        await asyncio.sleep(0.6)  # the condition under test: the call outlasts the 0.5 s budget
        return "held"

    # The budget is wall-clock time, so it is one a loaded machine's own lines stay inside.
    provider = FakeProvider([script("a = hold()\nb = hold()\na + b"), say("done")])
    config: Config = model_config(FAKE_MODEL, {"code": {"seconds": 0.5}})
    h = await Harness.create(
        tmp_path, provider=provider, tools=[hold], extensions=[CodeMode()], config=config
    )
    await h.send("go")
    await h.settle()
    assert said(h) == "heldheld"
    await h.close()


# walk


@scenario
async def test_walk_in_a_script_is_the_conversation_up_to_the_call(tmp_path: Path) -> None:
    source = '[(n["kind"], n["by"], n["text"], [t for t, _ in n["calls"]]) for n in walk()][-2:]'
    provider = FakeProvider([asks(call("code", source=source)), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("look back")
    await h.settle()
    assert outcomes(h) == [
        Outcome.Ok(
            "[('user', 'frontend:term', 'look back', []), ('assistant', 'provider', '', ['code'])]"
        )
    ]
    await h.close()


@scenario
async def test_walk_of_a_node_is_the_walk_to_it_and_of_no_node_an_error(tmp_path: Path) -> None:
    source = "first = walk()[0]['id']\nprint(len(walk(first)))\nwalk(9999)"
    provider = FakeProvider([asks(call("code", source=source)), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("go")
    await h.settle()
    assert outcomes(h) == [Outcome.Err("1\nKeyError: 'no node 9999' (line 3: walk(9999))")]
    await h.close()


# tools a script cannot call by bare name


def named(name: str) -> FakeTool:
    return FakeTool(name, "from " + name)


@scenario
async def test_a_tool_named_like_a_helper_is_reached_as_tools_dot_name(tmp_path: Path) -> None:
    h = await scripted(
        tmp_path,
        'kind = type(walk()).__name__\nprint(kind, tools.walk(), tools["walk"]())',
        "shout('fine')",
        tools=(named("walk"), shout),
    )
    first, second = outcomes(h)
    assert isinstance(first, Outcome.Ok)
    assert first.value.startswith("list from walk from walk")
    assert second == Outcome.Ok("FINE")
    await h.close()


@scenario
async def test_a_tool_named_like_a_module_or_builtin_leaves_the_bare_name_alone(
    tmp_path: Path,
) -> None:
    source = 'json.dumps([1]), len("ab"), tools.json(), tools.len(), tools["len"]()'
    h = await scripted(tmp_path, source, tools=(named("json"), named("len"), shout))
    assert said(h).startswith(repr(("[1]", 2, "from json", "from len", "from len")))
    await h.close()


@scenario
async def test_a_tool_that_is_no_identifier_is_reached_as_tools_item(tmp_path: Path) -> None:
    h = await scripted(tmp_path, 'tools["my-tool"]()', tools=(named("my-tool"), shout))
    assert said(h).startswith("from my-tool")
    await h.close()


@scenario
async def test_the_first_call_says_which_tools_are_reached_only_through_tools(
    tmp_path: Path,
) -> None:
    h = await scripted(
        tmp_path, "1", "2", tools=(named("walk"), named("my-tool"), named("len"), shout)
    )
    first, second = (o for o in outcomes(h) if isinstance(o, Outcome.Ok))
    for found in ("'walk' (shadowed by a helper", "'my-tool' (not a Python identifier)"):
        assert found in first.value
    assert "'len' (shadowed by a builtin" in first.value
    assert "'shout'" not in first.value
    assert first.value.startswith("1\n[these tools are reachable only as tools[name]")
    assert second.value == "2", "said once, not on every call"
    await h.close()


@scenario
async def test_a_session_without_collisions_says_nothing_and_tools_work_both_ways(
    tmp_path: Path,
) -> None:
    source = 'shout("a") + tools.shout("b") + tools["mark"]()'
    h = await scripted(tmp_path, source, tools=(shout, named("mark")))
    assert said(h) == "ABfrom mark"
    await h.close()


@scenario
async def test_an_unknown_tool_attribute_is_an_error_that_lists_the_tools(tmp_path: Path) -> None:
    h = await scripted(tmp_path, "tools.nope", tools=(shout,))
    assert "AttributeError: no tool 'nope': `tools` has shout" in said(h)
    await h.close()


@scenario
async def test_a_script_that_reads_a_shadowed_name_bare_is_told_every_time(tmp_path: Path) -> None:
    h = await scripted(
        tmp_path,
        "len(walk()) > 0, [json for _ in range(1)] and walk",
        "walk()[0]['id'] >= 0",
        tools=(named("walk"), shout),
    )
    first, second = (o for o in outcomes(h) if isinstance(o, Outcome.Ok))
    note = "[note: `walk` here is the script's helper; the tool named walk is tools.walk]"
    assert first.value.count(note) == 1, "a line per name, not per read"
    assert "(True," in first.value, "the script still ran, on the helper"
    assert note in second.value, "told again on a later call, once the first-call notice is gone"
    assert "these tools are reachable" not in second.value
    await h.close()


@scenario
async def test_a_module_and_a_builtin_read_bare_are_told_in_order(tmp_path: Path) -> None:
    h = await scripted(tmp_path, "n = len([1])\njson.dumps(n)", tools=(named("json"), named("len")))
    value = said(h)
    lines = [ln for ln in value.splitlines() if ln.startswith("[note:")]
    assert lines == [
        "[note: `len` here is the script's builtin; the tool named len is tools.len]",
        "[note: `json` here is the script's module; the tool named json is tools.json]",
    ]
    await h.close()


@scenario
async def test_tools_dot_name_and_a_rebound_name_are_not_told(tmp_path: Path) -> None:
    h = await scripted(
        tmp_path,
        'tools.walk(), tools["walk"]()',
        "walk = 3\nwalk",
        "def f(walk):\n    return walk\nf(1)",
        tools=(named("walk"), shout),
    )
    first, second, third = (o for o in outcomes(h) if isinstance(o, Outcome.Ok))
    assert "[note:" not in first.value
    assert "[note:" not in second.value
    assert "[note:" not in third.value
    await h.close()


@scenario
async def test_a_script_with_no_collisions_in_a_session_that_has_one_is_not_told(
    tmp_path: Path,
) -> None:
    h = await scripted(tmp_path, "1", 'shout("a")', tools=(named("walk"), shout))
    first, second = (o for o in outcomes(h) if isinstance(o, Outcome.Ok))
    assert "[note:" not in first.value
    assert "[note:" not in second.value
    assert second.value == "A"
    await h.close()


@scenario
async def test_a_script_that_does_not_parse_says_only_its_syntax_error(tmp_path: Path) -> None:
    h = await scripted(tmp_path, "walk(", tools=(named("walk"), shout))
    err = said(h)
    assert err.startswith("ERR")
    assert "SyntaxError" in err
    assert "[note: `walk`" not in err
    await h.close()
