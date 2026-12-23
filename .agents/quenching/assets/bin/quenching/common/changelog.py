"""The changelog entry as the one source of a release's notes (spec 2630).

A `CHANGELOG.md` keeps one `## <version>` heading per release, optionally preceded by an
`## Unreleased` heading where merges accumulate. The annotated tag, the GitHub Release and the
Azure tag all read the same body: the lines from an entry's heading to the next `## ` heading."""
from __future__ import annotations

import re

HEADING_RE = re.compile(r"^##\s+([^\s#]+)\s*$", re.MULTILINE)
UNRELEASED = "Unreleased"


def _span(text: str, name: str) -> tuple[int, int, int] | None:
    """(heading start, body start, body end) of the `## <name>` entry, or None."""
    headings = list(HEADING_RE.finditer(text))
    for i, m in enumerate(headings):
        if m.group(1).lower() == name.lower():
            end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
            return m.start(), m.end(), end
    return None


def has_entry(text: str, version: str) -> bool:
    return any(m.group(1) == version for m in HEADING_RE.finditer(text))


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
    the first `## ` heading, or at the end of a file that has none."""
    if has_entry(text, version):
        return text
    block = f"## {version}\n\n{body.strip()}\n\n" if body.strip() else f"## {version}\n\n"
    span = _span(text, UNRELEASED)
    if span is not None:
        return text[:span[0]] + block + text[span[2]:].lstrip("\n")
    first = HEADING_RE.search(text)
    if first is not None:
        return text[:first.start()] + block + text[first.start():]
    head = text.rstrip("\n")
    return (head + "\n\n" if head else "") + block


def tag_message(subject: str, body: str | None) -> str:
    """The annotated tag's message: the subject line, then the entry's body when it has one."""
    return f"{subject}\n\n{body.strip()}\n" if body and body.strip() else f"{subject}\n"
