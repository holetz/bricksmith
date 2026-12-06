"""Partial periods: the ledger of period slices a segment rerun rebuilt only in part.

A segment rerun (``--segment dimension=a,b``) replaces only the rows of a period that hold the selected
values, so the period is not rebuilt as a whole. :func:`record_partial_periods` keeps, per
``task_id@period``, the values rebuilt so far in a JSON ledger (``<project>/.bricksmith/periods/partial.json``
by default); a later full run of that task and period clears the entry. ``run gaps`` reports the recorded
periods as partial, and :class:`PartialAwareInspector` keeps ``--skip-present`` from treating them as written.
"""

from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError
from bricksmith.runner.report import SUCCEEDED

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.params import DateWindow
    from bricksmith.plan import Plan
    from bricksmith.runner.periods import PeriodInspector
    from bricksmith.runner.report import RunReport

#: Where a project's partial-period ledger lives, relative to the project directory.
DEFAULT_PATH = Path(".bricksmith") / "periods" / "partial.json"


@dataclass(frozen=True)
class PartialPeriod:
    """One period of a task that a segment rerun rebuilt only for ``segments``."""

    task_id: str
    period: str
    physical: str
    segments: tuple[tuple[str, tuple[str, ...]], ...]

    @property
    def key(self) -> str:
        """Return ``task_id@period``."""
        return f"{self.task_id}@{self.period}"

    def label(self) -> str:
        """Return the rebuilt values as ``dimension=a,b`` items separated by spaces."""
        return " ".join(f"{dimension}={','.join(values)}" for dimension, values in self.segments)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "period": self.period,
            "physical": self.physical,
            "segments": {dimension: list(values) for dimension, values in self.segments},
            "task_id": self.task_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PartialPeriod:
        """Rebuild an entry from :meth:`to_dict` output."""
        segments = dict(data.get("segments") or {})
        pairs = tuple((str(k), tuple(str(v) for v in values)) for k, values in sorted(segments.items()))
        return cls(str(data["task_id"]), str(data["period"]), str(data.get("physical", "")), pairs)


def _merged(
    old: tuple[tuple[str, tuple[str, ...]], ...], new: tuple[tuple[str, tuple[str, ...]], ...]
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Return the union of the values rebuilt per dimension, sorted."""
    values: dict[str, set[str]] = {}
    for dimension, items in (*old, *new):
        values.setdefault(dimension, set()).update(items)
    return tuple((dimension, tuple(sorted(items))) for dimension, items in sorted(values.items()))


class PartialLedger:
    """The JSON ledger of partial periods; reading a missing file gives an empty ledger."""

    def __init__(self, path: Path | str = DEFAULT_PATH) -> None:
        """Keep the ledger's path; nothing is read or written here."""
        self.path = Path(path)

    @classmethod
    def of_project(cls, project: Path | str) -> PartialLedger:
        """Return the ledger at the default path of ``project``."""
        return cls(Path(project) / DEFAULT_PATH)

    def read(self) -> dict[str, PartialPeriod]:
        """Return the recorded partial periods by ``task_id@period``."""
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            entries = [PartialPeriod.from_dict(item) for item in data.get("partial", [])]
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            msg = f"the partial-period ledger {self.path} is not readable: {error}"
            raise ConfigError(msg) from None
        return {entry.key: entry for entry in entries}

    def write(self, entries: Mapping[str, PartialPeriod]) -> None:
        """Replace the ledger with ``entries`` (sorted by key)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"partial": [entries[key].to_dict() for key in sorted(entries)]}
        self.path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def periods(self, window: DateWindow | None = None, roots: Sequence[str] = ()) -> tuple[PartialPeriod, ...]:
        """Return the partial periods ending in ``window`` (all when ``None``) of tasks matching ``roots``."""
        found: list[PartialPeriod] = []
        for entry in sorted(self.read().values(), key=lambda e: (e.task_id, e.period)):
            if window is not None and not (window.start.isoformat() <= entry.period <= window.end.isoformat()):
                continue
            bare = entry.task_id.split("[", 1)[0]
            if roots and not any(fnmatch.fnmatchcase(entry.task_id, p) or fnmatch.fnmatchcase(bare, p) for p in roots):
                continue
            found.append(entry)
        return tuple(found)


def record_partial_periods(plan: Plan, report: RunReport, ledger: PartialLedger) -> tuple[PartialPeriod, ...]:
    """Update ``ledger`` from a run of ``plan``; return the partial periods it holds for this run's tasks.

    A period task that succeeded in a segment rerun adds its values to its ``task_id@period`` entry; one
    that succeeded in a full run removes the entry. The ledger file is written only when it changes.
    """
    succeeded = {result.task_id for result in report.results if result.state == SUCCEEDED}
    if not succeeded:
        return ()
    done = [e for e in plan.entries if e.task_id in succeeded and e.period is not None and e.targets]
    if not done:
        return ()
    recorded = ledger.read()
    current = dict(recorded)
    touched: list[str] = []
    for entry in done:
        assert entry.period is not None  # noqa: S101 - narrowed by the filter above
        task_id = entry.task_id.partition("@")[0]
        key = f"{task_id}@{entry.period.key}"
        touched.append(key)
        if entry.segments:
            old = current.get(key)
            segments = _merged(old.segments if old else (), entry.segments)
            current[key] = PartialPeriod(task_id, entry.period.key, entry.targets[0].physical, segments)
        else:
            current.pop(key, None)
    if current != recorded:
        ledger.write(current)
    return tuple(current[key] for key in sorted(set(touched)) if key in current)


class PartialAwareInspector:
    """A period inspector that reports a recorded partial period as not written, so it is planned again."""

    def __init__(self, inner: PeriodInspector, partial: Sequence[PartialPeriod]) -> None:
        """Wrap ``inner``; ``partial`` are the ledger's partial periods."""
        self.inner = inner
        self.partial = {(entry.physical, entry.period) for entry in partial}

    def has_rows(self, physical: str, column: str, key: str) -> bool:
        """Return ``False`` for a partial period, else what the wrapped inspector says."""
        if (physical, key) in self.partial:
            return False
        return self.inner.has_rows(physical, column, key)
