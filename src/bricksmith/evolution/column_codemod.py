"""Rewrite references to renamed columns in a repository, scoped to the files that name a renamed table.

A file is in scope when it mentions a mapped table's name (its last part) as a whole identifier, so a plain, two-part,
three-part or backtick-quoted reference all count. In scope, every renamed top-level column is rewritten as a whole
identifier (``cust_no`` and ``o.cust_no`` alike) and every renamed nested field by its dotted path, case-sensitively.
A file that names two tables renaming the same column to different names is ambiguous: it is reported and left as it
is. The map and its journal are never rewritten. :func:`plan_column_codemod` reads only; ``apply_codemod`` writes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.evolution.codemod import DEFAULT_INCLUDE, CodemodPlan, FileEdit, _files
from bricksmith.evolution.column_rename import final_paths

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from bricksmith.evolution.column_rename import ColumnRenameMap


@dataclass(frozen=True)
class Ambiguous:
    """A file left untouched because two of the tables it names rename one column differently."""

    relative: str
    column: str
    targets: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"path": self.relative, "column": self.column, "targets": list(self.targets)}


@dataclass(frozen=True)
class ColumnCodemodPlan:
    """The file edits and the files skipped as ambiguous."""

    plan: CodemodPlan
    ambiguous: tuple[Ambiguous, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {**self.plan.to_dict(), "ambiguous": [a.to_dict() for a in self.ambiguous]}

    def to_text(self) -> str:
        """Return the unified diffs, the ambiguous files and a summary line."""
        lines = [f"ambiguous, left as is: {a.relative}: {a.column} -> {' or '.join(a.targets)}" for a in self.ambiguous]
        return "".join(f"{line}\n" for line in lines) + self.plan.to_text()


def _mentions(text: str, table: str) -> bool:
    leaf = table.rpartition(".")[2]
    return re.search(rf"(?<!\w){re.escape(leaf)}(?!\w)", text, re.IGNORECASE) is not None


def _renames_in_scope(
    text: str, tables: Mapping[str, Mapping[str, str]]
) -> tuple[dict[str, str], tuple[str, tuple[str, ...]] | None]:
    """Return old path to final path for the tables ``text`` names, or the first ambiguous column it uses."""
    found: dict[str, set[str]] = {}
    for table, renames in tables.items():
        if renames and _mentions(text, table):
            for old, new in final_paths(renames).items():
                found.setdefault(old, set()).add(new)
    for old, targets in sorted(found.items()):
        if len(targets) > 1 and re.search(rf"(?<!\w){re.escape(old)}(?!\w)", text):
            return {}, (old, tuple(sorted(targets)))
    return {old: next(iter(targets)) for old, targets in found.items()}, None


def rewrite_columns(text: str, renames: Mapping[str, str]) -> tuple[str, int]:
    """Return ``text`` with every old path replaced by its new one in a single pass, and how many were replaced."""
    if not renames:
        return text, 0
    alternatives = "|".join(re.escape(old) for old in sorted(renames, key=len, reverse=True))
    pattern = re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)")
    return pattern.subn(lambda m: renames[m.group(0)], text)


def plan_column_codemod(
    root: Path | str,
    rename_map: ColumnRenameMap,
    include: Iterable[str] = DEFAULT_INCLUDE,
    *,
    exclude: Iterable[Path | str] = (),
) -> ColumnCodemodPlan:
    """Find every in-scope file under ``root`` that references a renamed column (read-only)."""
    base = Path(root)
    skipped = {Path(p).resolve() for p in exclude}
    edits: list[FileEdit] = []
    ambiguous: list[Ambiguous] = []
    for path in _files(base, include):
        if path.resolve() in skipped:
            continue
        try:
            before = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        relative = path.relative_to(base).as_posix()
        renames, conflict = _renames_in_scope(before, rename_map.tables)
        if conflict is not None:
            ambiguous.append(Ambiguous(relative, *conflict))
            continue
        after, count = rewrite_columns(before, renames)
        if count:
            edits.append(FileEdit(path, relative, count, before, after))
    return ColumnCodemodPlan(CodemodPlan(base, tuple(edits)), tuple(ambiguous))
