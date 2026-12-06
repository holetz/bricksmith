"""Per-task Spark resource metrics: one job group per task run, its stage metrics summed into one row.

:class:`SparkMetrics` is opt-in (``run_plan(spark_metrics=...)``, ``run apply --spark-metrics``). Before a task's first
attempt it sets a Spark job group of its own on the worker thread (PySpark's pinned-thread mode gives each Python
thread its own JVM thread, so concurrent tasks never share a group) and clears it when the task ends. The row then
sums, over the stages of the jobs in that group that actually ran (skipped stages excluded), the executor CPU and run
time, input and output bytes, shuffle read and write bytes and memory and disk spill, read from the driver's status
tracker and the Spark UI REST API through :data:`bricksmith._http.OPENER`.

Jobs a task starts from threads it creates itself are not attributed. Without a classic ``SparkContext`` (Spark
Connect, serverless compute) or with the UI disabled, the row says ``available: false`` with a ``note`` and carries no
numbers; collecting never changes a task's state. Rows ride the ``task_finished`` event, so the run log keeps them
beside the ``seconds`` the duration estimates read (:func:`rows_from_runs`).
"""

from __future__ import annotations

import contextlib
import json
import re
import urllib.error
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote

from bricksmith._http import OPENER
from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.ops.runlog import RunLog

#: Metric fields of a row and, per field, the stage field it sums and the factor to its unit.
METRICS: dict[str, tuple[str, float]] = {
    "cpu_seconds": ("executorCpuTime", 1e-9),
    "run_seconds": ("executorRunTime", 1e-3),
    "input_bytes": ("inputBytes", 1),
    "output_bytes": ("outputBytes", 1),
    "shuffle_read_bytes": ("shuffleReadBytes", 1),
    "shuffle_write_bytes": ("shuffleWriteBytes", 1),
    "memory_spill_bytes": ("memoryBytesSpilled", 1),
    "disk_spill_bytes": ("diskBytesSpilled", 1),
}
#: Every key of a row, in order.
ROW_FIELDS = (
    "task_id", "run_id", "job_group", "attempts", "seconds", "available", "note", *METRICS, "jobs", "stages",
)  # fmt: skip
_GROUP_PROPERTIES = ("spark.jobGroup.id", "spark.job.description", "spark.job.interruptOnCancel")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_SKIPPED = "SKIPPED"
_NOT_FOUND = 404


class StageReader(Protocol):
    """Returns the attempts of one stage as the Spark status API describes them (``status`` and metric fields)."""

    def stage_attempts(self, stage_id: int) -> Sequence[Mapping[str, Any]]:
        """Return the attempts of ``stage_id``; none when the stage is unknown."""
        ...


