"""A cursor's configuration branch (D39 section 1, proposed): on its reference walk, the nodes
above the unset `Config` nearest the reference are events, and the nodes below it are the
cursor's values (its hooks, its tools, its settings). The session's root, an unset `Config` too,
starts no branch: a reference on a plain line has no values."""

import json
from pathlib import Path

from fakes import FAKE_MODEL, FAKE_PROVIDER, FakeProvider
from harness import Harness, say, scenario
from test_hook_state import code_states_under, harness, reference_walk, told
from test_jobs_edges import script

from tau import Author, Body, Config, ModelCatalog, Node, read_models

NOTES = """
notes = []

def noted(messages):
    text = messages[-1]["text"]
    if text.startswith("note "):
        notes.append(text[5:])
    return ", ".join(notes) or "none"

pre_sample(noted)
"""


def unsets(walk: list[Node]) -> list[Node]:
    """The unset `Config` nodes on a walk that have a parent: where a configuration branch can
    start."""
    return [
        n
        for n in walk
        if isinstance(n.body, Body.Config) and n.body.config.data is None and n.parent is not None
    ]


@scenario
async def test_cursors_that_share_a_reference_both_run_its_hook_and_one_that_changes_branches(
    tmp_path: Path,
) -> None:
    """The second cursor is given the first's reference: it is the same agent. Both run the hook,
    which changes nothing, so the reference stays shared; the first then changes the hook's
    state, which branches the configuration under the shared node, and the second is untouched."""
    h = await harness(tmp_path, script(NOTES), say("installed"))
    await h.send("install")
    await h.settle()
    shared = h.session.cursor(h.cursor).reference
    assert shared is not None
    other = await h.client.open(h.session.cursor(h.cursor).at)
    await h.client.set_reference(other, shared)
    assert await told(h, "ping", h.cursor) == ("hook", "none")
    assert await told(h, "ping", other) == ("hook", "none")
    assert h.session.cursor(h.cursor).reference == h.session.cursor(other).reference == shared
    assert await told(h, "note a", h.cursor) == ("hook", "a")
    changed = h.session.cursor(h.cursor).reference
    assert changed != shared
    assert shared in [n.id for n in reference_walk(h, h.cursor)], "branched under the shared node"
    assert h.session.cursor(other).reference == shared, "the other cursor's is untouched"
    assert await told(h, "ping", other) == ("hook", "none"), "and so is its state"
    assert await told(h, "ping", h.cursor) == ("hook", "a")
    await h.close()


CHEAP = "cheap"


def two_models() -> ModelCatalog:
    names = (FAKE_MODEL, CHEAP)
    return read_models(cli={"models": {n: {"model": n, "provider": FAKE_PROVIDER} for n in names}})


@scenario
async def test_a_reference_on_a_plain_line_has_no_settings_and_the_roots_unset_starts_none(
    tmp_path: Path,
) -> None:
    """The reference is put on a line node below a `Config` naming `cheap`: above the nearest
    unset `Config` (the session's root), so it is an event, not the cursor's setting. The cursor
    samples with the model of the line it stands on."""
    h = await Harness.create(tmp_path, catalog=two_models(), provider=FakeProvider([say("answer")]))
    at = h.session.cursor(h.cursor).at
    by = h.session.tree.node(at).by
    cheap = h.session.append(at, Body.Config(Config(json.dumps({"model": CHEAP}))), by, 0)
    line = h.session.append(cheap, Body.User("elsewhere"), Author.Tools(), 0)
    await h.client.set_reference(h.cursor, line)
    await h.send("go")
    await h.settle()
    assert [r.model.model for r in h.provider.requests] == [FAKE_MODEL]
    await h.close()


@scenario
async def test_a_hook_installed_on_a_cursor_whose_reference_is_a_plain_line_starts_a_branch(
    tmp_path: Path,
) -> None:
    """The cursor's reference is a node of its own line: it has no hooks. Installing one starts
    its configuration branch with an unset `Config` where the cursor was opened, not under the
    line node, and a firing writes its state in that branch, never under a line node."""
    h = await harness(tmp_path, say("hi"), script(NOTES), say("installed"))
    await h.send("hello")
    await h.settle()
    line = h.session.cursor(h.cursor).at
    await h.client.set_reference(h.cursor, line)
    await h.send("install")
    await h.settle()
    walk = reference_walk(h, h.cursor)
    (unset,) = unsets(walk)
    opened = next(m.to for m in h.session.cursor(h.cursor).moves if m.from_ is None)
    assert unset.parent == opened, "the branch starts at the place of creation"
    assert line not in [n.id for n in walk], "the line node was no part of the cursor's values"
    hooks = walk[-1].id
    assert await told(h, "note a", h.cursor) == ("hook", "a")
    (state,) = code_states_under(h, hooks)
    line_nodes = {n.id for n in h.session.tree.walk(h.session.cursor(h.cursor).at)}
    assert h.session.tree.node(state).parent not in line_nodes
    assert unset.id in [n.id for n in reference_walk(h, h.cursor)]
    await h.close()
