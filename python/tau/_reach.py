"""A reply's **offer**, kept in the tree: `meta.offered` (D40, the 0.19 slice, proposed).

The driver writes, in the `meta` of each reply a sample made whose offer a `pre_sample` hook chose
(`Subject.tools`), the names of the tools that sample was offered, in the driver's order. A sample
offered every tool records nothing, which reads the same: every tool. A batch is checked against
what its reply records, so a batch pending at a restart is checked as it would have been before it
(a call outside it answers `tool not offered: X`), and its tools' `ToolCaller`s reach the same. A
reply that records none (one an extension drafted with no offer, or one written before replies
recorded it) is not checked: every tool, as before. `Jobs` records a job's **reach** in the reply
it drafts for the job's call, so the call and what it runs reach what the job's starter could.
"""

import json
from collections.abc import Sequence
from typing import cast

from tau._core import Body

OFFERED = "offered"
"""The key of `meta` that holds the names of the tools a reply's sample was offered."""


def offered_in(body: Body) -> tuple[str, ...] | None:
    """The tools the reply `body` records it was offered; `None` if it records none (or is not a
    reply). `ValueError` for a record that is not a list of names."""
    if not isinstance(body, Body.Assistant) or body.meta is None:
        return None
    meta: object = json.loads(body.meta)
    found = cast("dict[str, object]", meta).get(OFFERED) if isinstance(meta, dict) else None
    if found is None:
        return None
    if not isinstance(found, list) or not all(isinstance(n, str) for n in found):  # pyright: ignore[reportUnknownVariableType]
        raise ValueError(f"meta.{OFFERED} is a list of tool names, not {found!r}")
    return tuple(cast("list[str]", found))


def with_offered(meta: str | None, names: Sequence[str]) -> str:
    """`meta` (JSON object text, or `None`) with `names` recorded as the offer."""
    held: dict[str, object] = {} if meta is None else json.loads(meta)
    return json.dumps({**held, OFFERED: list(names)})


def reach_of(record: dict[str, object], malformed: str) -> tuple[str, ...] | None:
    """The `reach` a JSON record (a hook group, a `job` node) holds: `None` if it holds none (it
    was written before reach was recorded: every tool). `ValueError(malformed)` if it is not a
    list of names."""
    reach = record.get("reach")
    if reach is None:
        return None
    if not isinstance(reach, list) or not all(isinstance(n, str) for n in reach):  # pyright: ignore[reportUnknownVariableType]
        raise ValueError(malformed)
    return tuple(cast("list[str]", reach))