class RestStageReader:
    """Reads stage attempts from the driver's Spark UI REST API (``/api/v1/applications/<app>/stages/<id>``)."""

    def __init__(self, ui_url: str, app_id: str, *, timeout: float = 10.0) -> None:
        """Bind the UI address and the application id."""
        self.base = f"{ui_url.rstrip('/')}/api/v1/applications/{quote(app_id, safe='')}/stages"
        self.timeout = timeout

    @classmethod
    def for_context(cls, sc: Any) -> RestStageReader:  # noqa: ANN401 - a SparkContext
        """Return the reader of ``sc``'s UI; a disabled UI is a :class:`~bricksmith.errors.ConfigError`."""
        url = sc.uiWebUrl
        if not url:
            msg = "the Spark UI is disabled (spark.ui.enabled=false), so stage metrics cannot be read"
            raise ConfigError(msg)
        return cls(str(url), str(sc.applicationId))

    def stage_attempts(self, stage_id: int) -> list[dict[str, Any]]:
        """Return the stage's attempts; an unknown stage (404) has none."""
        try:
            with OPENER.open(f"{self.base}/{int(stage_id)}", timeout=self.timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            if error.code == _NOT_FOUND:
                return []
            raise
        return [dict(a) for a in data] if isinstance(data, list) else [dict(data)]


def job_group(run_id: str, task_id: str) -> str:
    """Return the job group of one task run: ``bricksmith-<run>-<task>`` with unsafe characters replaced."""
    return _UNSAFE.sub("_", f"bricksmith-{run_id}-{task_id}")


class Tracking:
    """One task run's job group on the current thread; :meth:`release` clears it, :meth:`row` reads the metrics."""

    def __init__(self, owner: SparkMetrics, task_id: str, run_id: str, sc: Any, note: str = "") -> None:  # noqa: ANN401
        """Keep what the row needs; ``sc`` is ``None`` when no SparkContext could be reached."""
        self.owner, self.task_id, self.run_id, self.sc, self.note = owner, task_id, run_id, sc, note
        self.group = job_group(run_id, task_id)

    def release(self) -> None:
        """Clear the job group from the current thread (a failure to clear is ignored)."""
        if self.sc is None:
            return
        for key in _GROUP_PROPERTIES:
            try:
                self.sc.setLocalProperty(key, None)
            except Exception:  # noqa: BLE001, S112 - clearing is best effort; the next task sets its own group
                continue

    def row(self, *, attempts: int, seconds: float) -> dict[str, Any]:
        """Return the row of this task run; a reading failure gives ``available: false`` with the reason."""
        row: dict[str, Any] = {
            "task_id": self.task_id, "run_id": self.run_id, "job_group": self.group, "attempts": attempts,
            "seconds": round(seconds, 3), "available": False, "note": self.note,
        }  # fmt: skip
        if self.sc is None:
            return row
        try:
            row.update(self.owner.measure(self.sc, self.group))
        except Exception as error:  # noqa: BLE001 - collecting never fails a task
            row["note"] = f"stage metrics unavailable: {type(error).__name__}: {error}"
            return row
        row["available"], row["note"] = True, ""
        return row


class SparkMetrics:
    """Opt-in per-task resource metrics of a Spark session; ``session`` is the session or a callable returning it."""

    def __init__(
        self,
        session: object,
        *,
        reader: StageReader | None = None,
        settle_millis: int = 10_000,
    ) -> None:
        """Keep the session (resolved on first use), the stage reader (default: the UI REST API) and the drain wait."""
        self._session = session
        self._reader = reader
        self.settle_millis = settle_millis

    def _context(self) -> Any:  # noqa: ANN401 - a SparkContext
        session = self._session() if callable(self._session) else self._session
        return session.sparkContext  # type: ignore[attr-defined]

    def begin(self, task_id: str, run_id: str) -> Tracking:
        """Set the task run's job group on the current thread; without a SparkContext the row will say why."""
        try:
            sc = self._context()
        except Exception as error:  # noqa: BLE001 - Spark Connect and serverless have no SparkContext
            note = f"no classic SparkContext ({type(error).__name__}); serverless and Spark Connect expose no metrics"
            return Tracking(self, task_id, run_id, None, note)
        tracking = Tracking(self, task_id, run_id, sc)
        sc.setJobGroup(tracking.group, f"bricksmith task {task_id}", interruptOnCancel=False)
        return tracking

    def measure(self, sc: Any, group: str) -> dict[str, Any]:  # noqa: ANN401 - a SparkContext
        """Sum the metrics of the stages that ran in ``group``'s jobs, after the listener bus settles."""
        _settle(sc, self.settle_millis)
        tracker = sc.statusTracker()
        jobs = list(tracker.getJobIdsForGroup(group))
        stage_ids: set[int] = set()
        for job in jobs:
            info = tracker.getJobInfo(job)
            if info is not None:
                stage_ids.update(int(s) for s in info.stageIds)
        reader = self._stage_reader(sc)
        totals: dict[str, float] = dict.fromkeys(METRICS, 0.0)
        stages = 0
        for stage_id in sorted(stage_ids):
            attempts = [a for a in reader.stage_attempts(stage_id) if str(a.get("status", "")).upper() != _SKIPPED]
            if not attempts:
                continue
            stages += 1
            for name, (source, factor) in METRICS.items():
                totals[name] += sum(float(a.get(source) or 0) for a in attempts) * factor
        values: dict[str, Any] = {
            name: round(value, 3) if name.endswith("_seconds") else int(value) for name, value in totals.items()
        }
        return {**values, "jobs": len(jobs), "stages": stages}

    def _stage_reader(self, sc: Any) -> StageReader:  # noqa: ANN401 - a SparkContext
        return self._reader if self._reader is not None else RestStageReader.for_context(sc)


def _settle(sc: Any, millis: int) -> None:  # noqa: ANN401 - a SparkContext
    """Wait (best effort) until the driver's listener bus has delivered every event, so finished stages are stored."""
    with contextlib.suppress(Exception):  # an older Spark or a missing bus only risks a late stage
        sc._jsc.sc().listenerBus().waitUntilEmpty(millis)  # noqa: SLF001 - no public API exposes the drain


def rows_from_runs(log: RunLog) -> list[dict[str, Any]]:
    """Return one metrics row per task run the log holds (most recent run first), with its ``seconds``."""
    rows: list[dict[str, Any]] = []
    for run in log.runs:
        for task in run.tasks.values():
            if task.spark:
                row = {"run_id": run.run_id, **dict(task.spark)}
                row["seconds"] = task.seconds if task.seconds is not None else row.get("seconds")
                rows.append(row)
    return rows


__all__ = [
    "METRICS", "ROW_FIELDS", "RestStageReader", "SparkMetrics", "StageReader", "Tracking", "job_group",
    "rows_from_runs",
]  # fmt: skip
