"""`tau._parents.nearest_beside` reads an index of the `Custom` nodes (TAU-l), not each node's
children: it must answer as the full walk does, whatever was written since it last looked."""

import random
from pathlib import Path

import pytest

from tau import Author, Body, Config, NoSuchNode, Session, Tree
from tau._parents import JOB, nearest_beside

KINDS = ("code_hooks", "code_reads", JOB, "other")
ASKED = ("code_hooks", "code_reads", "absent")


def walk_answer(tree: Tree, at: int, kind: str) -> str | None:
    """`nearest_beside` as it was before the index: every node's children, read each time."""
    seen: set[int] = set()
    pending = [at]
    while pending:
        for node in reversed(tree.walk(pending.pop(0))):
            if node.id in seen:
                break
            seen.add(node.id)
            for child in reversed(tree.children(node.id)):
                body = tree.node(child).body
                if isinstance(body, Body.Custom) and body.kind == kind:
                    return body.data
            if not (isinstance(node.body, Body.Custom) and node.body.kind == JOB):
                pending.extend(n for n in (node.derived_from, node.copied_from) if n is not None)
    return None


def new(directory: Path | None = None) -> tuple[Session, int]:
    session = Session.create(Config("{}"), "sys", 0, directory)
    return session, session.tree.walk(session.cursor(session.cursors()[0]).at)[0].id


def check_all(tree: Tree) -> int:
    """Every node, every kind: the index and the walk agree. How many answers were not `None`."""
    found = 0
    for at in range(len(tree)):
        for kind in ASKED:
            got = nearest_beside(tree, at, kind)
            assert got == walk_answer(tree, at, kind), (at, kind)
            found += got is not None
    return found


def grow(session: Session, rng: random.Random, root: int, steps: int, data: list[int]) -> None:
    """Append `steps` nodes to random nodes (so forks), some `Custom`, some made from another."""
    for _ in range(steps):
        ids = len(session.tree)
        parent = rng.randrange(ids) if rng.random() < 0.5 else ids - 1
        roll = rng.random()
        if roll < 0.25:
            data[0] += 1
            body: Body = Body.Custom(rng.choice(KINDS), f"d{data[0]}")
        else:
            body = Body.User("t")
        source = rng.randrange(ids) if rng.random() < 0.2 else None
        by_copy = rng.random() < 0.5
        session.append(
            parent,
            body,
            Author.Core(),
            ids,
            copied_from=source if by_copy else None,
            derived_from=None if by_copy else source,
        )
    assert root == 0


@pytest.mark.parametrize("seed", range(12))
def test_the_index_answers_as_the_full_walk_over_random_histories(
    seed: int, tmp_path: Path
) -> None:
    rng = random.Random(seed)
    directory = tmp_path / "s"
    session, root = new(directory)
    data = [0]
    found = 0
    for round_ in range(8):
        grow(session, rng, root, rng.randrange(1, 25), data)
        found += check_all(session.tree)  # asked between writes: the index is read incrementally
        if round_ % 3 == 2:  # resume from the store: a new tree, indexed from nothing
            session.close()
            session = Session.load(directory)
            found += check_all(session.tree)
    assert found, "the histories hold nodes to find"
    session.close()


def test_a_node_hung_beside_an_old_node_after_a_lookup_is_found_by_it(tmp_path: Path) -> None:
    session, root = new()
    first = session.append(root, Body.User("a"), Author.Core(), 1)
    tip = session.append(first, Body.User("b"), Author.Core(), 2)
    assert nearest_beside(session.tree, tip, "code_hooks") is None
    session.append(first, Body.Custom("code_hooks", "one"), Author.Core(), 3)
    assert nearest_beside(session.tree, tip, "code_hooks") == "one"
    session.append(first, Body.Custom("code_hooks", "two"), Author.Core(), 4)
    assert nearest_beside(session.tree, tip, "code_hooks") == "two", "the newest beside a node"
    session.append(tip, Body.Custom("code_hooks", "three"), Author.Core(), 5)
    assert nearest_beside(session.tree, tip, "code_hooks") == "three", "the nearest"
    assert nearest_beside(session.tree, first, "code_hooks") == "two", "an older node is not asked"


