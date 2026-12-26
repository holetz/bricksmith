"""The line ends of the append-only JSON-lines logs: what a writer starts a row with, and where a reader ends one."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def new_line(path: Path) -> str:
    r"""Return the text to write before a new row of ``path``: ``"\n"`` when the file ends in the middle of a line.

    A writer that died leaves such a line, and a row appended to it is never read again. Ask under the lock of the log,
    when it has one, and write the answer and the row in one call. What cannot be looked at, such as a pipe, a terminal
    or a file that can only be written, answers ``""``.
    """
    try:
        if not path.is_file():
            return ""
        with path.open("rb") as handle:
            if not handle.seek(0, os.SEEK_END):
                return ""
            handle.seek(-1, os.SEEK_END)
            return "" if handle.read(1) == b"\n" else "\n"
    except OSError:
        return ""


def lines(path: Path) -> list[str]:
    """Return the lines of the UTF-8 file at ``path``, ended by a newline alone: a text holds U+2028 and the like."""
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read().split("\n")
