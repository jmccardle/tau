"""Search by words (D38): `Tree.search`, the `recall` tool of the built-in extension `Recall`,
and `recall()` in a script."""

import json
import math
import re
from pathlib import Path

import pytest
from fakes import FAKE_MODEL, FakeProvider, FakeTool, Reply
from harness import Harness, say, scenario

from tau import (
    Body,
    CodeMode,
    Config,
    Jobs,
    NoSuchNode,
    Outcome,
    Part,
    Prune,
    Recall,
    Stop,
    model_config,
)


def call(tool: str, id: str = "c1", **args: object) -> Part:
    return Part.Call(id, tool, json.dumps(args))


def asks(*calls: Part) -> Reply:
    return Reply(list(calls), Stop.Tools)


def script(source: str) -> Reply:
    return asks(call("code", source=source))


def said(h: Harness) -> str:
    """What the last call on the walk answered, `Ok` or `Err`."""
    found = [b for b in h.bodies() if isinstance(b, Body.Results)]
    last = found[-1].outcomes[-1][1]
    assert isinstance(last, Outcome.Ok | Outcome.Err), last
    return last.value if isinstance(last, Outcome.Ok) else f"ERR {last.error}"


def holding(h: Harness, text: str) -> int:
    """The id of the one `User` or `Assistant` node whose text has `text`."""
    (found,) = [
        n.id
        for n in h.nodes()
        if isinstance(n.body, Body.User | Body.Assistant) and text in str(n.body)
    ]
    return found


async def turns(h: Harness, *texts: str) -> None:
    for text in texts:
        await h.send(text)
        await h.settle()


@scenario
async def test_recall_lists_the_best_match_first_and_not_the_reply_that_asks(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [
            say("The harbour master keeps the tide tables."),
            say("The weather was fair."),
            Reply(
                [Part.Text("I will look for tide tables."), call("recall", query="tide tables")],
                Stop.Tools,
            ),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[Recall()])
    await turns(h, "who keeps the tables?", "and the weather?", "find it")
    master = holding(h, "harbour master")
    asked = holding(h, "who keeps")
    assert said(h).split("\n") == [
        f"node {master} (assistant): The harbour master keeps the tide tables.",
        f"node {asked} (user): who keeps the tables?",
    ]
    await h.close()


@scenario
async def test_recall_with_nothing_to_find_says_so(tmp_path: Path) -> None:
    provider = FakeProvider([asks(call("recall", query="zeppelin")), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[Recall()])
    await turns(h, "go")
    assert said(h) == "nothing found"
    await h.close()


@scenario
async def test_recall_refuses_a_scope_or_a_limit_it_does_not_have(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            asks(call("recall", query="go", limit=0)),
            asks(call("recall", query="go", scope="everywhere")),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[Recall()])
    await turns(h, "go")
    first, second = (b.outcomes[0][1] for b in h.bodies() if isinstance(b, Body.Results))
    assert isinstance(first, Outcome.Err)
    assert "limit must be 1 or more, not 0" in first.error
    assert isinstance(second, Outcome.Err)
    assert "scope" in second.error
    await h.close()


@scenario
async def test_a_slot_is_read_by_its_id_and_not_found_by_its_words(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            asks(call("store", text="zeppelin berth is seven")),
            say("kept"),
            asks(call("recall", query="zeppelin berth", scope="session")),
            say("done"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Recall()])
    await turns(h, "keep a note", "find it")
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
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Recall()])
    await turns(h, "who?", "find it")
    master = holding(h, "harbour master")
    assert said(h) == repr((["The harbour master keeps the tide tables."], [master]))
    await h.close()


@scenario
async def test_a_script_has_no_recall_where_the_tool_is_not_offered(tmp_path: Path) -> None:
    provider = FakeProvider([script('recall("harbour")'), say("done")])
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode()])
    await turns(h, "find it")
    assert said(h).startswith("ERR ")
    assert "name 'recall' is not defined" in said(h)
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
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Recall()])
    start = h.session.cursor(h.cursor).at
    await turns(h, "side")
    side = h.session.cursor(h.cursor).at
    await h.go_to(start)
    await turns(h, "main")
    assert said(h) == repr(([], [side]))
    await h.close()


@scenario
async def test_history_follows_a_pruned_line_back_to_what_it_was_made_from(tmp_path: Path) -> None:
    work = FakeTool("work", "the zeppelin manifest lists nine crates of oranges")
    provider = FakeProvider(
        [
            asks(call("work", "w")),
            say("Done one."),
            say("Done two."),
            say("Done three."),
            asks(call("recall", query="zeppelin manifest")),
            say("done"),
        ]
    )
    h = await Harness.create(
        tmp_path, provider=provider, tools=[work], extensions=[Recall(), Prune()]
    )
    await turns(h, "task one", "task two", "task three")
    before = {n.id for n in h.session.tree.walk(h.session.cursor(h.cursor).at)}
    await h.run("prune")
    await h.settle()
    now = {n.id for n in h.session.tree.walk(h.session.cursor(h.cursor).at)}
    assert not before <= now, "the cursor is on a new, shorter line"
    await turns(h, "find it")
    assert "(results): the zeppelin manifest lists nine crates of oranges" in said(h)
    assert said(h).count("zeppelin manifest") == 1, "a node copied forward is found once"
    await h.close()


async def foxes(tmp_path: Path, config: Config | None) -> tuple[Harness, int, int]:
    """A session with a long text that says fox three times and a short one that says it once,
    and what `recall("fox")` answers in it."""
    provider = FakeProvider(
        [say("noted"), say("noted"), asks(call("recall", query="fox")), say("done")]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[Recall()], config=config)
    await turns(h, "fox fox fox and a great many other words besides these", "fox here", "look")
    return h, holding(h, "great many"), holding(h, "fox here")


