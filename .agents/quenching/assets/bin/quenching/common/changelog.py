"""The changelog entry as the one source of a release's notes (spec 2630).

A `CHANGELOG.md` keeps one `## <version>` heading per release, optionally preceded by an
`## Unreleased` heading where merges accumulate. The annotated tag, the GitHub Release and the
Azure tag all read the same body: the lines from an entry's heading to the next `## ` line of any
kind (`###` stays inside); one inside a code fence or an HTML comment block is content. `## X.Y.Z - date` and `## [X.Y.Z] - date` are the entry of X.Y.Z; what
this module writes stays `## X.Y.Z`."""
from __future__ import annotations

import re

HEADING_RE = re.compile(r"^##[ \t]+([^\n]*)", re.MULTILINE)
_NAME_RE = re.compile(r"(?:\[([^\]\s]+)\]|([^\s#\[\]]+))(?:[ \t]+[-–—][ \t]+\d{4}-\d{2}-\d{2})?")
_VERSIONED_RE = re.compile(r"\[?v?\d+\.\d+")
_FENCE_RE = re.compile(r"[ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*(`{3,}(?=[^`]*$)|~{3,})")
_ITEM_RE = re.compile(r"[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]")
UNRELEASED = "Unreleased"


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _block_end(lines: list[str], at: int) -> int:
    """The line after the code fence or HTML comment block opened at `lines[at]`; `at + 1` when it
    opens none, or never closes: its opening line is then ordinary text."""
    line = lines[at]
    if re.match(r" {0,3}<!--", line) and "-->" not in line:
        return next((i + 1 for i in range(at + 1, len(lines)) if "-->" in lines[i]), at + 1)
    opened = _FENCE_RE.match(line)
    if not opened:
        return at + 1
    mark, column = opened.group(1), opened.start(1)
    # A list item's fence ends with the item, so a later block's mark never closes it.
    parent = next((l for l in reversed(lines[:at]) if l.strip() and _indent(l) < column), "")
    in_item = _ITEM_RE.match(line) or (column >= 2 and _ITEM_RE.match(parent))
    close = re.compile(rf"[ \t]{{0,{column + 3}}}{mark[0]}{{{len(mark)},}}[ \t]*")
    for i in range(at + 1, len(lines)):
        if in_item and lines[i].strip() and _indent(lines[i]) < column:
            break
        if close.fullmatch(lines[i]):
            return i + 1
    return at + 1


def _headings(text: str) -> list[re.Match]:
    """Every `## ` line of `text` that is a heading, in order: the one reading of this module."""
    raw = text.split("\n")
    lines = [line.rstrip("\r") for line in raw]
    found, at, offset = [], 0, 0
    while at < len(lines):
        if m := HEADING_RE.match(text, offset):
            found.append(m)
        after = _block_end(lines, at)
        offset += sum(len(line) + 1 for line in raw[at:after])
        at = after
    return found


def _name(heading: re.Match) -> str | None:
    """What a `## ` line is the entry of; None for a heading that only ends the entry above it."""
    found = _NAME_RE.fullmatch(heading.group(1).strip())
    return (found.group(1) or found.group(2)) if found else None


def _span(text: str, name: str) -> tuple[int, int, int] | None:
    """(heading start, body start, body end) of the `## <name>` entry, or None."""
    headings = _headings(text)
    for i, m in enumerate(headings):
        if (_name(m) or "").lower() == name.lower():
            end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
            return m.start(), m.end(), end
    return None


def has_entry(text: str, version: str) -> bool:
    return any(_name(m) == version for m in _headings(text))


def entry_body(text: str, name: str) -> str | None:
    """The body of `## <name>`, stripped; None when the heading is absent."""
    span = _span(text, name)
    return None if span is None else text[span[1]:span[2]].strip()


def unreleased_body(text: str) -> str:
    return entry_body(text, UNRELEASED) or ""


def insert_entry(text: str, version: str, body: str) -> str:
    """`text` with `## <version>` carrying `body`, idempotent.

    An existing `## <version>` is left as it is. An `## Unreleased` heading is promoted in place
    (its body replaced by `body`, which the caller built from it); otherwise the entry goes before
    the first version heading, else before the first one-word `## ` heading, or at the end."""
    if has_entry(text, version):
        return text
    block = f"## {version}\n\n{body.strip()}\n\n" if body.strip() else f"## {version}\n\n"
    span = _span(text, UNRELEASED)
    if span is not None:
        return text[:span[0]] + block + text[span[2]:].lstrip("\n")
    headings = _headings(text)
    first = next((m for m in headings if _VERSIONED_RE.match(m.group(1))),
                 next((m for m in headings if _name(m)), None))
    if first is not None:
        return text[:first.start()] + block + text[first.start():]
    head = text.rstrip("\n")
    return (head + "\n\n" if head else "") + block


def tag_message(subject: str, body: str | None) -> str:
    """The annotated tag's message: the subject line, then the entry's body when it has one."""
    return f"{subject}\n\n{body.strip()}\n" if body and body.strip() else f"{subject}\n"
