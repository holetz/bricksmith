"""Rewrite references to moved tables in a repository from the same relocation map.

The rewrite is literal: every three-part source name, plain (``c.s.t``) or backtick-quoted (```c`.`s`.`t```), matched
case-insensitively and only as a whole name, becomes its target in the same form. Two-part or unqualified names and
names built at run time are not seen. :func:`plan_codemod` reads only; :func:`apply_codemod` writes the edited files.
"""

from __future__ import annotations

import difflib
import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from bricksmith.evolution.relocate import RelocationMap

#: File name patterns scanned by default.
DEFAULT_INCLUDE: tuple[str, ...] = ("*.py", "*.sql", "*.toml", "*.json", "*.yml", "*.yaml", "*.md")
#: Directory names never entered.
SKIPPED_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist"})


@dataclass(frozen=True)
class FileEdit:
    """One file's rewrite: how many references changed and the edited text."""

    path: Path
    relative: str
    count: int
    before: str
    after: str

    def diff(self) -> str:
        """Return a unified diff of the edit."""
        return "".join(
            difflib.unified_diff(
                self.before.splitlines(keepends=True),
                self.after.splitlines(keepends=True),
                fromfile=f"a/{self.relative}",
                tofile=f"b/{self.relative}",
            )
        )


@dataclass(frozen=True)
class CodemodPlan:
    """Every file that would change."""

    root: Path
    edits: tuple[FileEdit, ...]

    @property
    def count(self) -> int:
        """Total references rewritten."""
        return sum(e.count for e in self.edits)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "root": str(self.root),
            "references": self.count,
            "files": [{"path": e.relative, "references": e.count} for e in self.edits],
        }

    def to_text(self) -> str:
        """Return the unified diffs and a summary line."""
        body = "".join(e.diff() for e in self.edits)
        return body + f"{self.count} reference(s) in {len(self.edits)} file(s)"


def _patterns(relocation: RelocationMap) -> list[tuple[re.Pattern[str], str]]:
    found: list[tuple[re.Pattern[str], str]] = []
    for move in relocation.moves:
        source, target = move.source.split("."), move.target.split(".")
        ticked = r"\.".join(f"`{re.escape(p)}`" for p in source)
        found.append((re.compile(rf"(?<![\w.`]){ticked}(?![\w`])", re.IGNORECASE), ".".join(f"`{p}`" for p in target)))
        plain = r"\.".join(re.escape(p) for p in source)
        found.append((re.compile(rf"(?<![\w.`]){plain}(?![\w`])", re.IGNORECASE), move.target))
    return found


def rewrite_text(text: str, relocation: RelocationMap) -> tuple[str, int]:
    """Return ``text`` with every source reference replaced by its target, and how many were replaced."""
    total = 0
    for pattern, replacement in _patterns(relocation):
        text, count = pattern.subn(lambda _m, r=replacement: r, text)
        total += count
    return text, total


def _files(root: Path, include: Iterable[str]) -> Iterator[Path]:
    patterns = tuple(include)
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in SKIPPED_DIRS for part in relative.parts[:-1]) or not path.is_file():
            continue
        if any(fnmatch.fnmatch(path.name, p) for p in patterns):
            yield path


def plan_codemod(root: Path | str, relocation: RelocationMap, include: Iterable[str] = DEFAULT_INCLUDE) -> CodemodPlan:
    """Find every file under ``root`` that references a source name (read-only); binary files are skipped."""
    base = Path(root)
    edits: list[FileEdit] = []
    for path in _files(base, include):
        try:
            before = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        after, count = rewrite_text(before, relocation)
        if count:
            edits.append(FileEdit(path, path.relative_to(base).as_posix(), count, before, after))
    return CodemodPlan(base, tuple(edits))


def apply_codemod(plan: CodemodPlan) -> tuple[str, ...]:
    """Write every edit of ``plan`` (bytes as read, line endings kept); return the relative paths written."""
    for edit in plan.edits:
        edit.path.write_bytes(edit.after.encode("utf-8"))
    return tuple(e.relative for e in plan.edits)
