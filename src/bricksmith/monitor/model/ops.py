"""Workspace operations on model monitoring: the one layer a workspace surface reads and decides through.

:class:`ModelOperations` holds an injected SQL runner (``run(statement, params) -> rows``, see
:mod:`bricksmith.monitor.stability.sql`) and an optional jobs client. Reads select explicit columns of the dashboard
views or of a table; ``act`` appends the row :func:`bricksmith.monitor.model.actions.action_row` builds for the offline
``act`` verb; ``replay`` folds the stored results, runs and actions of one model into the alerts a replay rebuilds;
``rerun`` starts the project's job, whose run re-judges the models and folds the decisions. All values travel as named
parameters, and only validated table names are part of a statement.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model.actions import action_row
from bricksmith.monitor.model.alerts import replay_alerts
from bricksmith.monitor.model.engine import unseen_history
from bricksmith.monitor.model.serving import SERVING_COLUMNS
from bricksmith.monitor.model.tables import ACTIONS, ALERTS, RESULTS, RUNS, SCHEMAS, first_seen_select, table_name
from bricksmith.monitor.operations import (
    SERIES_LIMIT,
    ListRead,
    Response,
    SeriesRead,
    first_rows,
    latest_decisions_statement,
    newest_periods,
    response_of,
    response_since,
    response_statement,
)
from bricksmith.monitor.serving import ALERTS as SERVING_ALERTS
from bricksmith.monitor.serving import INCIDENTS, SERIES_INDEX, STATUS
from bricksmith.monitor.stability.sql import write_row

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.monitor.model.config import ModelMonitorConfig
    from bricksmith.monitor.operations import Sql

_SERIES_FILTERS = ("column", "metric", "segment")
_STATUS_COLUMNS = (
    "model", "model_version", "monitoring_period", "period_date", "light_rank", "light", "red", "yellow", "errors",
    "row_count",
)  # fmt: skip
_RESULT_LIMIT = 100_000  # the most results one replay reads; runs and actions take SERIES_LIMIT
_NUMERIC = {"DOUBLE": float, "INT": int, "BIGINT": int}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class ReplayRead:
    """The alerts a replay rebuilds and what its reads left out.

    ``cut`` is ``None`` when every result was judged; otherwise ``{"since", "partial"}``: ``since`` is the first
    monitoring period read whole, or, with ``partial``, the only period read, and only in part. ``decisions_cut`` says
    the same of the actions, by ``created_at``. In a cut read an alert whose persistence depends on the periods left
    out has an ``unseen`` list (see :func:`bricksmith.monitor.model.engine.unseen_history`).
    """

    alerts: list[dict[str, Any]]
    cut: dict[str, Any] | None = None
    decisions_cut: dict[str, Any] | None = None


def _judged_tail(results: SeriesRead, runs: list[dict[str, Any]]) -> SeriesRead:
    """Return the results from the first period after the newest one whose run was left out of the runs read.

    A period with no run to judge it would vanish from the replay, and the periods around it would count as consecutive.
    """
    known = {(r["run_id"], r["model"]) for r in runs}
    of_run: dict[tuple[Any, ...], bool] = {}
    for r in results.points:
        key = (r.get("model_version"), r["monitoring_period"])
        of_run[key] = of_run.get(key, False) or (r["run_id"], r["model"]) in known
    lost = {period for (_version, period), found in of_run.items() if not found}
    if not lost:
        return results
    last = max(i for i, r in enumerate(results.points) if r["monitoring_period"] in lost)
    period = results.points[last]["monitoring_period"]
    tail = [r for r in results.points[last + 1 :] if r["monitoring_period"] != period]
    if tail:
        return SeriesRead(tail, str(tail[0]["monitoring_period"]))
    return SeriesRead([], str(period), partial=True)


def _select(table: str, columns: tuple[str, ...]) -> str:
    return f"SELECT {', '.join(f'`{c}`' for c in columns)} FROM {table}"  # noqa: S608 - validated names


def _typed(kind: str, row: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``row`` with the numbers and booleans of its table's schema; the warehouse returns text."""
    kinds = SCHEMAS[kind]
    out: dict[str, Any] = {}
    for column, value in row.items():
        wanted = kinds.get(column, "STRING")
        if value is None or (value == "" and wanted != "STRING"):
            out[column] = None
        elif wanted in _NUMERIC and isinstance(value, str):
            out[column] = _NUMERIC[wanted](value)
        elif wanted == "BOOLEAN" and isinstance(value, str):
            out[column] = value.lower() == "true"
        else:
            out[column] = value
    return out


