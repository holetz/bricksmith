"""The offline browser harness: the app on a free local port over in-memory fake operations of both monitors.

Nothing here reaches a workspace. The fakes implement the monitors' operations with synthetic data, record the writes
they receive and count the reads in flight, so a test can assert that the page loaded its blocks in parallel.
"""

# ruff: noqa: ARG002 - the fakes keep the signatures of the operations they stand for

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

from bricksmith.app.server import create_app
from bricksmith.monitor.actions import RESOLUTIONS, action_row
from bricksmith.monitor.model.ops import ReplayRead
from bricksmith.monitor.operations import Response, SeriesRead
from bricksmith.monitor.settings_ops import SettingsOperations
from bricksmith.monitor.stability.ops import Behind
from tests.fixtures.local_server import Served
from tests.fixtures.settings_table import SettingsTable

if TYPE_CHECKING:
    from collections.abc import Callable

NOW = "2026-02-01T00:00:00+00:00"
PERIODS = [f"2025-{month:02d}" for month in range(2, 13)] + ["2026-01"]
READ_DELAY = 0.12


class Probe:
    """Count the reads in flight: ``peak`` is the most that overlapped, ``reads`` the paths served."""

    def __init__(self, delay: float = READ_DELAY) -> None:
        """Start with nothing in flight; every read sleeps ``delay`` seconds so overlapping is measurable."""
        self.delay, self.peak, self.reads = delay, 0, []
        self._now, self._lock = 0, threading.Lock()

    def read(self, name: str) -> None:
        """Account one read: enter, wait, leave."""
        with self._lock:
            self._now += 1
            self.peak = max(self.peak, self._now)
            self.reads.append(name)
        time.sleep(self.delay)
        with self._lock:
            self._now -= 1


LIMITS = {"psi": (0.1, 0.25), "median": (1.2, 1.6), "auc": (0.75, 0.7)}  # metric -> (green, red) limit
BASES = {"psi": 0.06, "median": 0.9, "auc": 0.82}
SLOPES = {"psi": 0.004, "median": 0.01, "auc": -0.003}
SPIKES = {  # (column, metric, segment, period index) -> value
    ("amount", "psi", "", 11): 0.31, ("amount", "median", "", 10): 1.3, ("country", "psi", "store", 11): 0.18,
    ("", "auc", "", 11): 0.62,
}  # fmt: skip
ALERT_IDS = {("amount", "psi", "", 11): "orders|amount|psi|2026-01", ("", "auc", "", 11): "churn|3|auc|2026-01"}


def _point(who: tuple[str, str, str], key: tuple[str, str, str, str], index: int) -> dict[str, Any]:
    """One period of one column, metric, segment and version: value, limits, trend band, mark and light."""
    name, entity_column, period_column = who
    column, metric, segment, version = key
    green, red = LIMITS[metric]
    base = BASES[metric] + SLOPES[metric] * index + 0.01 * len(segment) * BASES[metric]
    spiked = version in ("", "3")
    value = SPIKES.get((column, metric, segment, index), base) if spiked else base * 1.01
    falling = metric == "auc"
    high = value < green if falling else value > green
    worst = value < red if falling else value > red
    row = {
        entity_column: name, period_column: PERIODS[index], "metric": metric, "segment": segment,
        "value": round(value, 3), "green_limit": green, "red_limit": red,
        "trend_lower": round(BASES[metric] - 0.05, 3), "trend_upper": round(BASES[metric] + 0.35, 3),
        "light": "red" if worst else "yellow" if high else "green",
        "mark": "accepted" if index == 2 and not segment else "",
        "alert_id": ALERT_IDS.get((column, metric, segment, index), "") if spiked else "",
    }  # fmt: skip
    if column:
        row["column"] = column
    if version:
        row["model_version"] = version
    return row


def _series(who: tuple[str, str, str], dims: tuple[tuple[str, ...], ...]) -> list[dict[str, Any]]:
    """Return twelve periods for every combination of ``dims`` (columns, metrics, segments, versions)."""
    columns, metrics, segments, versions = dims
    return [
        _point(who, (column, metric, segment, version), index)
        for version in versions
        for column in columns
        for metric in metrics
        for segment in segments
        for index in range(len(PERIODS))
    ]


