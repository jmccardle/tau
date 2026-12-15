"""Building a new line (D24 sections 2 and 9): what compaction and prune share.

A **line** is a walk. Compaction, prune and `/clear` each write a shorter one beside the old: under
the end of the prefix they append copies of the nodes they keep (`copied_from`), and any node they
compute (a summary, a pruned transcript, a reply with its reasoning dropped) carries
`derived_from`. A `Config` is a value (D39 section 1), so the settings the new line starts with
(its leading run of `Config` nodes) are not copied where they are already there: one node at a
time down the chain, an equal `Config` child of the node above is the new line's node, as it
stands (with whatever provenance it has, and no copy mark). The cursor then moves onto the new
line, and the old one stays in the tree. Nothing here decides what to keep; that is the
extension's.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from tau._core import Body, Node
from tau._handles import Cursor
from tau._value_nodes import equal_child


@dataclass(frozen=True)
class Planned:
    """One node of a new line before it is written: its body and where it came from."""

    body: Body
    copied_from: int | None = None
    derived_from: int | None = None


def copy_of(node: Node) -> Planned:
    """`node` repeated verbatim."""
    return Planned(node.body, copied_from=node.id)


def prefix_length(walk: Sequence[Node]) -> int:
    """How many nodes at the start of `walk` are its prefix: the root `Config` and the `System`
    nodes before the first other message (the prompt-cache prefix every cursor shares), with any
    `Config` between them (a model chosen before the first message). It ends at the last of those
    `System` nodes, so a new line hung under its last node keeps all of them."""
    length = 1 if walk and isinstance(walk[0].body, Body.Config) else 0
    for i, node in enumerate(walk):
        if isinstance(node.body, Body.System):
            length = i + 1
        elif not isinstance(node.body, Body.Config):
            break
    return length


def write_line(cursor: Cursor, parent: int, planned: Sequence[Planned]) -> list[int]:
    """Append `planned` as a chain under `parent`, one node under the last, and return the ids of
    the line in order. While `planned` is still in its leading run of `Config` nodes, an equal
    `Config` child of the node above (`equal_child`) is used as it is, instead of a node
    appended. Nothing moves a cursor; the caller does that."""
    ids: list[int] = []
    last = parent
    leading = True
    for node in planned:
        leading = leading and isinstance(node.body, Body.Config)
        found = equal_child(cursor.tree, last, node.body) if leading else None
        last = (
            found
            if found is not None
            else cursor.append(
                last, node.body, copied_from=node.copied_from, derived_from=node.derived_from
            )
        )
        ids.append(last)
    return ids
