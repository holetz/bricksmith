"""Input guard: a task runs only when its declared data inputs exist and hold rows for its period.

Standard library only. The inspector is injectable; :mod:`bricksmith.runner.inputs_spark` provides the
Spark implementation. The guard reads the plan: a producing entry that writes a period slice
(``options["partitions"] == [{column: value}]``) tells which rows the consumer needs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from bricksmith.ops.events import MISSING_INPUT, PLATFORM
from bricksmith.tasks.declaration import DATA

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.plan.model import PlanEntry

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class InputState:
    """What an inspector found: the table is there, and whether it holds any (matching) row."""

    exists: bool
    has_rows: bool = False


class InputInspector(Protocol):
    """Looks at one physical input; ``column``/``value`` restrict the rows to a period slice."""

    def inspect(self, physical: str, *, column: str | None = None, value: str | None = None) -> InputState:
        """Return the state of ``physical`` (``exists=False`` when it is not there)."""
        ...


@dataclass(frozen=True)
class InputProblem:
    """One input that stops a task: why, in words, and the telemetry class."""

    physical: str
    message: str
    error_class: str = MISSING_INPUT


def period_slices(entries: Sequence[PlanEntry]) -> dict[str, tuple[str, str]]:
    """Return ``physical -> (column, value)`` of every planned target that writes one period slice."""
    slices: dict[str, tuple[str, str]] = {}
    for entry in entries:
        for target in entry.targets:
            partitions = target.options.get("partitions")
            if not (isinstance(partitions, list) and len(partitions) == 1 and isinstance(partitions[0], dict)):
                continue
            items = list(partitions[0].items())
            if len(items) == 1 and isinstance(items[0][1], str) and _ISO_DATE.fullmatch(items[0][1]):
                slices[target.physical] = (str(items[0][0]), items[0][1])
    return slices


def _options(entry: PlanEntry) -> Mapping[str, object]:
    return entry.targets[0].options if entry.targets else {}


def _names(value: object) -> frozenset[str]:
    if isinstance(value, str):
        return frozenset({value})
    return frozenset(str(item) for item in value) if isinstance(value, (list, tuple)) else frozenset()


def declared_inputs(entry: PlanEntry) -> tuple[tuple[str, str], ...]:
    """Return ``(reference, physical)`` of the data inputs the guard checks; empty when the task opted out."""
    options = _options(entry)
    if options.get("require_inputs") is False:
        return ()
    optional = _names(options.get("optional_inputs"))
    return tuple(
        (b.reference, b.physical)
        for b in entry.reads
        if b.kind == DATA and b.reference not in optional and b.physical not in optional
    )


def check_inputs(
    entry: PlanEntry, inspector: InputInspector, slices: Mapping[str, tuple[str, str]]
) -> tuple[InputProblem, ...]:
    """Inspect each checked input of ``entry`` once and return what is missing, empty or unreadable."""
    problems: list[InputProblem] = []
    for physical in dict.fromkeys(physical for _, physical in declared_inputs(entry)):
        column, value = slices.get(physical, (None, None))
        try:
            state = inspector.inspect(physical, column=column, value=value)
        except Exception as error:  # noqa: BLE001 - the inspector is platform code
            problems.append(
                InputProblem(physical, f"{physical}: could not be inspected ({type(error).__name__})", PLATFORM)
            )
            continue
        if not state.exists:
            problems.append(InputProblem(physical, f"{physical}: the table does not exist"))
        elif not state.has_rows:
            where = f" for {column} = {value}" if column else ""
            problems.append(InputProblem(physical, f"{physical}: no rows{where}"))
    return tuple(problems)
