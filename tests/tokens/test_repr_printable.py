"""A string a template prints inside a list is `repr`'d: every code point of Unicode must come out
as Python's own `repr` has it (which characters print as themselves is `str.isprintable`, and is
a table made from `unicodedata`: scripts/pyprintable.py)."""

import re
import unicodedata
from collections.abc import Callable
from pathlib import Path

import pytest

from tau_tokens import ChatTemplate

TABLE = Path(__file__).parents[2] / "crates/tau-tokens/src/pyprintable.rs"
BATCH = 0x4000


def table_version() -> str:
    """The Unicode version the generated table records."""
    found = re.search(r'UNICODE_VERSION: &str = "([^"]+)"', TABLE.read_text(encoding="utf-8"))
    assert found, f"{TABLE} records no Unicode version"
    return found.group(1)


def every_code_point() -> list[int]:
    return [*range(0xD800), *range(0xE000, 0x110000)]  # all but the surrogates


def the_edges() -> list[int]:
    """The code points where printing changes: each side of every edge of `str.isprintable`,
    all of ASCII, and each side of the widths of an escape (\\x, \\u, \\U)."""
    codes = every_code_point()
    printable = list(map(str.isprintable, map(chr, codes)))
    edges = {
        c
        for i in range(1, len(codes))
        if printable[i] != printable[i - 1]
        for c in (codes[i - 1], codes[i])
    }
    edges |= set(range(0x80)) | {0xFF, 0x100, 0xFFFF, 0x10000, 0x10FFFF}
    return sorted(edges)


@pytest.mark.parametrize(
    "codes",
    [
        pytest.param(the_edges, id="edges"),
        pytest.param(every_code_point, id="every", marks=pytest.mark.release),
    ],
)
def test_code_points_print_as_python_repr_prints_them(codes: Callable[[], list[int]]) -> None:
    """Every build renders the edges of the table; a release renders all 1.1 million."""
    if unicodedata.unidata_version != table_version():
        pytest.skip(
            f"the table is Unicode {table_version()}, this Python is {unicodedata.unidata_version}"
        )
    template = ChatTemplate("{% for m in messages %}{{ [m.content] }}\n{% endfor %}")
    points = codes()
    for start in range(0, len(points), BATCH):
        batch = points[start : start + BATCH]
        got = template.render([{"role": "user", "content": chr(c)} for c in batch])
        want = "".join(f"{[chr(c)]!r}\n" for c in batch)
        if got != want:
            pairs = zip(batch, got.split("\n"), want.split("\n"), strict=False)
            bad = next(c for c, g, w in pairs if g != w)
            pytest.fail(f"U+{bad:04X}: got {chr(bad)!r}, Python prints {[chr(bad)]!r}")


def test_a_combining_mark_and_a_space_separator_print_as_python_prints_them() -> None:
    text = "e" + chr(0x301) + chr(0x3000) + chr(0x378)
    template = ChatTemplate("{{ [messages[0].content] }}")
    assert template.render([{"role": "user", "content": text}]) == repr([text])
    assert repr([text]) == "['e" + chr(0x301) + "\\u3000\\u0378']"
