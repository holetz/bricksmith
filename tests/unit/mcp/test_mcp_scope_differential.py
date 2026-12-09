"""Differential check of the ``query`` refusal: no statement refused before the lexer is ever accepted.

The oracle is the refusal as it stood before the lexer (raw text only), frozen here. About 19,000 synthetic statements
are drawn from pieces that mix sliced names with the shapes the lexer reads: literals, comments, quoted identifiers,
qualified functions, ``EXECUTE``, JSON path fields, and line comments ended by a lone ``\\r`` or continued over
a backslash-newline. Every statement the oracle refuses must still be refused.

Run: ``uv run pytest tests/unit/mcp/test_mcp_scope_differential.py -q``
"""

from __future__ import annotations

import random
import re
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.mcp.scope import Scope

if TYPE_CHECKING:
    from pathlib import Path

PROJECT = """
[project]
name = "shop"

[targets.dev]
schema_prefix = "dev_"

[slice]
dimension = "region"

[slice.tables]
"{key}" = "region_code"

[slice.defaults]
dev = "north"
"""

#: Statements drawn per sliced key; two keys make about 19,000 in all.
DRAWS = 9500

# The refusal before the lexer, frozen as the oracle: whatever it refuses must stay refused.
_ORACLE_COMMENT = re.compile(r"/\*.*?\*/|--[^\n]*", re.DOTALL)
_ORACLE_DOT = re.compile(r"\s*\.\s*")
_ORACLE_CHAINS = (re.compile(r"(?<![\w.])\w+(?:\.\w+)*"), re.compile(r"(?<![\w.-])[\w-]+(?:\.[\w-]+)*"))


def _oracle_refuses(statement: str, key: str) -> bool:
    def parts(name: str) -> tuple[str, ...]:
        return tuple(name.casefold().split("."))

    def matches(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
        size = min(len(left), len(right))
        return left[-size:] == right[-size:]

    readings = tuple(
        _ORACLE_DOT.sub(".", text.replace("`", mark).replace('"', mark)).casefold()
        for text in (statement, _ORACLE_COMMENT.sub(" ", statement))
        for mark in ("", " ")
    )
    chains = {parts(chain) for text in readings for pattern in _ORACLE_CHAINS for chain in pattern.findall(text)}
    references = {chain[:end] for chain in chains for end in range(1, len(chain) + 1)}
    plain = statement.replace("`", "").casefold()
    return any(matches(reference, parts(key)) for reference in references) or bool(
        re.search(rf"(?<![\w.]){re.escape(key.casefold())}(?![\w.])", plain)
    )


_PIECES = (
    "SELECT", "*", "FROM", "JOIN", "WHERE", "AS", "t", "x", "1", ",", ".", " . ", ":", "::", "-", "(", ")", "'", '"',
    "`", "--", "/*", "*/", "\n", " ", "", "r", "\\", "execute", "EXECUTE", "IMMEDIATE", "x:from", "x:a", "'execute'",
    "-- execute\n", "/* execute */", "system", "builtin", "system.builtin.", "read_files", "table_changes",
    "IDENTIFIER", "('/Volumes/x')", "my-cat", "main", "shop", "orders", "items", "Orders", "orders-x", "x-my",
    "\r", "\r\n", "\\\n", "\\\r\n", "-- x\r", "-- x\\\n", "-- execute\r", "--\\",
)  # fmt: skip


@pytest.mark.parametrize("key", ["main.shop.orders", "my-cat.shop.orders"])
def test_no_statement_refused_before_the_lexer_is_accepted(tmp_path: Path, key: str) -> None:
    (tmp_path / "bricksmith.toml").write_text(PROJECT.format(key=key), encoding="utf-8")
    chosen = Scope(tmp_path, "north", target="dev", environ={}, aliases=lambda _: ())
    draw = random.Random(498)  # noqa: S311 - a fixed corpus, not a secret
    glued = (f"{key}-x", f"x-{key}", f"{key.upper()}-y", key.replace(".", " . "), f"`{key}`", f"'{key}'", key)
    refused, accepted, reasons = 0, [], set()
    for _ in range(DRAWS):
        pieces = [draw.choice(_PIECES + glued) for _ in range(draw.randint(1, 10))]
        sql = draw.choice(("", " ")).join(pieces)
        if not _oracle_refuses(sql, key):
            continue
        refused += 1
        try:
            chosen.refuse(sql)
        except ValidationError as error:
            reasons.add(str(error).split(":", 1)[0])
        else:
            accepted.append(sql)
    assert accepted == []
    assert reasons == {"query refused"}
    assert refused > DRAWS // 4
