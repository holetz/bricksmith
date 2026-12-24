"""The terms and definitions of a project's ``docs/glossary.md``, for the Help screen.

A term is a list item that opens with the term in bold or as a link, then a dash or a colon and its definition::

    * **Spine** — the population of keys and closings.
    * [Grain](how-to/registry.md) — the columns that identify one row.

When the file has a ``Terms`` heading, only its section is read, and every list item or table row in it that does not
have that shape is counted as left out. The file is read only when it is a regular file inside the project of at most
:data:`MAX_BYTES`; no message names anything but :data:`PATH`.
"""

from __future__ import annotations

import os
import re
import stat
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PATH = "docs/glossary.md"
MAX_BYTES = 256 * 1024

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")
# a comment opens a line and may span several, or opens and closes inside one: "<!--" in the middle of a text is text
_COMMENT = re.compile(r"^[ \t]*<!--.*?(?:-->|\Z)|<!--(?:(?!<!--)[^\n])*?-->", re.DOTALL | re.MULTILINE)
_ITEM = re.compile(r"^( *)((?:[-*+]|\d{1,9}[.)])\s+)(.*)$")  # the indent, the marker and its space, the content
_NESTED = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_OPENS = ("**", "__", "[")
_TERM = re.compile(r"^(?:\*\*(.+?)\*\*|__(.+?)__|\[([^\]]+)\]\((?:[^()]|\([^()]*\))*\))\s*(.*)$")
_SEPARATOR = re.compile(r"^(?:[\u2014\u2013:]|--?(?=\s))\s*")
# an address may hold one level of parentheses ("Bud_(botany)")
_LINK = re.compile(r"\[([^\[\]]+)\]\(((?:[^()]|\([^()]*\))*)\)")


class Unreadable(Exception):  # noqa: N818 - a signal carrying the reason the screen shows
    """The glossary is there and could not be read; the message is safe to show."""


def read(project: Path) -> dict[str, Any]:
    """Return the glossary of ``project``: whether there is one, its terms and how many entries were left out."""
    text = _text(project)
    if text is None:
        return {"present": False, "terms": [], "skipped": 0}
    terms, skipped = parse(text)
    return {"present": True, "terms": terms, "skipped": skipped}


def _text(project: Path) -> str | None:
    """Return the file's text, ``None`` when the project has none, or refuse with the reason."""
    try:
        home = project.resolve()
        try:
            os.lstat(home / PATH)
        except (FileNotFoundError, NotADirectoryError):
            return None
        path = (home / PATH).resolve(strict=True)
        if not path.is_relative_to(home):
            msg = f"{PATH} points outside the project"
            raise Unreadable(msg)
        if not stat.S_ISREG(path.stat().st_mode):  # a folder, or a pipe whose open would never return
            msg = f"{PATH} is not a file"
            raise Unreadable(msg)
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            msg = f"{PATH} is larger than {MAX_BYTES // 1024} KB"
            raise Unreadable(msg)
        return data.decode("utf-8-sig")
    except (OSError, RuntimeError, ValueError) as error:  # the text of these may name what a link points to
        msg = f"{PATH} cannot be read ({type(error).__name__})"
        raise Unreadable(msg) from None


def _lines(text: str) -> list[str]:
    """Return the lines that are prose: no front matter, no comment and nothing inside a code fence."""
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0].rstrip() == "---":
        end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), 0)
        lines = lines[end + 1 :] if end else lines
    kept, fence = [], ""
    for line in lines:
        opened = _FENCE.match(line)
        # a fenced line is left blank, which keeps the blocks around the fence apart
        kept.append("" if fence or opened else line)
        if fence:
            fence = "" if opened and opened.group(1) == fence else fence
        elif opened:
            fence = opened.group(1)
    return _COMMENT.sub("", "\n".join(kept)).split("\n")


def _terms_section(lines: list[str]) -> list[str] | None:
    """Return the lines under the ``Terms`` heading, with its lower headings, or ``None`` when there is none."""
    level, found = 0, []
    for line in lines:
        heading = _HEADING.match(line)
        if not level:
            if heading and heading.group(2).rstrip(" \t#").casefold() == "terms":
                level = len(heading.group(1))
        elif heading and len(heading.group(1)) <= level:
            break
        else:
            found.append(line)
    return found if level else None


def _blocks(lines: list[str]) -> Iterator[tuple[str, str]]:
    """Yield each top-level list item with its continuation lines (``item``) and each table body row (``row``)."""
    item: list[str] = []
    blank, table, content = False, 0, 0
    for line in [*lines, "#"]:
        # as CommonMark has it: set in by less than the open item's content, a marker starts a sibling, else it is
        # nested; with no item open, one set in by four or more is code
        found = _ITEM.match(line.expandtabs(4))
        if found and len(found[1]) >= (content if item else 4):
            found = None
        indented = line[:1] in (" ", "\t")
        ends = found or _HEADING.match(line) or line == "#" or line.startswith(("|", ">")) or (blank and not indented)
        if item and ends and line.strip():
            yield "item", " ".join(item)
            item = []
        table = table + 1 if line.startswith("|") else 0
        if table > 2:  # noqa: PLR2004 - a header and its rule come first
            yield "row", line
        if found:
            indent, marker = found[1], found[2]
            spaced = len(marker) - len(marker.rstrip())
            content = len(indent) + (len(marker) if spaced <= 4 else len(marker.rstrip()) + 1)  # noqa: PLR2004
            item = [found[3].strip()]
        elif item and line.strip():
            item.append(_NESTED.sub("", line).strip())
        blank = not line.strip()


def _term(item: str) -> dict[str, str] | None:
    """Return the term and definition of one list item, or ``None`` when it does not have the shape."""
    found = _TERM.match(item)
    if found is None:
        return None
    term = next(group for group in found.groups()[:3] if group is not None).strip()
    rest = found.group(4)
    separator = _SEPARATOR.match(rest)
    if separator is None and not term.endswith(":"):
        return None
    definition = rest[separator.end() if separator else 0 :].strip()
    term = _LINK.sub(r"\1", term).rstrip(":").strip()
    if not term or not definition:
        return None
    # a link to another document of the repository leads nowhere in the portal: only its words are kept
    definition = _LINK.sub(lambda m: m[0] if m[2].startswith(("http://", "https://")) else m[1], definition)
    return {"term": term, "definition": definition}


def parse(text: str) -> tuple[list[dict[str, str]], int]:
    """Return the terms of a glossary's text, in its order, and how many of its entries were left out."""
    lines = _lines(text)
    section = _terms_section(lines)
    terms, skipped = [], 0
    for kind, block in _blocks(lines if section is None else section):
        entry = _term(block) if kind == "item" else None
        if entry:
            terms.append(entry)
        elif section is not None or (kind == "item" and block.startswith(_OPENS)):
            skipped += 1
    return terms, skipped


__all__ = ["MAX_BYTES", "PATH", "Unreadable", "parse", "read"]