def test_a_fork_does_not_see_the_other_branch(tmp_path: Path) -> None:
    session, root = new()
    base = session.append(root, Body.User("a"), Author.Core(), 1)
    left = session.append(base, Body.User("l"), Author.Core(), 2)
    right = session.append(base, Body.User("r"), Author.Core(), 3)
    session.append(left, Body.Custom("code_hooks", "left"), Author.Core(), 4)
    assert nearest_beside(session.tree, left, "code_hooks") == "left"
    assert nearest_beside(session.tree, right, "code_hooks") is None
    assert nearest_beside(session.tree, base, "code_hooks") is None


def test_a_copy_keeps_what_the_line_it_came_from_had() -> None:
    session, root = new()
    old = session.append(root, Body.User("a"), Author.Core(), 1)
    session.append(old, Body.Custom("code_hooks", "kept"), Author.Core(), 2)
    summary = session.append(root, Body.User("s"), Author.Core(), 3, derived_from=old)
    copy = session.append(summary, Body.User("a"), Author.Core(), 4, copied_from=old)
    assert nearest_beside(session.tree, summary, "code_hooks") == "kept"
    assert nearest_beside(session.tree, copy, "code_hooks") == "kept"
    session.append(old, Body.Custom("code_hooks", "later"), Author.Core(), 5)
    assert nearest_beside(session.tree, copy, "code_hooks") == "later", "written after the copy"


def test_a_job_node_closes_the_line_it_started_from() -> None:
    session, root = new()
    starter = session.append(root, Body.User("a"), Author.Core(), 1)
    session.append(starter, Body.Custom("code_hooks", "starter's"), Author.Core(), 2)
    job = session.append(root, Body.Custom(JOB, "{}"), Author.Core(), 3, derived_from=starter)
    mine = session.append(job, Body.User("j"), Author.Core(), 4)
    assert nearest_beside(session.tree, mine, "code_hooks") is None
    assert nearest_beside(session.tree, mine, "code_hooks") == walk_answer(
        session.tree, mine, "code_hooks"
    )


def test_each_tree_has_its_own_index(tmp_path: Path) -> None:
    one, root = new()
    two, _ = new()
    node = one.append(root, Body.User("a"), Author.Core(), 1)
    two.append(root, Body.User("a"), Author.Core(), 1)
    one.append(node, Body.Custom("code_hooks", "one"), Author.Core(), 2)
    assert nearest_beside(one.tree, node, "code_hooks") == "one"
    assert nearest_beside(two.tree, node, "code_hooks") is None


def test_a_node_that_is_not_there_is_an_error_even_when_nothing_is_to_find() -> None:
    session, _ = new()
    with pytest.raises(NoSuchNode):
        nearest_beside(session.tree, 999, "absent")


class Counting:
    """A tree that counts the calls made of it."""

    def __init__(self, tree: Tree) -> None:
        self.tree = tree
        self.calls = {"node": 0, "children": 0, "walk": 0}

    def __len__(self) -> int:
        return len(self.tree)

    def node(self, id: int):
        self.calls["node"] += 1
        return self.tree.node(id)

    def children(self, id: int) -> list[int]:
        self.calls["children"] += 1
        return self.tree.children(id)

    def walk(self, at: int):
        self.calls["walk"] += 1
        return self.tree.walk(at)


def test_with_nothing_of_the_kind_a_question_reads_only_the_nodes_added_since() -> None:
    session, root = new()
    counted = Counting(session.tree)
    tip = root
    assert nearest_beside(counted, tip, "code_hooks") is None  # type: ignore[arg-type]
    for step in range(60):
        tip = session.append(tip, Body.User("t"), Author.Core(), step)
        before = dict(counted.calls)
        assert nearest_beside(counted, tip, "code_hooks") is None  # type: ignore[arg-type]
        assert counted.calls["children"] == 0
        assert counted.calls["walk"] == 0, "no node of the kind: no history is walked"
        assert counted.calls["node"] - before["node"] <= 2, "the new node, and `at`"