class ModelOperations:
    """Read and decide on the model monitoring tables of one ``scope`` (``catalog.schema``) through a warehouse."""

    def __init__(  # noqa: PLR0913 - the runner, the tables, and one keyword per optional client or switch
        self,
        sql: Sql,
        scope: str,
        *,
        prefix: str = "model_monitoring_",
        jobs: Any = None,  # noqa: ANN401 - a JobsAPI or a fake
        now: Callable[[], str] = _now,
        serving: bool = False,
    ) -> None:
        """Bind the SQL runner, the tables' scope and prefix, an optional jobs client and a clock.

        With ``serving`` the reads of ``status`` and ``alerts`` come from the small tables each run replaces (see
        :mod:`bricksmith.monitor.model.serving`) instead of the views on the whole history.
        """
        table_name(scope, prefix, ACTIONS)  # validates scope and prefix once
        self.sql, self.scope, self.prefix, self.jobs, self._now = sql, scope, prefix, jobs, now
        self.serving = serving

    def _t(self, name: str) -> str:
        return table_name(self.scope, self.prefix, name)

    def _read(self, table: str, columns: tuple[str, ...], where: dict[str, str], tail: str = "") -> list[dict]:
        clauses = [f"`{c}` = :{c}" for c in where]
        text = _select(table, columns) + (" WHERE " + " AND ".join(clauses) if clauses else "") + tail
        return self.sql.run(text, where)

    def status(self) -> list[dict[str, Any]]:
        """Return one row per model, version and monitoring period with its worst light (worst first)."""
        order = " ORDER BY `light_rank` DESC, `model`, `monitoring_period` DESC"
        if self.serving:
            return self._read(self._t(STATUS), SERVING_COLUMNS[STATUS][:-3], {}, order)
        return self._read(self._t("model_status"), _STATUS_COLUMNS, {}, order)

    def series(self, model: str, **filters: str) -> list[dict[str, Any]]:
        """Return the stored results of a model's latest finished runs, optionally of one column, metric or segment.

        A series longer than one read keeps its newest periods; :meth:`read_series` also says where it then starts.
        """
        return self.read_series(model, **filters).points

    def read_series(self, model: str, **filters: str) -> SeriesRead:
        """Return the newest periods of a series in ascending order, with the first one when older were left out."""
        unknown = sorted(set(filters) - set(_SERIES_FILTERS))
        if unknown:
            msg = f"model monitoring series: unknown filter {', '.join(unknown)}; known: {', '.join(_SERIES_FILTERS)}"
            raise MonitorError(msg)
        where = {"model": _need(model, "model"), **{k: v for k, v in filters.items() if v is not None}}
        newest = f" ORDER BY `period_date` DESC, `monitoring_period` DESC, `light_rank` DESC LIMIT {SERIES_LIMIT + 1}"
        rows = self._read(self._t("latest"), tuple(SCHEMAS[RESULTS]), where, newest)
        return newest_periods(rows, "monitoring_period")

    def alerts(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the open alerts with their latest action (the queue), of one model or of all."""
        where = {"model": name} if name else {}
        table = self._t(SERVING_ALERTS) if self.serving else self._t("open_alerts")
        return self._read(table, tuple(SCHEMAS[ALERTS]), where, " ORDER BY `severity_rank` DESC, `alert_id`")

    def incidents(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the incidents (alerts per model and opening period), worst first; needs ``serving``."""
        where = {"model": name} if name else {}
        return self._read_serving(INCIDENTS, where, " ORDER BY `severity_rank` DESC, `period` DESC, `model`")

    def series_index(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return one row per series with its extent and latest light; needs ``serving``.

        An index longer than one read keeps its first rows; :meth:`read_series_index` also says that there are more.
        """
        return self.read_series_index(name).rows

    def read_series_index(self, name: str | None = None, /) -> ListRead:
        """Return the first rows of the index of series and whether it goes on."""
        where = {"model": name} if name else {}
        tail = f" ORDER BY `model`, `column`, `metric`, `segment` LIMIT {SERIES_LIMIT + 1}"
        return first_rows(self._read_serving(SERIES_INDEX, where, tail))

    def _read_serving(self, kind: str, where: dict[str, str], tail: str) -> list[dict[str, Any]]:
        if not self.serving:
            msg = f"model monitoring {kind.removeprefix('serving_')}: reads the serving tables; build with serving=True"
            raise MonitorError(msg)
        return self._read(self._t(kind), SERVING_COLUMNS[kind][:-3], where, tail)

    def actions(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the action history, newest first.

        A history longer than one read keeps its newest rows; :meth:`read_actions` also says where it then starts.
        """
        return self.read_actions(name).points

    def read_actions(self, name: str | None = None, /) -> SeriesRead:
        """Return the newest actions, newest first, with their first ``created_at`` when older were left out."""
        where = {"model": name} if name else {}
        newest = f" ORDER BY `created_at` DESC, `action_id` DESC LIMIT {SERIES_LIMIT + 1}"
        read = newest_periods(self._read(self._t(ACTIONS), tuple(SCHEMAS[ACTIONS]), where, newest), "created_at")
        return replace(read, points=read.points[::-1])

    def latest_decisions(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the latest action of each alert, of one model or of all, whatever the length of the history."""
        statement = latest_decisions_statement(self._t(ACTIONS), tuple(SCHEMAS[ACTIONS]), "model", one=bool(name))
        return self.sql.run(statement, {"model": name} if name else {})

    def runs(self, name: str | None = None, /, limit: int = 20) -> list[dict[str, Any]]:
        """Return the latest runs, newest first."""
        where = {"model": name} if name else {}
        return self._read(
            self._t(RUNS), tuple(SCHEMAS[RUNS]), where, f" ORDER BY `started_at` DESC LIMIT {max(1, int(limit))}"
        )

    def response(self) -> Response:
        """Return the median wait for a first decision over every model, in one statement."""
        statement = response_statement(first_seen_select(self.scope, self.prefix), self._t(ACTIONS), "model")
        return response_of(self.sql.run(statement, {"since": response_since(self._now())}))

    def latest_finished(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return one row per model (or the one given) with its latest ``finished_at``.

        One grouped statement instead of reading the run history; the alerts overlay needs only these timestamps.
        """
        clauses = ["`finished_at` IS NOT NULL", "`finished_at` <> ''"]
        if name:
            clauses.append("`model` = :model")
        where = " AND ".join(clauses)
        statement = (
            f"SELECT `model`, MAX(`finished_at`) AS `finished_at` FROM {self._t(RUNS)} "  # noqa: S608 - validated names
            f"WHERE {where} GROUP BY `model`"
        )
        return self.sql.run(statement, {"model": name} if name else {})

    def version(self) -> str:
        """Return the data version a cache keys on: the latest finished run (serving rows when on) and latest decision.

        One statement of scalar ``MAX`` subqueries (a timestamp column each), so the probe is a single round trip and
        stays cheap on a large history.
        """
        run = (STATUS, "served_at") if self.serving else (RUNS, "finished_at")
        parts = [(run[0], run[1]), (ACTIONS, "created_at")]
        scalars = ", ".join(
            f"(SELECT MAX(`{column}`) FROM {self._t(table)}) AS `p{i}`"  # noqa: S608 - validated names
            for i, (table, column) in enumerate(parts)
        )
        rows = self.sql.run(f"SELECT {scalars}", {})
        row = rows[0] if rows else {}
        return "|".join(str(row.get(f"p{i}") or "") for i in range(len(parts)))

    def act(  # noqa: PLR0913 - one keyword per column a person writes
        self, *, model: str, alert_id: str, action: str, reason: str, author: str, valid_until: str = ""
    ) -> dict:
        """Append a human action on an alert (analysis, closed, risk_accepted) and return the row written."""
        row = action_row(
            model=model, alert_id=alert_id, action=action, reason=reason, author=author, created_at=self._now(),
            valid_until=valid_until,
        )  # fmt: skip
        statement, params = write_row(self._t(ACTIONS), row, tuple(SCHEMAS[ACTIONS]))
        self.sql.run(statement, params)
        return row

    def decide(self, name: str, /, *, alert_id: str, action: str, reason: str, author: str, **extra: str) -> dict:
        """Append a human action on an alert of the model ``name`` (the shared form of ``act``)."""
        return self.act(model=name, alert_id=alert_id, action=action, reason=reason, author=author, **extra)

    def replay(self, model: str, *, config: ModelMonitorConfig | None = None, as_of: str = "") -> list[dict[str, Any]]:
        """Return the alerts rebuilt from the model's stored results, runs and actions on the date ``as_of``.

        Nothing is written; ``config`` recolors the stored values with its current limits and persistence policy.
        A history longer than one read keeps its newest periods; :meth:`read_replay` also says what was left out.
        """
        alerts = self.read_replay(model, config=config, as_of=as_of).alerts
        return [{k: v for k, v in a.items() if k != "unseen"} for a in alerts]

    def read_replay(self, model: str, *, config: ModelMonitorConfig | None = None, as_of: str = "") -> ReplayRead:
        """Replay as :meth:`replay` does, and say what the reads of results, runs and actions left out."""
        _need(model, "model")
        where = {"model": model}
        newest = (
            " ORDER BY `period_date` DESC, `monitoring_period` DESC, `computed_at` DESC, `light_rank` DESC"
            f" LIMIT {_RESULT_LIMIT + 1}"
        )
        found = self._read(self._t(RESULTS), tuple(SCHEMAS[RESULTS]), where, newest)
        # By finish: a run left out then finished before every run read, so a period with a run read has its latest.
        tail = f" ORDER BY `finished_at` DESC, `run_id` DESC LIMIT {SERIES_LIMIT + 1}"
        runs = self._read(self._t(RUNS), tuple(SCHEMAS[RUNS]), where, tail)
        results = newest_periods(found, "monitoring_period", _RESULT_LIMIT)
        if len(runs) > SERIES_LIMIT:
            runs = runs[:SERIES_LIMIT]
            results = _judged_tail(results, runs)
        actions = self.read_actions(model)
        rows, alerts = replay_alerts(
            [_typed(RESULTS, r) for r in results.points], [_typed(RUNS, r) for r in runs], config=config,
            created_at=self._now(), actions=actions.points, as_of=as_of,
        )  # fmt: skip
        if results.cut:
            alerts = unseen_history(rows, alerts, config)
        return ReplayRead(alerts, results.cut, actions.cut)

    def rerun(self, job_id: str | int) -> dict[str, Any]:
        """Start a run of the project's job, which re-judges the models and folds the decisions; return its run id."""
        if self.jobs is None:
            msg = "model monitoring rerun needs a jobs client"
            raise MonitorError(msg)
        try:
            job = int(job_id)
        except (TypeError, ValueError):
            msg = "model monitoring rerun: job id must be a number; check the `job` it was given"
            raise MonitorError(msg) from None
        started = self.jobs.run_now(job_id=job)
        return {"job_id": job, "run_id": getattr(started, "run_id", None)}


def _need(value: str, what: str) -> str:
    if not value or not value.strip():
        msg = f"model monitoring: {what} is required"
        raise MonitorError(msg)
    return value


__all__ = ["ModelOperations", "ReplayRead"]
