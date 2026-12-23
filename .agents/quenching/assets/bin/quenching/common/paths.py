"""Path spellings every consumer shares: a `files:` entry as the repository path git reports
(`cq specs parallel`), and a directory as the folder name Claude Code gives it."""
from __future__ import annotations

import ntpath
import os
import posixpath
import re

NEW_ANNOTATION_RE = re.compile(r"\s*\(new\)\s*$")

# The longest folder name Claude Code writes whole; a longer one is cut here and gets a hash.
CLAUDE_NAME_MAX = 200
_BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def _utf16_units(text: str) -> list[int]:
    raw = text.encode("utf-16-le", "surrogatepass")
    return [raw[i] | raw[i + 1] << 8 for i in range(0, len(raw), 2)]


def claude_dashed(path) -> str:
    """`path` with every character outside `[A-Za-z0-9]` as `-`, the way Claude Code spells a
    directory. It counts UTF-16 units, as JavaScript does: an emoji becomes two dashes."""
    return "".join(chr(u) if u < 128 and chr(u).isalnum() else "-" for u in _utf16_units(str(path)))


def claude_project_name(path) -> str:
    """The folder Claude Code keeps a directory's sessions and memory in, under
    `~/.claude/projects/`. Measured on 2.1.347: past 200 characters the name is cut there and a
    32-bit hash of the whole path follows, in base 36."""
    name = claude_dashed(path)
    if len(name) <= CLAUDE_NAME_MAX:
        return name
    value = 0
    for unit in _utf16_units(str(path)):
        value = (value * 31 + unit) & 0xFFFFFFFF
    value = min(value, (1 << 32) - value)
    digits = ""
    while value or not digits:
        value, rest = divmod(value, 36)
        digits = _BASE36[rest] + digits
    return f"{name[:CLAUDE_NAME_MAX]}-{digits}"


def claude_legacy_name(path) -> str:
    """The older spelling of the same folder: only `\\`, `/`, `:` and `.` become `-`."""
    return "".join("-" if c in "\\/:." else c for c in str(path))


def claude_project_names(path) -> tuple[str, ...]:
    """The names a directory's folder may have on disk, the current one first."""
    return tuple(dict.fromkeys((claude_project_name(path), claude_legacy_name(path))))


def native_path(path: str, *, windows: bool | None = None) -> str:
    """An absolute path git printed (`C:/a/b`) in the form `os.path` builds (`C:\\a\\b`).

    Git on Windows prints `/`, so one directory reaches the code in two spellings and every
    equality against `os.path.join` misses. Identity outside Windows, where there is one."""
    windows = os.name == "nt" if windows is None else windows
    return ntpath.normpath(path) if windows and path else path


def repo_path(entry: str) -> str:
    """`./docs/x.md (new)` → `docs/x.md`; `src/../a.py` → `a.py`; `.github/x` keeps its dot.

    Only the reserved `(new)` annotation is dropped: `(operational)` carries no path, and any
    other trailing parenthetical is refused upstream by `specs.parse.tasks`."""
    path = NEW_ANNOTATION_RE.sub("", entry.strip()).replace("\\", "/")
    return posixpath.normpath(path).lstrip("/")


def escapes_repo(path: str) -> bool:
    """A normalised path that climbs out of the repository (`..`, `../x`)."""
    return path == ".." or path.startswith("../")
