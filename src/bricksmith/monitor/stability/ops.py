"""Workspace operations on stability: the one layer behind the CLI verbs and the app.

Every operation is a function of :class:`Operations`, which holds two injected clients: a SQL runner
(``run(statement, params) -> rows``, see :mod:`bricksmith.monitor.stability.sql`) and a jobs client. Reads select the
columns of the dashboard view contract (``VIEW_COLUMNS``) or of a stability table; writes append the same rows
``mark_row`` and ``action_row`` validate for the offline verbs. All values travel as named parameters.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.monitor.actions import RESOLUTIONS, action_row
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.operations import (
    SERIES_LIMIT,
    ListRead,
    Response,
    SeriesRead,
    Sql,
    count_of,
    first_rows,
    lacks_column,
    latest_decisions_statement,
    newest_periods,
    response_of,
    response_since,
    response_statement,
)
from bricksmith.monitor.serving import ALERTS as SERVING_ALERTS
from bricksmith.monitor.serving import INCIDENTS, SERIES_INDEX, STATUS
from bricksmith.monitor.stability.config import CADENCE_METRICS
from bricksmith.monitor.stability.marks import COLUMNS as MARK_COLUMNS
from bricksmith.monitor.stability.marks import UNMARKED, effective_marks, mark_row
from bricksmith.monitor.stability.serving import SERVING_COLUMNS
from bricksmith.monitor.stability.sql import write_row
from bricksmith.monitor.stability.tables import (
    ACTIONS,
    ALERTS,
    MARKS,
    RESULTS,
    RUNS,
    SCHEMAS,
    VIEW_COLUMNS,
    first_seen_select,
    table_name,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

_PERIODS = re.compile(r"^[\w.\- :]+(,[\w.\- :]+)*$")
_SERIES_FILTERS = ("column", "metric", "segment")
# The runs read leaves out the column a table of an earlier release does not have until its next run.
_RUN_COLUMNS = tuple(c for c in SCHEMAS[RUNS] if c != "cadence")


@dataclass(frozen=True)
class Behind:
    """The periods each dataset with a declared cadence was missing in its latest run, and what is not counted.

    ``periods`` adds them up, over the ``late`` datasets (name and periods, most first). ``declared`` counts the
    datasets with a cadence, ``undeclared`` the ones that declare none and ``unknown`` the ones whose latest run is
    from before the runs kept the cadence and names no missing period. ``started`` is false while no run has kept it.
    """

    periods: int = 0
    late: tuple[dict[str, Any], ...] = ()
    declared: int = 0
    undeclared: int = 0
    unknown: int = 0
    started: bool = True

    def payload(self) -> dict[str, Any]:
        """Return the figure as a surface reads it."""
        return asdict(self)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _select(table: str, columns: tuple[str, ...]) -> str:
    return f"SELECT {', '.join(f'`{c}`' for c in columns)} FROM {table}"  # noqa: S608 - validated names


class Operations:
    """Read and decide on the stability tables of one ``scope`` (``catalog.schema``) through a warehouse."""

    def __init__(  # noqa: PLR0913 - the runner, the tables, and one keyword per optional client or switch
        self,
        sql: Sql,
        scope: str,
        *,
        prefix: str = "stability_",
        jobs: Any = None,  # noqa: ANN401 - a JobsAPI or a fake
        now: Callable[[], str] = _now,
        serving: bool = False,
    ) -> None:
        """Bind the SQL runner, the tables' scope and prefix, an optional jobs client and a clock.

        With ``serving`` the reads of ``status`` and ``alerts`` come from the small tables each run replaces (see
        :mod:`bricksmith.monitor.stability.serving`) instead of the views on the whole history.
        """
        table_name(scope, prefix, "marks")  # validates scope and prefix once
        self.sql, self.scope, self.prefix, self.jobs, self._now = sql, scope, prefix, jobs, now
        self.serving = serving

    def _t(self, name: str) -> str:
        return table_name(self.scope, self.prefix, name)

    def _read(self, table: str, columns: tuple[str, ...], where: dict[str, str], tail: str = "") -> list[dict]:
        clauses = [f"`{c}` = :{c}" for c in where]
        text = _select(table, columns) + (" WHERE " + " AND ".join(clauses) if clauses else "") + tail
        return self.sql.run(text, where)

    def status(self) -> list[dict[str, Any]]:
        """Return one row per dataset with its status, latest period, last run and open alerts (worst first)."""
        table = self._t(STATUS) if self.serving else self._t("datasets")
        return self._read(table, VIEW_COLUMNS["datasets"], {}, " ORDER BY `status_rank` DESC, `dataset`")

    def series(self, dataset: str, **filters: str) -> list[dict[str, Any]]:
        """Return the points of a dataset's series with value, limits, trend band, light, mark and action.

        A series longer than one read keeps its newest periods; :meth:`read_series` also says where it then starts.
        """
        return self.read_series(dataset, **filters).points

    def read_series(self, dataset: str, **filters: str) -> SeriesRead:
        """Return the newest periods of a series in ascending order, with the first one when older were left out."""
        unknown = sorted(set(filters) - set(_SERIES_FILTERS))
        if unknown:
            msg = f"stability series: unknown filter {', '.join(unknown)}; known: {', '.join(_SERIES_FILTERS)}"
            raise MonitorError(msg)
        where = {"dataset": _need(dataset, "dataset"), **{k: v for k, v in filters.items() if v is not None}}
        newest = f" ORDER BY `period_date` DESC, `period` DESC, `status_rank` DESC LIMIT {SERIES_LIMIT + 1}"
        return newest_periods(self._read(self._t("series"), VIEW_COLUMNS["series"], where, newest), "period")

    def alerts(self, dataset: str | None = None) -> list[dict[str, Any]]:
        """Return the open alerts with their latest action (the queue)."""
        where = {"dataset": dataset} if dataset else {}
        table = self._t(SERVING_ALERTS) if self.serving else self._t("open_alerts")
        columns = SERVING_COLUMNS[SERVING_ALERTS][:-3]  # the view has them too: the queue names and filters by them
        return self._read(table, columns, where, " ORDER BY `severity_rank` DESC, `alert_id`")

    def incidents(self, dataset: str | None = None) -> list[dict[str, Any]]:
        """Return the incidents (alerts per dataset and opening period), newest first; needs ``serving``."""
        where = {"dataset": dataset} if dataset else {}
        return self._read_serving(INCIDENTS, where, " ORDER BY `severity_rank` DESC, `period` DESC, `dataset`")

    def series_index(self, dataset: str | None = None) -> list[dict[str, Any]]:
        """Return one row per series with its extent and latest status; needs ``serving``.

        An index longer than one read keeps its first rows; :meth:`read_series_index` also says that there are more.
        """
        return self.read_series_index(dataset).rows

    def read_series_index(self, dataset: str | None = None) -> ListRead:
        """Return the first rows of the index of series and whether it goes on."""
        where = {"dataset": dataset} if dataset else {}
        tail = f" ORDER BY `dataset`, `column`, `metric`, `segment` LIMIT {SERIES_LIMIT + 1}"
        return first_rows(self._read_serving(SERIES_INDEX, where, tail))

    def _read_serving(self, kind: str, where: dict[str, str], tail: str) -> list[dict[str, Any]]:
        if not self.serving:
            msg = f"stability {kind.removeprefix('serving_')}: reads the serving tables; build with serving=True"
            raise MonitorError(msg)
        return self._read(self._t(kind), SERVING_COLUMNS[kind][:-3], where, tail)

    def marks(self, dataset: str | None = None, as_of: str | None = None) -> list[dict[str, Any]]:
        """Return the marks in force on ``as_of`` (default today, UTC): latest per selector, unmarked ones dropped.

        A history longer than one read keeps its newest rows; :meth:`read_marks` also says where it then starts.
        """
        return self.read_marks(dataset, as_of).points

    def read_marks(self, dataset: str | None = None, as_of: str | None = None) -> SeriesRead:
        """Return the marks in force among the newest rows, with their first ``created_at`` when older were left out."""
        where = {"dataset": dataset} if dataset else {}
        newest = f" ORDER BY `created_at` DESC, `mark_id` DESC LIMIT {SERIES_LIMIT + 1}"
        read = newest_periods(self._read(self._t(MARKS), MARK_COLUMNS, where, newest), "created_at")
        return replace(read, points=effective_marks(read.points, as_of or self._now()[:10], dataset))

    def actions(self, dataset: str | None = None) -> list[dict[str, Any]]:
        """Return the action history, newest first.

        A history longer than one read keeps its newest rows; :meth:`read_actions` also says where it then starts.
        """
        return self.read_actions(dataset).points

    def read_actions(self, dataset: str | None = None) -> SeriesRead:
        """Return the newest actions, newest first, with their first ``created_at`` when older were left out."""
        where = {"dataset": dataset} if dataset else {}
        newest = f" ORDER BY `created_at` DESC, `action_id` DESC LIMIT {SERIES_LIMIT + 1}"
        read = newest_periods(self._read(self._t(ACTIONS), tuple(SCHEMAS[ACTIONS]), where, newest), "created_at")
        return replace(read, points=read.points[::-1])

    def latest_decisions(self, dataset: str | None = None) -> list[dict[str, Any]]:
        """Return the latest action of each alert, of one dataset or of all, whatever the length of the history."""
        statement = latest_decisions_statement(self._t(ACTIONS), tuple(SCHEMAS[ACTIONS]), "dataset", one=bool(dataset))
        return self.sql.run(statement, {"dataset": dataset} if dataset else {})

    def runs(self, dataset: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """Return the latest runs, newest first."""
        where = {"dataset": dataset} if dataset else {}
        return self._read(self._t(RUNS), _RUN_COLUMNS, where, f" ORDER BY `started_at` DESC LIMIT {max(1, int(limit))}")

    def response(self) -> Response:
        """Return the median wait for a first decision over every dataset, in one statement."""
        statement = response_statement(first_seen_select(self._t(ALERTS)), self._t(ACTIONS), "dataset")
        try:
            return response_of(self.sql.run(statement, {"since": response_since(self._now())}))
        except MonitorError as error:
            if lacks_column(error, "first_seen_at"):
                return Response(started=False)
            raise

    def behind(self) -> Behind:
        """Return the periods missing or late in the latest run of every dataset, in one statement."""
        metrics = ", ".join(f"'{m}'" for m in CADENCE_METRICS)
        statement = (
            "SELECT l.dataset, l.cadence, count(DISTINCT r.period) AS periods FROM (\n"  # noqa: S608 - validated names
            "  SELECT dataset, run_id, cadence, row_number() OVER (\n"
            f"    PARTITION BY dataset ORDER BY finished_at DESC, run_id DESC) AS rn FROM {self._t(RUNS)}) l\n"
            f"LEFT JOIN {self._t(RESULTS)} r ON r.dataset = l.dataset AND r.run_id = l.run_id\n"
            f"  AND r.metric IN ({metrics}) AND r.value = 1\n"
            "WHERE l.rn = 1 GROUP BY l.dataset, l.cadence"
        )
        try:
            rows = self.sql.run(statement, {})
        except MonitorError as error:
            if lacks_column(error, "cadence"):
                return Behind(started=False)
            raise
        counted = [(str(r["dataset"]), str(r.get("cadence") or ""), count_of(r.get("periods"))) for r in rows]
        late = sorted(
            ((n, name) for name, cadence, n in counted if n and cadence != "none"), key=lambda x: (-x[0], x[1])
        )
        return Behind(
            periods=sum(n for n, _ in late),
            late=tuple({"name": name, "periods": n} for n, name in late),
            declared=sum(bool(n) if not cadence else cadence != "none" for _, cadence, n in counted),
            undeclared=sum(cadence == "none" for _, cadence, _ in counted),
            unknown=sum(not cadence and not n for _, cadence, n in counted),
        )

    def latest_finished(self, dataset: str | None = None) -> list[dict[str, Any]]:
        """Return one row per dataset (or the one given) with its latest ``finished_at``.

        One grouped statement instead of reading the run history; the alerts overlay needs only these timestamps.
        """
        clauses = ["`finished_at` IS NOT NULL", "`finished_at` <> ''"]
        if dataset:
            clauses.append("`dataset` = :dataset")
        where = " AND ".join(clauses)
        statement = (
            f"SELECT `dataset`, MAX(`finished_at`) AS `finished_at` FROM {self._t(RUNS)} "  # noqa: S608 - validated names
            f"WHERE {where} GROUP BY `dataset`"
        )
        return self.sql.run(statement, {"dataset": dataset} if dataset else {})

    def version(self) -> str:
        """Return the data version a cache keys on: the latest finished run (serving rows when on) and latest decisions.

        One statement of scalar ``MAX`` subqueries (a timestamp column each), so the probe is a single round trip and
        stays cheap on a large history.
        """
        run = (STATUS, "served_at") if self.serving else (RUNS, "finished_at")
        return self._latest([(run[0], run[1]), (ACTIONS, "created_at"), (MARKS, "created_at")])

    def _latest(self, parts: list[tuple[str, str]]) -> str:
        scalars = ", ".join(
            f"(SELECT MAX(`{column}`) FROM {self._t(table)}) AS `p{i}`"  # noqa: S608 - validated names
            for i, (table, column) in enumerate(parts)
        )
        rows = self.sql.run(f"SELECT {scalars}", {})
        row = rows[0] if rows else {}
        return "|".join(str(row.get(f"p{i}") or "") for i in range(len(parts)))

    def mark(self, *, unmark: bool = False, mark: str = "", **fields: str) -> dict[str, Any]:
        """Append a mark (or, with ``unmark``, the row that cancels the selector) and return the row written."""
        row = mark_row(mark=UNMARKED if unmark else mark, created_at=self._now(), **fields)  # pyright: ignore[reportArgumentType]
        if unmark:
            row["valid_until"] = ""
        self._write(MARKS, row, MARK_COLUMNS)
        return row

    def act(self, *, dataset: str, alert_id: str, action: str, reason: str, author: str, **extra: str) -> dict:
        """Append a human action on an alert (analysis, closed with a resolution, risk_accepted) and return the row."""
        row = action_row(
            entity="dataset", name=dataset, alert_id=alert_id, action=action, reason=reason, author=author,
            created_at=self._now(), resolutions=RESOLUTIONS, **extra,
        )  # fmt: skip
        self._write(ACTIONS, row, tuple(SCHEMAS[ACTIONS]))
        return row

    def decide(self, name: str, /, *, alert_id: str, action: str, reason: str, author: str, **extra: str) -> dict:
        """Append a human action on an alert of the dataset ``name`` (the shared form of ``act``)."""
        return self.act(dataset=name, alert_id=alert_id, action=action, reason=reason, author=author, **extra)

    def reprocess(self, job_id: str | int, periods: str) -> dict[str, Any]:
        """Start the job's run with the periods to profile again (the runner's ``--reprocess``); return its run id."""
        if self.jobs is None:
            msg = "stability reprocess needs a jobs client"
            raise MonitorError(msg)
        if not _PERIODS.match(periods.strip()):
            msg = f"stability reprocess: periods must be a list (a,b) or ranges (first..last), got {periods!r}"
            raise MonitorError(msg)
        try:
            job = int(job_id)
        except (TypeError, ValueError):
            msg = "stability reprocess: job id must be a number; check the `job` it was given"
            raise MonitorError(msg) from None
        started = self.jobs.run_now(job_id=job, job_parameters={"reprocess": periods.strip()})
        return {"job_id": job, "periods": periods.strip(), "run_id": getattr(started, "run_id", None)}

    def _write(self, kind: str, row: Mapping[str, Any], columns: tuple[str, ...]) -> None:
        statement, params = write_row(self._t(kind), row, columns)
        self.sql.run(statement, params)


def _need(value: str, what: str) -> str:
    if not value or not value.strip():
        msg = f"stability: {what} is required"
        raise MonitorError(msg)
    return value


__all__ = ["Behind", "Operations", "Sql"]
