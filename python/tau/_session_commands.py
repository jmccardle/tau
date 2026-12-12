"""`SessionCommands`: the built-in extension `session` (D33): `/clear`, `/branch`, `/tree`,
`/export`.

- `/clear` starts the conversation again without a new session: it hangs a new line under the
  last node of the cursor's prefix (`prefix_length`, where `/compact` and `/prune` hang theirs), so
  the prompt the model is sent starts with the same bytes and its cache stays warm. If the
  branch's settings (the model, and the extension options its `Config` nodes set, folded along the
  walk by the fold every reader of settings uses: an unset `Config` starts it again, and
  `{"model": null}` clears the model, D39) differ from those the prefix folds to, one `Config`
  carrying them comes first (after an unset one, if the branch passed one, or after one that
  clears the model, if the branch cleared the prefix's); then an
  undo marker that returns to where the cursor was. The cursor moves onto the marker and rests
  there. There is still one root.
- `/branch [label]` opens a new cursor on the node this one is on (a branch of the conversation
  to try something else on), and labels it. A label another cursor has is refused.
- `/tree [at]` draws the session's tree as text, for a client that has no tree of its own: one
  line per node (its id and `node_summary`), a branch indented under the node it leaves, each open
  cursor where it is.
- `/export [path] [thinking]` writes the cursor's walk as Markdown, `tau export`'s without its
  header: to the new file `path`, or as the command's answer. A relative `path` is read from the
  session's working directory; an absolute one, or one under `~` (the server's user's home), is
  taken as given. An existing file is refused, never overwritten.

There is no `/new`: a new session is a client's move (Ctrl+N in the TUI), not the harness's.
`/clear`, `/branch` and `/export` run as steps of the cursor (`Busy` when it is not at rest); each
step ends when its command returns (D16 §2), so none carries a turn on from where the cursor
stands.
"""

from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Annotated

from tau._commands import CommandFailed
from tau._complete import node_summary
from tau._core import Body, Config, Node, NoSuchLabel, Tree
from tau._handles import Cursor, TreeHandle
from tau._lines import Planned, prefix_length, write_line
from tau._markdown import to_markdown
from tau._markers import UndoMarker
from tau._options import fold_nodes
from tau._value_nodes import canonical_config, cleared_model, same_json
from tau._values import NodeId


def tree_lines(tree: Tree, root: int, at: Mapping[int, str]) -> Iterator[str]:
    """The lines of `/tree` for the nodes from `root` down: a chain stays at one indent, and each
    child of a node with several starts a branch (`├─`, the last `└─`) indented under it. `at`
    is what to show after a node a cursor is on."""
    stack: list[tuple[int, str, str]] = [(root, "", "")]  # (node, its line's lead, under it)
    while stack:
        node, lead, under = stack.pop()
        while True:
            yield f"{lead}{node} {node_summary(tree.node(node))}{at.get(node, '')}"
            children = tree.children(node)
            if len(children) != 1:
                break
            node, lead = children[0], under
        for i, child in reversed(list(enumerate(children))):
            last = i == len(children) - 1
            branch, rest = ("└─ ", "   ") if last else ("├─ ", "│  ")
            stack.append((child, under + branch, under + rest))


class SessionCommands:
    """The built-in extension `session` (the module docstring)."""

    name = "session"

    def __init__(self, cwd: Path) -> None:
        self._cwd = cwd
        self.commands = (self.clear, self.branch, self.tree, self.export)

    async def clear(self, cursor: Cursor) -> str:
        """Start this conversation again, keeping the system prompt and this branch's settings
        (/undo goes back). The old line stays in the tree."""
        walk = cursor.walk()
        prefix = prefix_length(walk)
        if prefix == 0 or not isinstance(walk[prefix - 1].body, Body.System):
            raise CommandFailed("this branch has no system prompt to start again from")
        if not any(
            isinstance(n.body, (Body.User, Body.Assistant, Body.Results)) for n in walk[prefix:]
        ):
            return "nothing to clear"
        here = walk[-1].id
        planned: list[Planned] = []
        line, start = fold_nodes(walk), fold_nodes(walk[:prefix])
        if line.model != start.model or not same_json(line.extensions, start.extensions):
            unset = line.unset is not None and line.unset != start.unset
            if unset:
                planned.append(Planned(Body.Config(Config(None))))
            if line.model is None and start.model is not None and not unset:
                planned.append(Planned(cleared_model()))  # D39 section 3: the branch cleared it
            if line.model is not None or line.extensions:
                planned.append(Planned(canonical_config(line.model, line.extensions)))
        planned.append(Planned(UndoMarker("/clear", here, "clear").body()))
        ids = write_line(cursor, walk[prefix - 1].id, planned)
        cursor.move(ids[-1])
        kept = " and this branch's settings" if len(planned) > 1 else ""
        return (
            f"cleared: a new line under the system prompt{kept} (node {ids[-1]}; /undo goes back)"
        )

    async def branch(
        self, cursor: Cursor, label: Annotated[str | None, "a label for the new cursor"] = None
    ) -> str:
        """Open a new cursor on the node this one is on, to try something else from here."""
        if label:
            _refuse_taken(cursor, label)
        here = cursor.cursor(cursor.id).at
        new = cursor.open(here)
        if label:
            cursor.set_label(label, new)
        named = f" ({label})" if label else ""
        return f"opened cursor {new}{named} at node {here}"

    async def tree(
        self,
        tree: TreeHandle,
        at: Annotated[NodeId | None, "draw only the part below this node"] = None,
    ) -> str:
        """Draw the session's tree as text, with each open cursor where it is."""
        here: dict[int, str] = {}
        for cursor in tree.cursors():
            state = tree.cursor(cursor)
            labels = " ".join(state.labels)
            mark = f"{cursor} {labels}".rstrip()
            here[state.at] = here.get(state.at, "") + f"  ◂ {mark}"
        roots = [at] if at is not None else [n.id for n in _roots(tree.tree)]
        return "\n".join(line for root in roots for line in tree_lines(tree.tree, root, here))

    async def export(
        self,
        cursor: Cursor,
        path: Annotated[Path | None, "a new Markdown file to write (none: answer with it)"] = None,
        thinking: Annotated[bool, "include the model's thinking"] = False,
    ) -> str:
        """Write this conversation as Markdown, as `tau export` does without its header."""
        text = to_markdown(cursor.walk(), thinking=thinking)
        if path is None:
            return text
        target = path if path.is_absolute() else self._cwd / path
        try:
            with target.open("x", encoding="utf-8") as file:  # "x": never overwrite
                file.write(text)
        except FileExistsError:
            raise CommandFailed(f"{path} exists: name another file, or remove it first") from None
        except OSError as e:
            raise CommandFailed(f"cannot write {path}: {e.strerror}") from None
        return f"wrote {len(text.splitlines())} lines to {path}"


def _refuse_taken(cursor: Cursor, label: str) -> None:
    """`CommandFailed` if a cursor, open or closed, already has `label`: moving it off that
    cursor would lose that cursor's name."""
    try:
        holder = cursor.label(label)
    except NoSuchLabel:
        return
    raise CommandFailed(f"cursor {holder} is labelled {label!r}: choose another label")


def _roots(tree: Tree) -> Iterator[Node]:
    """Every root of `tree`: the first, and any detached one."""
    for id in range(len(tree)):
        node = tree.node(id)
        if node.parent is None:
            yield node