class Fake:
    """One monitor's operations over memory; ``extras`` adds the methods only one monitor offers."""

    def __init__(self, probe: Probe, entity: str, status: list[dict[str, Any]], alerts: list[dict[str, Any]]) -> None:
        """Hold the status rows and open alerts; decisions land in ``decisions``, calls in ``calls``."""
        self.probe, self.entity, self._status, self._alerts = probe, entity, status, alerts
        self.decisions: list[dict[str, Any]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.version_counter = 0
        self.cut: tuple[str, bool] = ("", False)
        self.actions_cut: tuple[str, bool] = ("", False)
        self.answered = Response(alerts=12, days=3, undated=0)

    def version(self) -> str:
        """Return a data version that changes with every write."""
        return f"v{len(self.decisions)}-{len(self.calls)}"

    def add_alert(self, name: str, alert_id: str, **fields: str) -> dict[str, Any]:
        """Open one more alert of ``name`` (a test's own queue shape); ``fields`` override the defaults."""
        row = {
            "alert_id": alert_id, self.entity: name, "severity": "yellow", "state": "open", "message": alert_id,
            "valid_until": "", "column": "", "metric": "", "segment": "", **fields,
        }  # fmt: skip
        self._alerts.append(row)
        return row

    def judge(self, index: int, **fields: Any) -> None:  # noqa: ANN401 - whatever a status row holds
        """Change the status row ``index``, as a new run would."""
        self._status[index].update(fields)

    def seed(self, name: str, count: int) -> None:
        """Open ``count`` numbered alerts of ``name``, spread over two columns and metrics."""
        for number in range(count):
            column, metric = ("amount", "psi") if number % 2 else ("age", "mean")
            self.add_alert(
                name, f"{name}|{column}|{metric}|bulk-{number:03d}", column=column, metric=metric,
                message=f"bulk alert {number:03d}",
            )  # fmt: skip

    def status(self) -> list[dict[str, Any]]:
        """Return the status rows."""
        self.probe.read("status")
        return [dict(r) for r in self._status]

    def alerts(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the open alerts of ``name``."""
        self.probe.read("alerts")
        return [dict(a) for a in self._alerts if not name or a[self.entity] == name]

    def actions(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return the decisions written, newest first."""
        self.probe.read("actions")
        return [dict(d) for d in reversed(self.decisions) if not name or d[self.entity] == name]

    def read_actions(self, name: str | None = None, /) -> SeriesRead:
        """Return the decisions, cut at ``self.actions_cut`` (``(since, partial)``) when a test sets it."""
        return SeriesRead(self.actions(name), *self.actions_cut)

    def response(self) -> Response:
        """Return the response time a test sets in ``self.answered``."""
        self.probe.read("response")
        return self.answered

    def runs(self, name: str | None = None, /, limit: int = 20) -> list[dict[str, Any]]:
        """Return two finished runs of ``name``."""
        self.probe.read("runs")
        return [
            {self.entity: name or "", "started_at": f"2026-01-{day}T06:00:00+00:00",
             "finished_at": f"2026-01-{day}T06:09:00+00:00",
             "status": "success", "gate": "passed", "latest_period": "2026-01", "red": 1, "yellow": 2, "message": ""}
            for day in ("31", "30")
        ][:limit]  # fmt: skip

    def latest_finished(self, name: str | None = None, /) -> list[dict[str, Any]]:
        """Return one row per entity with its latest ``finished_at`` (the alerts overlay's only run input)."""
        self.probe.read("runs")
        return [{self.entity: name or "", "finished_at": "2026-01-31T06:09:00+00:00"}]

    def series(self, name: str, **filters: str) -> list[dict[str, Any]]:
        """Return the series of ``name`` (overridden per monitor)."""
        raise NotImplementedError

    def read_series(self, name: str, **filters: str) -> SeriesRead:
        """Return the series, cut at ``self.cut`` (``(since, partial)``) when a test sets it."""
        return SeriesRead(self.series(name, **filters), *self.cut)

    def decide(self, name: str, /, *, alert_id: str, action: str, reason: str, author: str, **extra: str) -> dict:
        """Record a decision as the real operations would store it."""
        row = action_row(
            entity=self.entity, name=name, alert_id=alert_id, action=action, reason=reason, author=author,
            created_at=NOW, resolutions=RESOLUTIONS if self.entity == "dataset" else (), **extra,
        )  # fmt: skip
        self.decisions.append(row)
        self.calls.append(("decide", row))
        return row


class FakeStability(Fake):
    """The stability monitor: datasets, marks and the reprocess job."""

    def __init__(self, probe: Probe) -> None:
        """Two datasets: ``orders`` with two open alerts, ``customers`` healthy."""
        status = [
            {"dataset": "orders", "status": "red", "latest_period": "2026-01", "open_alerts": 2, "red": 2, "yellow": 1,
             "last_run_at": "2026-01-31T06:09:00+00:00", "domain": "sales", "criticality": "high", "gate": "passed"},
            {"dataset": "customers", "status": "green", "latest_period": "2026-01", "open_alerts": 0, "red": 0,
             "yellow": 0, "last_run_at": "2026-01-31T06:11:00+00:00", "domain": "people", "criticality": "low",
             "gate": "passed"},
        ]  # fmt: skip
        alerts = [
            {"alert_id": "orders|amount|psi|2026-01", "dataset": "orders", "severity": "red", "state": "open",
             "message": "amount drifted: psi 0.31 over the limit 0.25", "valid_until": "", "column": "amount",
             "metric": "psi", "segment": ""},
            {"alert_id": "orders|amount|mean|2025-12", "dataset": "orders", "severity": "yellow", "state": "open",
             "message": "amount mean moved 8%", "valid_until": "", "column": "amount", "metric": "mean",
             "segment": ""},
        ]  # fmt: skip
        super().__init__(probe, "dataset", status, alerts)
        self.marks_cut: tuple[str, bool] = ("", False)
        self.late = Behind(periods=2, late=({"name": "orders", "periods": 2},), declared=1, undeclared=1)
        self.marks_held: list[dict[str, Any]] = [
            {"mark_id": "m1", "dataset": "orders", "period": "2025-04", "mark": "accepted", "reason": "known promotion",
             "author": "seed@example.org", "valid_until": "", "segment": "", "column": "", "metric": ""},
        ]  # fmt: skip

    def series(self, name: str, **filters: str) -> list[dict[str, Any]]:
        """Return twelve periods of each column, metric and segment, with a trend band and one mark."""
        self.probe.read("series")
        return _series(
            (name, "dataset", "period"), (("amount", "country"), ("psi", "median"), ("", "web", "store"), ("",))
        )

    def behind(self) -> Behind:
        """Return the periods behind schedule a test sets in ``self.late``."""
        self.probe.read("behind")
        return self.late

    def marks(self, name: str | None = None, as_of: str | None = None) -> list[dict[str, Any]]:
        """Return the marks in force."""
        self.probe.read("marks")
        return [dict(m) for m in self.marks_held if not name or m["dataset"] == name]

    def read_marks(self, name: str | None = None, as_of: str | None = None) -> SeriesRead:
        """Return the marks in force, cut at ``self.marks_cut`` (``(since, partial)``) when a test sets it."""
        return SeriesRead(self.marks(name, as_of), *self.marks_cut)

    def mark(self, *, unmark: bool = False, mark: str = "", **fields: str) -> dict[str, Any]:
        """Hold a mark, or drop the one of the selector."""
        key = (fields.get("period"), fields.get("segment", ""), fields.get("column", ""), fields.get("metric", ""))
        self.marks_held = [m for m in self.marks_held if (m["period"], m["segment"], m["column"], m["metric"]) != key]
        row = {"mark_id": f"m{len(self.calls) + 2}", "mark": mark, "segment": "", "column": "", "metric": "", **fields}
        if not unmark:
            self.marks_held.append(row)
        self.calls.append(("unmark" if unmark else "mark", row))
        return row

    def reprocess(self, job_id: str | int, periods: str) -> dict[str, Any]:
        """Pretend to start the reprocess job."""
        self.calls.append(("reprocess", {"job_id": job_id, "periods": periods}))
        return {"run_id": 7, "job_id": job_id, "periods": periods}


class FakeModel(Fake):
    """The model monitor: versions, replay and rerun."""

    def __init__(self, probe: Probe) -> None:
        """Two versions of ``churn``: v3 red, v2 green."""
        status = [
            {"model": "churn", "model_version": "3", "monitoring_period": "2026-01", "light": "red", "red": 1,
             "yellow": 1, "errors": 0},
            {"model": "churn", "model_version": "3", "monitoring_period": "2025-12", "light": "green", "red": 0,
             "yellow": 0, "errors": 0},
            {"model": "churn", "model_version": "2", "monitoring_period": "2026-01", "light": "green", "red": 0,
             "yellow": 0, "errors": 0},
        ]  # fmt: skip
        alerts = [
            {"alert_id": "churn|3|auc|2026-01", "model": "churn", "severity": "red", "state": "open",
             "message": "auc fell below 0.70", "valid_until": ""},
        ]  # fmt: skip
        super().__init__(probe, "model", status, alerts)
        # set by a test: what the replay reads left out, and whether it rebuilds any alert
        self.replay_cut: dict[str, Any] | None = None
        self.replay_unseen: list[str] = []
        self.replay_empty = False

    def series(self, name: str, **filters: str) -> list[dict[str, Any]]:
        """Return twelve periods of each metric and version."""
        self.probe.read("series")
        return _series((name, "model", "monitoring_period"), (("",), ("auc", "psi"), ("",), ("2", "3")))

    def replay(self, name: str, *, as_of: str = "", **_: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        """Return the alerts a run would rebuild."""
        self.probe.read("replay")
        return [{"alert_id": "churn|3|auc|2026-01", "severity": "red", "state": "open", "action": "", "valid_until": "",
                 "message": f"as of {as_of or 'today'}"}]  # fmt: skip

    def read_replay(self, name: str, *, as_of: str = "", **_: Any) -> ReplayRead:  # noqa: ANN401
        """Return the replay with what a test says was left out."""
        alerts = [] if self.replay_empty else self.replay(name, as_of=as_of)
        if self.replay_unseen:
            alerts = [{**a, "unseen": self.replay_unseen} for a in alerts]
        return ReplayRead(alerts, self.replay_cut)

    def rerun(self, job_id: str | int) -> dict[str, Any]:
        """Pretend to start the project's job."""
        self.calls.append(("rerun", {"job_id": job_id}))
        return {"run_id": 9, "job_id": job_id}


class FakeSettings(SettingsOperations):
    """The settings operations over a table in memory: the statements are the real ones, run by SQLite."""

    def __init__(self) -> None:
        """Start empty."""
        held = SettingsTable()
        super().__init__(held, "main.mon.settings")
        self.held = held.rows  # the rows a test seeds
        self.since = ""  # set by a test: what is in effect and what waits passed the limit, and start here

    def in_force(self, monitor: str, entity: str, on: str) -> SeriesRead:
        """Return the rows in effect, cut where ``since`` says."""
        return self._started(super().in_force(monitor, entity, on))

    def open_proposals(
        self, monitor: str | None = None, entity: str | None = None, *, change_id: str | None = None
    ) -> SeriesRead:
        """Return the open proposals, cut where ``since`` says."""
        return self._started(super().open_proposals(monitor, entity, change_id=change_id))

    def _started(self, read: SeriesRead) -> SeriesRead:
        """Return ``read`` cut where a test says, else as the real bound left it."""
        return SeriesRead(read.points, self.since) if self.since else read


class Harness(Served):
    """The app served on a free local port, with the fakes behind it."""

    def __init__(self, *, delay: float = READ_DELAY, job: str | None = "42") -> None:
        """Build the fakes and the app, bound to a free port."""
        self.probe = Probe(delay)
        self.stability, self.model, self.settings = FakeStability(self.probe), FakeModel(self.probe), FakeSettings()
        self.hold_port()
        hosts = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        ops = {"stability": self.stability, "model": self.model}
        self.app = create_app(
            lambda _token: ops, allowed_hosts=hosts, job_id=job, clock=lambda: NOW,
            settings_for=lambda _token: self.settings,
        )  # fmt: skip


def wait_for(check: Callable[[], bool], seconds: float = 5.0) -> bool:
    """Poll ``check`` until it holds or the time is up."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return check()
