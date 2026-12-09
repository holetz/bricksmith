"""Period presence: the inspector a plan consults and the listing of periods missing from a range."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Protocol

from bricksmith.errors import UsageError
from bricksmith.params import expand_periods

if TYPE_CHECKING:
    from collections.abc import Sequence

    from bricksmith.graph.model import TaskGraph
    from bricksmith.params import DateWindow
    from bricksmith.runner.io import TableIO


class PeriodInspector(Protocol):
    """Tells whether a period's slice of a table already holds rows; it never writes."""

    def has_rows(self, physical: str, column: str, key: str) -> bool:
        """Return whether ``physical`` exists and has a row with ``column`` equal to the period key."""
        ...


def inspector_of(table_io: TableIO) -> PeriodInspector:
    """Return ``table_io`` as a period inspector, or refuse when its backend cannot inspect tables."""
    if not callable(getattr(table_io, "has_rows", None)):
        msg = f"{type(table_io).__name__} cannot inspect periods; --skip-present needs a backend with has_rows"
        raise UsageError(msg)
    return table_io  # type: ignore[return-value]


@dataclass(frozen=True)
class Gap:
    """A period of a task's table that holds no rows."""

    task_id: str
    physical: str
    column: str
    period: str

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form."""
        return {"column": self.column, "period": self.period, "physical": self.physical, "task_id": self.task_id}


def find_gaps(
    graph: TaskGraph, window: DateWindow, inspector: PeriodInspector, roots: Sequence[str] = ()
) -> tuple[Gap, ...]:
    """List, task by task and oldest first, the periods ending in ``window`` that hold no rows.

    Only enabled period tasks matching ``roots`` (all when empty) are inspected; a period that ends
    before the task's ``period_start`` is not a gap. The inspector reads, it never writes.
    """
    outputs = {o.name: o.physical for o in graph.outputs}
    found: list[Gap] = []
    for task_id in graph.order():
        node = graph.task(task_id)
        declared = node.metadata.get("period")
        if not node.enabled or not isinstance(declared, dict) or not node.outputs:
            continue
        bare = task_id.split("[", 1)[0]
        if roots and not any(fnmatch.fnmatchcase(task_id, p) or fnmatch.fnmatchcase(bare, p) for p in roots):
            continue
        start = declared.get("start")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        floor = date.fromisoformat(start) if isinstance(start, str) else None
        column = str(declared["column"])  # pyright: ignore[reportUnknownArgumentType]
        physical = outputs[node.outputs[0]]
        for period in expand_periods(window.start, window.end, str(declared["type"])):  # pyright: ignore[reportUnknownArgumentType]
            if floor is not None and period.end < floor:
                continue
            if not inspector.has_rows(physical, column, period.key):
                found.append(Gap(task_id, physical, column, period.key))
    return tuple(found)
