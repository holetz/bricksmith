"""Partial periods: the ledger of period slices a segment rerun rebuilt only in part.

A segment rerun (``--segment dimension=a,b``) replaces only the rows of a period that hold the selected
values, so the period is not rebuilt as a whole. :func:`record_partial_periods` keeps, per
``task_id@period``, the values rebuilt so far in a JSON ledger (``<project>/.bricksmith/periods/partial.json``
by default); a later full run of that task and period clears the entry. ``run gaps`` reports the recorded
periods as partial, and :class:`PartialAwareInspector` keeps ``--skip-present`` from treating them as written.

A project that sets ``[periods] partial_ledger = "<catalog>.<schema>.<table>"`` in ``bricksmith.toml`` keeps
the ledger in that table instead (:class:`TablePartialLedger`), so a deployed job and a local run see and
clear the same entries.
"""

from __future__ import annotations

import fnmatch
import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import ConfigError
from bricksmith.runner.report import SUCCEEDED
from bricksmith.storage.sql import literal, quote

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.params import DateWindow
    from bricksmith.plan.model import Plan
    from bricksmith.runner.periods import PeriodInspector
    from bricksmith.runner.report import RunReport

#: Where a project's partial-period ledger lives, relative to the project directory.
DEFAULT_PATH = Path(".bricksmith") / "periods" / "partial.json"
#: The columns of a table-backed ledger, all strings; ``segments`` holds ``{dimension: [values]}`` as JSON.
TABLE_COLUMNS = ("task_id", "period", "physical", "segments")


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


class PartialStore(Protocol):
    """Where partial periods are kept: the project's JSON file or a shared table."""

    @property
    def source(self) -> str:
        """Name the store for reports: a file path or a physical table name."""
        ...

    def read(self) -> dict[str, PartialPeriod]:
        """Return the recorded partial periods by ``task_id@period``."""
        ...

    def save(self, changed: Mapping[str, PartialPeriod], removed: Sequence[str]) -> None:
        """Write ``changed`` entries and drop the ``removed`` keys, leaving every other entry as it is."""
        ...

    def periods(self, window: DateWindow | None = None, roots: Sequence[str] = ()) -> tuple[PartialPeriod, ...]:
        """Return the partial periods ending in ``window`` (all when ``None``) of tasks matching ``roots``."""
        ...