@scenario
async def test_recall_is_tuned_by_its_options(tmp_path: Path) -> None:
    h, long, short = await foxes(tmp_path / "a", None)
    assert [line.split()[1] for line in said(h).split("\n")] == [str(short), str(long)]
    await h.close()
    flat: Config = model_config(FAKE_MODEL, {"recall": {"b": 0}})
    h, long, short = await foxes(tmp_path / "b", flat)
    assert [line.split()[1] for line in said(h).split("\n")] == [str(long), str(short)]
    await h.close()


# What `Tree.search` and the `Recall` options both refuse: (name, value, range as worded).
BAD_TUNING = [
    ("k1", -1.0, "finite and at least 0"),
    ("k1", float("nan"), "finite and at least 0"),
    ("k1", float("inf"), "finite and at least 0"),
    ("b", 2.0, "from 0 to 1"),
    ("b", -0.1, "from 0 to 1"),
    ("b", float("nan"), "from 0 to 1"),
]


@scenario
async def test_recall_options_out_of_range_fail_the_call_in_the_words_of_search(
    tmp_path: Path,
) -> None:
    finite = [(n, v, r) for n, v, r in BAD_TUNING if math.isfinite(v)]
    for i, (name, value, rule) in enumerate(finite):
        config: Config = model_config(FAKE_MODEL, {"recall": {name: value}})
        provider = FakeProvider([asks(call("recall", query="go")), say("done")])
        h = await Harness.create(
            tmp_path / str(i), provider=provider, extensions=[Recall()], config=config
        )
        await turns(h, "go")
        assert f"recall.{name} must be {rule}, not {value!r}" in said(h)
        await h.close()


@scenario
async def test_search_refuses_a_number_out_of_range_naming_it(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("the fox ran")]))
    await turns(h, "a fox")
    tree = h.session.tree
    for name, value, rule in BAD_TUNING:
        said_so = re.escape(f"{name} must be {rule}, not {value!r}")
        with pytest.raises(
            ValueError, match=re.compile(f"^{said_so}$", re.IGNORECASE)
        ):  # core says NaN, Python nan
            tree.search("fox", **{name: value})  # type: ignore[arg-type]
    for limit in (0, -3):
        with pytest.raises(ValueError, match=rf"limit must be 1 or more, not {limit}$"):
            tree.search("fox", limit=limit)
    await h.close()


@scenario
async def test_search_accepts_the_ends_of_each_range_and_an_empty_query(tmp_path: Path) -> None:
    h = await Harness.create(tmp_path, provider=FakeProvider([say("the fox ran")]))
    await turns(h, "a fox")
    tree = h.session.tree
    for k1, b in [(0, 0), (0, 1), (1.2, 0), (1.2, 1), (0.0, 0.0)]:
        assert len(tree.search("fox", k1=k1, b=b)) == 2, (k1, b)
    assert tree.search("") == []  # no words is a question with no answer, not a mistake
    assert tree.search("   ") == []
    assert tree.search("nothingthere") == []
    await h.close()


@scenario
async def test_a_search_finds_the_same_after_a_restart_and_after_more_is_said(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([say("the fox ran"), say("a fox again"), say("no more")])
    h = await Harness.create(tmp_path, provider=provider)
    await turns(h, "tell me of the fox", "and again")
    tree = h.session.tree
    at = h.session.cursor(h.cursor).at
    found = tree.search("fox", at, limit=10)
    assert len(found) == 3
    assert tree.search("fox", limit=10) == found
    assert tree.search("fox", limit=1) == found[:1]
    with pytest.raises(NoSuchNode):
        tree.search("fox", len(tree))
    await turns(h, "one more fox")
    more = h.session.tree.search("fox", h.session.cursor(h.cursor).at, limit=10)
    assert len(more) == 4, "a search reads the nodes added since the last"
    assert h.session.tree.search("fox", at, limit=10) == found
    await h.crash()
    assert h.session.tree.search("fox", h.session.cursor(h.cursor).at, limit=10) == more
    await h.close()


WATCHER = """
found = recall("zeppelin", "session")
print(found, all(n in slots for n in found), [slots[n] for n in found], 10**6 in slots)
"""


@scenario
async def test_a_job_reads_with_slots_every_node_recall_finds_on_another_cursor(
    tmp_path: Path,
) -> None:
    """The watcher of TQ-17: `recall(scope="session")` on a job's cursor finds what its starter
    said, `id in slots` is true for each id found, `slots[id]` reads it, and `in` of an id that
    is no node is false (it never lists the session)."""
    provider = FakeProvider(
        [
            say("The zeppelin berth is seven."),
            asks(call("code", source=WATCHER, background=True)),
            say("started"),
            say("ok"),
        ]
    )
    h = await Harness.create(tmp_path, provider=provider, extensions=[CodeMode(), Recall(), Jobs()])
    await turns(h, "where?", "watch")
    await h.settle()
    (berth,) = [
        n.id
        for n in h.nodes()
        if isinstance(n.body, Body.Assistant) and "The zeppelin berth" in str(n.body)
    ]
    (heard,) = [b.text for b in h.bodies() if isinstance(b, Body.User) and "job:" in b.text]
    assert heard.rstrip() == (
        f"[job:0:1] code finished:\n[{berth}] True ['The zeppelin berth is seven.'] False"
    )
    await h.close()
