"""Code mode (D35): `store`, `recall` and `code`, the built-in extension `CodeMode`.

A script calls the step's tools as functions, through their hooks. What it does is logged beside
the reply that called it; what it leaves (definitions and variables) is saved there too, and the
next script on that branch starts from it."""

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
    Prune,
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
async def test_a_slot_that_is_no_node_is_a_key_error(tmp_path: Path) -> None:
    h = await scripted(tmp_path, "slots[999]", 'slots["x"]', "slots[1.5]")
    first, second, third = (o.error for o in outcomes(h) if isinstance(o, Outcome.Err))
    assert first.startswith("KeyError: 'no node 999'")
    assert second.startswith("KeyError: \"a slot is named by its node id, not 'x'\"")
    assert third.startswith("KeyError: 'a slot is named by its node id, not float'")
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
    )
    first, second, third, fourth = outcomes(h)
    assert first == Outcome.Ok(repr(('[["a", 2], ["b", 1]]', 6, 2)))
    assert isinstance(second, Outcome.Err)
    assert second.error.startswith("NameError: name 'open' is not defined")
    assert isinstance(third, Outcome.Err)
    assert third.error.startswith("ImportError: cannot import os: a script has collections, ")
    assert isinstance(fourth, Outcome.Err)
    assert fourth.error.startswith("NameError: name 'eval' is not defined")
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
        "kept = 1\ngen = (i for i in range(3))\nfn = lambda: 1\n'ok'",
        "kept, 'gen' in dir(), 'fn' in dir()",
    )
    first, second = outcomes(h)
    assert isinstance(first, Outcome.Ok)
    lines = first.value.split("\n")
    assert lines[0] == "ok"
    assert lines[1].startswith("[fn was not kept (")
    assert lines[2] == "[gen was not kept (TypeError: cannot pickle 'generator' object)]"
    assert second == Outcome.Ok(repr((1, False, False)))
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


# recall


@scenario
async def test_recall_finds_nodes_by_their_words_best_first(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            say("The harbour master keeps the tide tables."),
            asks(call("store", text="tide tide tide: high water at noon")),
            say("stored"),
            asks(call("recall", query="tide tables")),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("who keeps the tables?")
    await h.settle()
    await h.send("keep a note")
    await h.settle()
    await h.send("find it")
    await h.settle()
    (slot,) = beside(h, "slot")
    lines = said(h).split("\n")
    assert lines[0].startswith("node 3 (assistant): The harbour master keeps the tide tables.")
    assert f"node {slot.id} (slot): tide tide tide: high water at noon" in lines
    assert said(h).count("\n") < 5
    await h.close()


@scenario
async def test_recall_with_nothing_to_find_says_so(tmp_path: Path) -> None:
    provider = FakeProvider([asks(call("recall", query="zeppelin")), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("go")
    await h.settle()
    assert said(h) == "nothing found"
    await h.close()


@scenario
async def test_a_script_recalls_node_ids_and_reads_them(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            say("The harbour master keeps the tide tables."),
            script('found = recall("harbour")\n[slots[n] for n in found], found'),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await h.send("who?")
    await h.settle()
    await h.send("find it")
    await h.settle()
    assert said(h) == repr((["The harbour master keeps the tide tables."], [3]))
    await h.close()


@scenario
async def test_history_leaves_out_other_branches_and_session_does_not(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            say("zeppelin on the side branch"),
            script('recall("zeppelin"), recall("zeppelin", "session")'),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    start = h.session.cursor(h.cursor).at
    await h.send("side")
    await h.settle()
    side = h.session.cursor(h.cursor).at
    await h.go_to(start)
    await h.send("main")
    await h.settle()
    assert said(h) == repr(([], [side]))
    await h.close()


@scenario
async def test_history_follows_a_pruned_line_back_to_what_it_was_made_from(tmp_path: Path) -> None:
    work = FakeTool("work", "the zeppelin manifest lists nine crates of oranges")
    provider = FakeProvider(
        [
            asks(call("store", "s", text="zeppelin berth is seven"), call("work", "w")),
            say("Done one."),
            say("Done two."),
            say("Done three."),
            script('found = recall("zeppelin", limit=10)\nsorted(slots[n] for n in found)'),
            say("done"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[work], extensions=[CodeMode(), Prune()]
    )
    for text in ("task one", "task two", "task three"):
        await h.send(text)
        await h.settle()
    before = on_walk(h)
    await h.run("prune")
    await h.settle()
    assert not before <= on_walk(h), "the cursor is on a new, shorter line"
    await h.send("find the zeppelin")
    await h.settle()
    text = said(h)
    assert "zeppelin berth is seven" in text, "the slot beside the old line is still found"
    assert "the zeppelin manifest lists nine crates of oranges" in text
    await h.close()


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