def _selected(
    entries: Mapping[str, PartialPeriod], window: DateWindow | None, roots: Sequence[str]
) -> tuple[PartialPeriod, ...]:
    """Return ``entries`` ending in ``window`` (all when ``None``) of tasks matching ``roots``, sorted."""
    found: list[PartialPeriod] = []
    for entry in sorted(entries.values(), key=lambda e: (e.task_id, e.period)):
        if window is not None and not (window.start.isoformat() <= entry.period <= window.end.isoformat()):
            continue
        bare = entry.task_id.split("[", 1)[0]
        if roots and not any(fnmatch.fnmatchcase(entry.task_id, p) or fnmatch.fnmatchcase(bare, p) for p in roots):
            continue
        found.append(entry)
    return tuple(found)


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

    @property
    def source(self) -> str:
        """Return the ledger file's path."""
        return str(self.path)

    def write(self, entries: Mapping[str, PartialPeriod]) -> None:
        """Replace the ledger with ``entries`` (sorted by key)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"partial": [entries[key].to_dict() for key in sorted(entries)]}
        self.path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def save(self, changed: Mapping[str, PartialPeriod], removed: Sequence[str]) -> None:
        """Write ``changed`` and drop ``removed`` in the file; an unchanged ledger is not rewritten."""
        recorded = self.read()
        current = {key: entry for key, entry in recorded.items() if key not in removed}
        current.update(changed)
        if current != recorded:
            self.write(current)

    def periods(self, window: DateWindow | None = None, roots: Sequence[str] = ()) -> tuple[PartialPeriod, ...]:
        """Return the partial periods ending in ``window`` (all when ``None``) of tasks matching ``roots``."""
        return _selected(self.read(), window, roots)


class TablePartialLedger:
    """The ledger of partial periods in a Delta table, shared by every run that resolves the same name.

    One row per ``task_id@period`` (see :data:`TABLE_COLUMNS`). Reading a missing table gives an empty ledger
    and creates nothing; :meth:`save` creates the table on first use and touches only the keys it is given.
    ``spark`` is a session or a zero-argument factory, so building the object never connects.
    """

    def __init__(self, physical: str, spark: Any) -> None:  # noqa: ANN401 - session or factory
        """Keep the table's physical name and the session source; nothing connects here."""
        self.physical = physical
        self._source = spark
        self._session: Any = None

    @property
    def spark(self) -> Any:  # noqa: ANN401 - Spark session
        """The session, created on first use."""
        if self._session is None:
            source = self._source
            self._session = source() if callable(source) and not hasattr(source, "sql") else source
        return self._session

    @property
    def source(self) -> str:
        """Return the table's physical name."""
        return self.physical

    def read(self) -> dict[str, PartialPeriod]:
        """Return the recorded partial periods by ``task_id@period``."""
        if not self.spark.catalog.tableExists(self.physical):
            return {}
        columns = ", ".join(quote(column) for column in TABLE_COLUMNS)
        rows = self.spark.sql(f"SELECT {columns} FROM {quote(self.physical)}").collect()  # noqa: S608
        entries: dict[str, PartialPeriod] = {}
        for row in rows:
            try:
                segments = json.loads(row["segments"] or "{}")
                entry = PartialPeriod.from_dict({**{c: row[c] for c in TABLE_COLUMNS}, "segments": segments})
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                msg = f"the partial-period ledger table {self.physical} holds an unreadable row: {error}"
                raise ConfigError(msg) from None
            entries[entry.key] = entry
        return entries

    def save(self, changed: Mapping[str, PartialPeriod], removed: Sequence[str]) -> None:
        """Upsert ``changed`` and delete ``removed`` keys; nothing runs when both are empty."""
        drop = [key for key in removed if key not in changed]
        if not changed and not drop:
            return
        table = quote(self.physical)
        definition = ", ".join(f"{quote(column)} STRING" for column in TABLE_COLUMNS)
        self.spark.sql(f"CREATE TABLE IF NOT EXISTS {table} ({definition}) USING DELTA")
        if changed:
            self.spark.sql(self._merge(table, [changed[key] for key in sorted(changed)]))
        if drop:
            pairs = [key.rpartition("@") for key in sorted(drop)]
            where = " OR ".join(
                f"({quote('task_id')} = {literal(task)} AND {quote('period')} = {literal(period)})"
                for task, _, period in pairs
            )
            self.spark.sql(f"DELETE FROM {table} WHERE {where}")  # noqa: S608

    @staticmethod
    def _merge(table: str, entries: Sequence[PartialPeriod]) -> str:
        """Return the ``MERGE`` statement that upserts ``entries`` by ``(task_id, period)``."""

        def select(entry: PartialPeriod) -> str:
            data = entry.to_dict()
            values = {
                "task_id": entry.task_id,
                "period": entry.period,
                "physical": entry.physical,
                "segments": json.dumps(data["segments"], sort_keys=True),
            }
            return "SELECT " + ", ".join(f"{literal(values[c])} AS {quote(c)}" for c in TABLE_COLUMNS)

        source = " UNION ALL ".join(select(entry) for entry in entries)
        on = " AND ".join(f"t.{quote(c)} = s.{quote(c)}" for c in ("task_id", "period"))
        assign = ", ".join(f"{quote(c)} = s.{quote(c)}" for c in TABLE_COLUMNS)
        names = ", ".join(quote(c) for c in TABLE_COLUMNS)
        inserted = ", ".join(f"s.{quote(c)}" for c in TABLE_COLUMNS)
        return (
            f"MERGE INTO {table} AS t USING ({source}) AS s ON {on} "  # noqa: S608 - quoted names and literals
            f"WHEN MATCHED THEN UPDATE SET {assign} WHEN NOT MATCHED THEN INSERT ({names}) VALUES ({inserted})"
        )

    def periods(self, window: DateWindow | None = None, roots: Sequence[str] = ()) -> tuple[PartialPeriod, ...]:
        """Return the partial periods ending in ``window`` (all when ``None``) of tasks matching ``roots``."""
        return _selected(self.read(), window, roots)


def ledger_setting(project: Path | str) -> str | None:
    """Return ``[periods] partial_ledger`` of the project's ``bricksmith.toml`` (a logical name), else ``None``."""
    path = Path(project) / "bricksmith.toml"
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"bricksmith.toml is not valid TOML: {error}"
        raise ConfigError(msg) from None
    periods = data.get("periods", {})
    if not isinstance(periods, dict):
        msg = "bricksmith.toml: [periods] must be a table"
        raise ConfigError(msg)
    name = periods.get("partial_ledger")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if name is None:
        return None
    if not isinstance(name, str) or len(name.split(".")) != 3 or not all(name.split(".")):  # noqa: PLR2004
        msg = "bricksmith.toml: [periods] partial_ledger must be a table name catalog.schema.table"
        raise ConfigError(msg)
    return name


def record_partial_periods(plan: Plan, report: RunReport, ledger: PartialStore) -> tuple[PartialPeriod, ...]:
    """Update ``ledger`` from a run of ``plan``; return the partial periods it holds for this run's tasks.

    A period task that succeeded in a segment rerun adds its values to its ``task_id@period`` entry; one
    that succeeded in a full run removes the entry. A staged entry wrote only staging tables and is ignored.
    Only the keys that change are saved, and nothing is written when none does.
    """
    succeeded = {result.task_id for result in report.results if result.state == SUCCEEDED}
    if not succeeded:
        return ()
    done = [
        e
        for e in plan.entries
        if e.task_id in succeeded and e.period is not None and e.targets and not any(t.staged_from for t in e.targets)
    ]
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
    changed = {key: current[key] for key in touched if key in current and current[key] != recorded.get(key)}
    removed = sorted({key for key in touched if key in recorded and key not in current})
    if changed or removed:
        ledger.save(changed, removed)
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
