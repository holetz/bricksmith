"""Genie usage rows read straight from the project's usage tables, for the commands that took exported files.

A :class:`~bricksmith.tasks.GenieUsageTable` declares its kind in the ``genie_usage`` option, so the project's tasks
say, offline, which logical table holds each kind and the target's naming says its physical name (:func:`resolve`).
:func:`load` then reads one kind through a :class:`~bricksmith.monitor.stability.sql.SqlRunner`: each statement selects
only the columns the checks read (never the message text columns of ``TEXT_COLUMNS``), for a bounded window, and every
value travels as a named parameter. The rows come back as the dictionaries the file readers return, so the commands
take either source unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from bricksmith.errors import UsageError, ValidationError
from bricksmith.monitor.genie_cost import GenieBudget
from bricksmith.tasks.genie_usage import OPTION_KEY, SCHEMAS, TEXT_COLUMNS

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.monitor.stability.sql import SqlRunner

#: The kinds the Genie health checks read.
KINDS: Final = ("messages", "benchmarks", "feedback", "agent_cost")
#: The columns each kind is read with: what the checks use, and never a column of ``TEXT_COLUMNS``.
READ_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = {
    "messages": ("space_id", "message_id", "created_at", "created_date", "failed", "rating", "has_sql"),
    "benchmarks": (
        "space", "space_id", "run_id", "run_at", "question", "verdict", "sql", "revision", "target", "regression",
    ),
    "feedback": ("space_id", "message_id", "source", "rating", "triage_class", "decision", "recorded_at"),
    "agent_cost": ("usage_date", "space_id", "method", "list_cost", "complete"),
}  # fmt: skip
#: The column each kind's window is bound on.
TIME_COLUMN: Final[Mapping[str, str]] = {
    "messages": "created_at",
    "benchmarks": "run_at",
    "feedback": "recorded_at",
    "agent_cost": "usage_date",
}
#: The statement bound, in seconds, of one read.
STATEMENT_SECONDS: Final = 120
#: How far back the benchmark runs are read when a command names no window.
BENCHMARK_DAYS: Final = 90
_PART = re.compile(r"^[A-Za-z0-9_]+$")
_PARTS = 3


@dataclass(frozen=True)
class UsageTables:
    """The physical table of each usage kind the project declares, for one target."""

    tables: Mapping[str, str]

    def missing(self, kinds: Iterable[str] = KINDS) -> tuple[str, ...]:
        """Return the kinds in ``kinds`` the project declares no table for, in order."""
        return tuple(kind for kind in kinds if kind not in self.tables)

    def require(self, kinds: Iterable[str]) -> None:
        """Refuse, naming each one, a kind among ``kinds`` that has no declared table."""
        absent = self.missing(kinds)
        if absent:
            msg = (
                f"no GenieUsageTable of kind {', '.join(absent)} is declared for this target; "
                "declare one (usage = '<kind>') or pass the rows as a file"
            )
            raise UsageError(msg)


def resolve(root: Path | str, *, target: str | None = None, context: ExecutionContext | None = None) -> UsageTables:
    """Return the physical table of each Genie usage kind declared under ``root`` for ``target``.

    A kind declared by two tasks is a validation error naming both; a kind never declared is simply absent.
    """
    from bricksmith.graph.build import load_graph  # noqa: PLC0415 - discovery runs only when tables are resolved

    graph = load_graph(root, context=context, target=target)
    physical = {output.name: output.physical for output in graph.outputs}
    found: dict[str, list[tuple[str, str]]] = {}
    for node in graph.tasks:
        option = node.metadata.get(OPTION_KEY)
        if not isinstance(option, dict) or not node.outputs:
            continue
        kind = str(option.get("kind", ""))
        found.setdefault(kind, []).append((node.id, physical.get(node.outputs[0], node.outputs[0])))
    twice = {kind: items for kind, items in found.items() if len(items) > 1}
    if twice:
        kind, items = min(twice.items())
        msg = f"two Genie usage tables declare usage = {kind!r}: {' and '.join(sorted(task for task, _ in items))}"
        raise ValidationError(msg)
    return UsageTables({kind: items[0][1] for kind, items in found.items() if kind in KINDS})


def _quoted(table: str) -> str:
    parts = table.split(".")
    if len(parts) != _PARTS or not all(_PART.match(part) for part in parts):
        msg = f"{table!r} is not a catalog.schema.table name"
        raise ValidationError(msg)
    return ".".join(f"`{part}`" for part in parts)


def statement(kind: str, table: str) -> str:
    """Return the ``SELECT`` of ``kind`` over ``table``: the read columns, rows at or after ``:since``, oldest first."""
    columns = READ_COLUMNS[kind]
    restricted = set(TEXT_COLUMNS[kind]) & set(columns)
    unknown = set(columns) - set(SCHEMAS[kind])
    if restricted or unknown:
        msg = f"{kind}: columns {sorted(restricted | unknown)} cannot be read"
        raise ValidationError(msg)
    time = TIME_COLUMN[kind]
    cast = "DATE" if kind == "agent_cost" else "TIMESTAMP"
    select = ", ".join(f"`{column}`" for column in columns)
    # the names are fixed or validated and the value is a parameter
    return f"SELECT {select} FROM {_quoted(table)} WHERE `{time}` >= CAST(:since AS {cast}) ORDER BY `{time}`"  # noqa: S608


def load(runner: SqlRunner, tables: UsageTables, kind: str, *, since: datetime) -> list[dict[str, Any]]:
    """Return the rows of ``kind`` at or after ``since`` (UTC) through ``runner``; the kind must be declared."""
    tables.require([kind])
    stamp = since.astimezone(UTC).strftime("%Y-%m-%d") if kind == "agent_cost" else since.astimezone(UTC).isoformat()
    return runner.run(statement(kind, tables.tables[kind]), {"since": stamp})


def benchmark_since(now: datetime) -> datetime:
    """Return how far back benchmark runs are read."""
    return now - timedelta(days=BENCHMARK_DAYS)


def budgets_for(budgets: Sequence[GenieBudget], key: str, space_ids: Iterable[str]) -> tuple[GenieBudget, ...]:
    """Return the budget declared for the agent ``key`` once per deployed id in ``space_ids``.

    ``[genie.budgets]`` is keyed by the declared agent key while the cost rows and the doctor speak space ids; a key
    that is itself a space id also counts. Nothing declared for ``key`` returns ``()``.
    """
    ids = [space_id for space_id in dict.fromkeys(space_ids) if space_id]
    found: list[GenieBudget] = []
    for budget in budgets:
        if budget.agent == key:
            found += [GenieBudget(space_id, budget.monthly, budget.thresholds) for space_id in ids or [key]]
        elif budget.agent in ids:
            found.append(budget)
    return tuple(dict.fromkeys(found))


__all__ = [
    "BENCHMARK_DAYS",
    "KINDS",
    "READ_COLUMNS",
    "STATEMENT_SECONDS",
    "TIME_COLUMN",
    "UsageTables",
    "benchmark_since",
    "budgets_for",
    "load",
    "resolve",
    "statement",
]
