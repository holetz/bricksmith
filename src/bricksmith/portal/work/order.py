"""Where a move puts a spec in the launcher's ranking, and the levels to write for it.

The ranking orders the specs by their ``group`` (the class of service, a due date, a milestone and the value) and only
inside one group by ``priority.level``, then the creation date and the number. So a move holds only when every spec it
passes is in the group of the one that moves.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    #: What orders two specs of one group: the level, the creation date and the number.
    Key = tuple[float, str, str]

#: The room left between two new levels, so that the next move finds one between them.
GAP = 10


def level_of(row: Mapping[str, Any]) -> float:
    """Return the ``priority.level`` of a ranking row; a spec with none comes after every level."""
    priority = row.get("priority")
    try:
        level = float(str(priority.get("level", "")).strip()) if isinstance(priority, dict) else math.inf
    except ValueError:
        return math.inf
    return math.inf if math.isnan(level) else level


def passed(order: Sequence[str], spec: str, wanted: Sequence[str]) -> list[str]:
    """Return the specs that ``spec`` passes between the two orders."""
    old, new = order.index(spec), wanted.index(spec)
    return list(order[old + 1 : new + 1] if new > old else order[new:old])


def _between(low: Key | None, items: Sequence[Key], high: Key | None) -> list[int] | None:
    """Return a rising whole level for each of ``items`` between two kept keys, or ``None`` when there is no room."""
    if not items:
        return [] if low is None or high is None or low < high else None
    if low is not None and low[0] == math.inf:
        return None  # nothing with a level comes after a spec that has none
    count = len(items)
    top = None if high is None or high[0] == math.inf else math.ceil(high[0])
    if low is None:
        return [GAP * n for n in range(1, count + 1)] if top is None else [top - GAP * n for n in range(count, 0, -1)]
    start = math.floor(low[0])
    if top is None:
        return [start + GAP * n for n in range(1, count + 1)]
    if top - start - 1 >= count:
        step = min(GAP, (top - start) // (count + 1))
        return [start + step * n for n in range(1, count + 1)]
    return _tight(low, items, high)


def _tight(low: Key, items: Sequence[Key], high: Key | None) -> list[int] | None:
    """Return the lowest levels that rise after ``low``, sharing one where the date and the number already rise."""
    levels, last = [], low
    for _, date, spec in items:
        level = math.ceil(last[0])
        if (level, date, spec) <= last:
            level += 1
        last = (level, date, spec)
        levels.append(level)
    return levels if high is None or last < high else None


def fewest_levels(keys: Sequence[Key]) -> dict[int, int]:
    """Return ``{position: level}``, the fewest levels to write so that ``keys``, in the wanted order, rise."""
    # best[i]: the most keys kept up to i with i kept, and the one kept before it; the end is one more place
    best: list[tuple[int, int] | None] = []
    for end in range(len(keys) + 1):
        high = keys[end] if end < len(keys) else None
        found: tuple[int, int] | None = None
        for start in range(end - 1, -2, -1):
            before = (0, -1) if start < 0 else best[start]
            if before is None or (found is not None and before[0] + 1 <= found[0]):
                continue
            if _between(None if start < 0 else keys[start], keys[start + 1 : end], high) is not None:
                found = (before[0] + 1, start)
        best.append(found)
    levels: dict[int, int] = {}
    end = len(keys)
    while end >= 0:
        step = best[end]
        if step is None:  # not reached: with nothing kept there is always room
            break
        start = step[1]
        new = _between(
            None if start < 0 else keys[start], keys[start + 1 : end], keys[end] if end < len(keys) else None
        )
        levels |= dict(enumerate(new or [], start + 1))
        end = start
    return dict(sorted(levels.items()))


__all__ = ["GAP", "fewest_levels", "level_of", "passed"]
