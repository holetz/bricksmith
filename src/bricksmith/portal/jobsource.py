"""The jobs source of the portal: a bundle's Databricks jobs and their runs through the Jobs API, with one profile.

:class:`JobsSource` wraps a workspace client (a ``WorkspaceClient`` built from one explicit profile, or a fake). It
lists the bundle's jobs — a job belongs to the bundle when its deployment metadata path holds ``/.bundle/<name>/``, the
name read from ``bundle.name`` in ``databricks.yml`` (:func:`bundle_name`); without a name every job the profile sees,
capped — with their recent runs, the runs that failed in the last 24 hours and the next scheduled run, computed from
the Quartz cron expression in the job's time zone (:func:`next_fire`). The same list call carries each job's creator,
tasks, compute and parameters (:func:`job_shape`); only :meth:`JobsSource.run_as` asks for one job. The API lists runs
by start and keeps 60 days of them; a failure counts by its end, so each job is read until its runs prove that no older
one ended inside the window, or up to :data:`RUNS_READ`. A job with a timeout whose runs read go back further than
:func:`_reach` plus that timeout is read whole too. The answer says when neither was enough (``partial``).
``recent`` holds every run of that window the read brought, for the day Home shows.
:meth:`JobsSource.run_now` and :meth:`JobsSource.repair` start a run or repair the failed tasks of one; every answer
carries the equivalent ``databricks jobs`` command.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import islice
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bricksmith.clients import import_extra
from bricksmith.errors import MissingExtraError, ValidationError
from bricksmith.ops.redact import redact_text, sensitive_key
from bricksmith.portal.shown import clean

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

#: How many jobs are listed when no bundle name narrows them.
JOB_CAP = 50
#: How many recent runs each job shows.
RUNS_PER_JOB = 5
#: How many runs the API returns in one call, its own maximum.
RUNS_PER_PAGE = 25
#: How many runs of one job are read, at most, to cover :data:`FAILURE_WINDOW`.
RUNS_READ = 4 * RUNS_PER_PAGE
FAILURE_WINDOW = timedelta(hours=24)
#: How long a run may wait in the queue before it starts, "queued for up to 48 hours"
#: (https://docs.databricks.com/aws/en/jobs/advanced, "Enable queueing of job runs").
QUEUE_WAIT = timedelta(hours=48)
#: A timeout above this many seconds reaches further back than any run the platform keeps; the cap keeps dates valid.
_TIMEOUT_CAP = 10**9
#: How many tasks or parameters of one job the list answer carries, at most.
ARRAY_CAP = 100
#: The task types that run on serverless jobs compute when the task names no cluster
#: (https://docs.databricks.com/aws/en/jobs/compute).
_SERVERLESS_TASKS = ("notebook_task", "spark_python_task", "python_wheel_task", "spark_jar_task", "dbt_task")
#: The results of a run that did execute, so a job with one run at a time had finished every older run before it.
_EXECUTED = frozenset({"SUCCESS", "SUCCESS_WITH_FAILURES", "FAILED", "TIMEDOUT"})
_RUNNING = frozenset({"PENDING", "QUEUED", "RUNNING", "TERMINATING", "BLOCKED", "WAITING_FOR_RETRY"})
_FAILED = frozenset({"FAILED", "TIMEDOUT", "INTERNAL_ERROR", "MAXIMUM_CONCURRENT_RUNS_REACHED", "UPSTREAM_FAILED",
                     "SUCCESS_WITH_FAILURES", "UPSTREAM_CANCELED", "DISABLED"})  # fmt: skip
_MONTHS = {
    m: n for n, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)
}
_DAYS = {d: n for n, d in enumerate(("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"), 1)}
_BUNDLE = re.compile(r"^bundle:\s*$")
_NAME = re.compile(r"""^\s+name:\s*["']?([^"'#\s]+)["']?\s*(#.*)?$""")
_QUARTZ_FIELDS = 6
_QUARTZ_WITH_YEAR = 7
_HORIZON_DAYS = 4 * 366


def bundle_name(project: Path) -> str | None:
    """Return ``bundle.name`` from ``project/databricks.yml`` (a line parser, no YAML dependency), or ``None``."""
    path = project / "databricks.yml"
    if not path.is_file():
        return None
    inside = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if _BUNDLE.match(line):
            inside = True
        elif inside and line and not line[0].isspace():
            inside = False
        elif inside and (found := _NAME.match(line)):
            return found.group(1)
    return None


def _value(word: str, names: dict[str, int]) -> int:
    word = word.upper()
    if word in names:
        return names[word]
    if any(c in word for c in "LW#"):
        msg = f"unsupported cron value {word!r} (L, W and # are not evaluated)"
        raise ValidationError(msg)
    if not word.isdigit():
        msg = f"unsupported cron value {word!r}"
        raise ValidationError(msg)
    return int(word)


def _field(text: str, low: int, high: int, names: dict[str, int] | None = None) -> set[int] | None:
    """Return the allowed values of one Quartz field (``None`` for ``*`` or ``?``)."""
    if text in ("*", "?"):
        return None
    allowed: set[int] = set()
    for part in text.split(","):
        base, _, step_text = part.partition("/")
        step = int(step_text) if step_text.isdigit() else 1
        if step_text and not step_text.isdigit():
            msg = f"unsupported cron step {part!r}"
            raise ValidationError(msg)
        if base == "*":
            first, last = low, high
        elif "-" in base:
            a, b = base.split("-", 1)
            first, last = _value(a, names or {}), _value(b, names or {})
        else:
            first = _value(base, names or {})
            last = high if step_text else first
        if not low <= first <= high or not low <= last <= high:
            msg = f"cron value out of range in {part!r} ({low}-{high})"
            raise ValidationError(msg)
        allowed.update(range(first, last + 1, step))
    return allowed


@dataclass(frozen=True)
class Quartz:
    """A parsed Quartz cron expression: seconds, minutes, hours, day of month, month, day of week (Sunday = 1)."""

    seconds: set[int] | None
    minutes: set[int] | None
    hours: set[int] | None
    days: set[int] | None
    months: set[int] | None
    weekdays: set[int] | None

    @classmethod
    def parse(cls, expression: str) -> Quartz:
        """Parse the six (or seven, with a year) fields; refuse what the evaluator does not support."""
        parts = expression.split()
        if len(parts) not in (_QUARTZ_FIELDS, _QUARTZ_WITH_YEAR):
            msg = f"a Quartz cron expression has 6 or 7 fields, got {len(parts)}"
            raise ValidationError(msg)
        if len(parts) == _QUARTZ_WITH_YEAR and parts[6] != "*":
            msg = "unsupported cron year field"
            raise ValidationError(msg)
        return cls(
            _field(parts[0], 0, 59), _field(parts[1], 0, 59), _field(parts[2], 0, 23), _field(parts[3], 1, 31),
            _field(parts[4], 1, 12, _MONTHS), _field(parts[5], 1, 7, _DAYS),
        )  # fmt: skip

    def day_matches(self, day: datetime) -> bool:
        """Tell whether ``day`` (a local date) can fire."""
        if self.months is not None and day.month not in self.months:
            return False
        weekday = (day.weekday() + 1) % 7 + 1
        dom = self.days is None or day.day in self.days
        dow = self.weekdays is None or weekday in self.weekdays
        return dom and dow


def _first(allowed: set[int] | None, low: int, high: int, at_least: int) -> int | None:
    pool = range(low, high + 1) if allowed is None else sorted(allowed)
    return next((v for v in pool if v >= at_least), None)


def next_fire(expression: str, timezone: str, after: datetime) -> datetime:
    """Return the first instant (UTC) after ``after`` when the Quartz ``expression`` fires in ``timezone``."""
    cron = Quartz.parse(expression)
    try:
        zone = ZoneInfo(timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        msg = f"unknown time zone {timezone!r}"
        raise ValidationError(msg) from None
    local = (after + timedelta(seconds=1)).astimezone(zone).replace(microsecond=0)
    day = local.replace(hour=0, minute=0, second=0)
    for _ in range(_HORIZON_DAYS):
        if cron.day_matches(day):
            same = day.date() == local.date()
            found = _in_day(cron, day, (local.hour, local.minute, local.second) if same else (0, 0, 0))
            if found is not None:
                return found.astimezone(UTC)
        day = (day + timedelta(days=1)).replace(hour=0, minute=0, second=0)
    msg = f"cron {expression!r} never fires"
    raise ValidationError(msg)


def _in_day(cron: Quartz, day: datetime, start: tuple[int, int, int]) -> datetime | None:
    hour = _first(cron.hours, 0, 23, start[0])
    while hour is not None:
        floor_minute = start[1] if hour == start[0] else 0
        minute = _first(cron.minutes, 0, 59, floor_minute)
        while minute is not None:
            floor_second = start[2] if (hour, minute) == start[:2] else 0
            second = _first(cron.seconds, 0, 59, floor_second)
            if second is not None:
                return day.replace(hour=hour, minute=minute, second=second)
            minute = _first(cron.minutes, 0, 59, minute + 1)
        hour = _first(cron.hours, 0, 23, hour + 1)
    return None


def _word(value: object) -> str:
    """Return an SDK enum's value (or the string itself), upper-case; ``""`` for nothing."""
    if value is None:
        return ""
    return str(getattr(value, "value", value)).upper()


def run_state(run: object) -> str:
    """Map a run's life cycle and result to ``running``, ``succeeded``, ``failed``, ``canceled`` or ``skipped``."""
    state = getattr(run, "state", None)
    life, result = _word(getattr(state, "life_cycle_state", None)), _word(getattr(state, "result_state", None))
    if life in _RUNNING:
        return "running"
    if result == "SUCCESS":
        return "succeeded"
    if result in _FAILED or life == "INTERNAL_ERROR":
        return "failed"
    if result in ("CANCELED", "CANCELLED") or life == "SKIPPED":
        return "canceled" if life != "SKIPPED" else "skipped"
    return "failed" if result else "running"


def _when(millis: object) -> str:
    if not isinstance(millis, int) or isinstance(millis, bool) or millis <= 0:
        return ""
    return datetime.fromtimestamp(millis / 1000, UTC).isoformat(timespec="seconds")


def _task_compute(task: object, clusters: dict[str, object], *, cut: bool) -> str:
    """Return the compute one task runs on, or ``""`` when the task does not say (a warehouse, a pipeline, none).

    ``cut`` says not every job cluster was read, so a key that is not among ``clusters`` says nothing either.
    """
    for field, kind in (("existing_cluster_id", "existing cluster"), ("new_cluster", "job cluster")):
        if getattr(task, field, None):
            return kind
    if key := getattr(task, "job_cluster_key", None):
        cluster = clusters.get(key)
        if cluster is None:
            return "" if cut else "job cluster"
        serverless = getattr(cluster, "serverless_compute", None) or getattr(cluster, "serverless_compute_id", None)
        return "serverless" if serverless else "job cluster"
    if nested := getattr(getattr(task, "for_each_task", None), "task", None):
        return _task_compute(nested, clusters, cut=cut)
    if getattr(getattr(task, "notebook_task", None), "warehouse_id", None):
        return ""
    return "serverless" if any(getattr(task, kind, None) for kind in _SERVERLESS_TASKS) else ""


def _parameter(parameter: object) -> dict[str, Any]:
    """Return a job parameter: its name and default, the default ``None`` when the name looks like a secret."""
    name = str(getattr(parameter, "name", "") or "")
    default = None if sensitive_key(name) else redact_text(str(getattr(parameter, "default", "") or ""))
    return {"name": name, "default": default}


def job_shape(job: object) -> dict[str, Any]:
    """Return who created a job and what it is made of, as far as one listed job says."""
    settings = getattr(job, "settings", None)
    more = bool(getattr(job, "has_more", False))
    tasks = list(getattr(settings, "tasks", None) or [])
    parameters = list(getattr(settings, "parameters", None) or [])
    clusters = {c.job_cluster_key: c for c in getattr(settings, "job_clusters", None) or []}
    cut = more and len(tasks) >= ARRAY_CAP
    found = [_task_compute(task, clusters, cut=more) for task in tasks]
    kinds = sorted(set(found) - {""})
    return {
        "creator": str(getattr(job, "creator_user_name", "") or ""),
        "tasks": {"count": len(tasks), "partial": cut},
        "compute": {
            "kind": "mixed" if len(kinds) > 1 else "".join(kinds),
            "other": found.count(""),
            "partial": cut,
        },
        "parameters": [_parameter(p) for p in parameters],
        "parameters_partial": more and len(parameters) >= ARRAY_CAP,
    }


def _reach(settings: object) -> timedelta:
    """Return how long ago a run must have started, its timeout aside, so that no older one ended inside the window.

    A run can wait :data:`QUEUE_WAIT` before it starts, and nothing says that the timeout covers that wait. Only a job
    that says ``queue.enabled: false`` is known not to queue; with no ``queue`` or no ``enabled`` the wait is added too.
    """
    queues = getattr(getattr(settings, "queue", None), "enabled", None) is not False
    return FAILURE_WINDOW + (QUEUE_WAIT if queues else timedelta())


def _timeout(settings: object) -> timedelta | None:
    """Return the job's timeout, or ``None`` for a job with none (``timeout_seconds`` missing or ``0``)."""
    seconds = getattr(settings, "timeout_seconds", None)
    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds <= 0:
        return None
    return timedelta(seconds=min(seconds, _TIMEOUT_CAP))


def job_link(job_id: object) -> str:
    """Return the portal's address of one job, ``#/jobs/<job_id>``, or of the screen for what is not an id."""
    ok = isinstance(job_id, int) and not isinstance(job_id, bool) and job_id > 0
    return f"#/jobs/{job_id}" if ok else "#/jobs"


def _listed(jobs_api: Any) -> Any:  # noqa: ANN401 - the SDK's jobs service or a fake
    """Return the list answer as the platform sends it: the first 100 tasks of each job, ``has_more`` kept.

    The SDK client's own ``list`` (``JobsExt``) calls ``jobs.get`` for every job with ``has_more``, another bundle's
    too, lets one refused job fail the whole list and removes ``has_more``. The service's base ``list`` does neither.
    """
    try:
        service = import_extra("databricks.sdk.service.jobs", "sdk")
    except MissingExtraError:  # without the SDK, ``jobs_api`` cannot be its service
        return jobs_api.list(expand_tasks=True)
    if isinstance(jobs_api, service.JobsAPI):
        return service.JobsAPI.list(jobs_api, expand_tasks=True)
    return jobs_api.list(expand_tasks=True)


class JobsSource:
    """Read a bundle's jobs and runs, and start or repair runs, through one workspace client."""

    def __init__(  # noqa: PLR0913 - one keyword per setting of the source
        self,
        workspace: Any,  # noqa: ANN401 - a WorkspaceClient or a fake
        *,
        profile: str,
        bundle: str | None = None,
        now: Callable[[], datetime] | None = None,
        cap: int = JOB_CAP,
        runs_per_job: int = RUNS_PER_JOB,
    ) -> None:
        """Bind the client, the profile the commands name, the bundle filter and the clock."""
        self.workspace, self.profile, self.bundle = workspace, profile, bundle
        self._now = now or (lambda: datetime.now(UTC))
        self.cap, self.runs_per_job = cap, runs_per_job

    def _mine(self, job: object) -> bool:
        if not self.bundle:
            return True
        deployment = getattr(getattr(job, "settings", None), "deployment", None)
        path = str(getattr(deployment, "metadata_file_path", "") or "")
        return f"/.bundle/{self.bundle}/" in path

    def _schedule(self, settings: object) -> dict[str, Any] | None:
        schedule = getattr(settings, "schedule", None)
        expression = getattr(schedule, "quartz_cron_expression", None)
        if schedule is None or not expression:
            return None
        timezone = str(getattr(schedule, "timezone_id", "") or "UTC")
        paused = _word(getattr(schedule, "pause_status", None)) == "PAUSED"
        info: dict[str, Any] = {"expression": expression, "timezone": timezone, "paused": paused, "next": "",
                                "note": "paused" if paused else ""}  # fmt: skip
        if not paused:
            try:
                info["next"] = next_fire(expression, timezone, self._now()).isoformat(timespec="seconds")
            except ValidationError as error:
                info["note"] = str(error)
        return info

    def _run(self, run: object) -> dict[str, Any]:
        state = getattr(run, "state", None)
        return {
            "run_id": getattr(run, "run_id", None),
            "job_id": getattr(run, "job_id", None),
            "state": run_state(run),
            "life_cycle": _word(getattr(state, "life_cycle_state", None)),
            "result": _word(getattr(state, "result_state", None)),
            "message": clean(str(getattr(state, "state_message", "") or "")),
            "started": _when(getattr(run, "start_time", None)),
            "ended": _when(getattr(run, "end_time", None)),
            "trigger": _word(getattr(run, "trigger", None)).lower(),
            "url": str(getattr(run, "run_page_url", "") or ""),
        }

    def runs(self, job_id: int) -> list[dict[str, Any]]:
        """Return the job's most recent runs, newest first."""
        found = self.workspace.jobs.list_runs(job_id=job_id, limit=self.runs_per_job, expand_tasks=False)
        rows = [self._run(r) for _, r in zip(range(self.runs_per_job), found or [], strict=False)]
        return sorted(rows, key=lambda r: r["started"], reverse=True)

    def _window(self, job_id: int, since: str, *, overlaps: bool) -> tuple[list[dict[str, Any]], bool]:
        """Return the job's newest runs and whether every run that ended after ``since`` is among them.

        One call reads a page. The next page is asked for only while an older run may have ended inside the window: a
        job that never overlaps itself is covered once a run that executed ended before it.
        """
        found: list[dict[str, Any]] = []
        listed = iter(self.workspace.jobs.list_runs(job_id=job_id, limit=RUNS_PER_PAGE, expand_tasks=False) or [])
        while len(found) < RUNS_READ:
            page = [self._run(run) for run in islice(listed, RUNS_PER_PAGE)]
            found += page
            ended = not overlaps and any(r["result"] in _EXECUTED and "" < r["ended"] < since for r in page)
            if ended or len(page) < RUNS_PER_PAGE:
                return sorted(found, key=lambda r: r["started"], reverse=True), True
        return sorted(found, key=lambda r: r["started"], reverse=True), False

    def _before(self, span: timedelta) -> str:
        """Return the instant ``span`` before now, as the runs write theirs."""
        return (self._now() - span).isoformat(timespec="seconds")

    def jobs(self) -> dict[str, Any]:
        """Return the bundle's jobs with their schedule, recent runs and last state, and the 24-hour failures.

        ``partial`` tells that a failure of the window may be missing: the job list was capped, or the runs of the jobs
        named in ``uncovered`` go back further than what was read. ``settle`` names those of them with no timeout
        that one short enough would read whole. ``recent`` is what was read of the window: ``since``, its ``runs``
        (the ones that started or ended in it, or have not ended) and, per job of ``uncovered``, the start of the oldest
        run read (``floors``): a run that started before it may be missing.
        """
        since = self._before(FAILURE_WINDOW)
        failures: list[dict[str, Any]] = []
        uncovered: list[str] = []
        settle: list[str] = []
        recent: list[dict[str, Any]] = []
        floors: list[dict[str, str]] = []
        jobs: list[dict[str, Any]] = []
        capped = False
        for job in _listed(self.workspace.jobs) or []:
            if not self._mine(job):
                continue
            if len(jobs) >= self.cap:
                capped = True
                break
            settings = getattr(job, "settings", None)
            job_id = getattr(job, "job_id", None)
            name = str(getattr(settings, "name", "") or job_id)
            overlaps = (getattr(settings, "max_concurrent_runs", None) or 1) > 1
            read, covered = self._window(job_id, since, overlaps=overlaps) if isinstance(job_id, int) else ([], True)
            # a run with no start cannot be the oldest one
            oldest = min((r["started"] for r in read if r["started"]), default="")
            if not covered:
                timeout, reach = _timeout(settings), _reach(settings)
                covered = timeout is not None and "" < oldest < self._before(reach + timeout)
                if timeout is None and "" < oldest < self._before(reach):
                    settle.append(name)
            if not covered:
                uncovered.append(name)
                floors.append({"job": name, "since": oldest})
            recent += [
                {"job": name, "job_id": job_id, **{key: run[key] for key in ("run_id", "state", "started", "ended")}}
                for run in read
                if run["state"] == "running" or max(run["started"], run["ended"]) >= since
            ]
            failures += [
                {**run, "job_name": name, "repair": self.command_repair(run["run_id"])}
                for run in read
                if run["state"] == "failed" and (run["ended"] or run["started"]) >= since
            ]
            runs = read[: self.runs_per_job]
            jobs.append({
                # ``key`` is the id as text: a page cannot hold every id as a number
                "job_id": job_id, "key": str(job_id), "name": name,
                "schedule": self._schedule(settings), "runs": runs,
                "last_state": runs[0]["state"] if runs else "no-run",
                **job_shape(job),
                "command": self.command_run_now(job_id) if isinstance(job_id, int) else "",
            })  # fmt: skip
        return {
            "profile": self.profile, "bundle": self.bundle, "capped": capped, "cap": self.cap,
            "jobs": sorted(jobs, key=lambda j: j["name"].lower()),
            "failures": sorted(failures, key=lambda r: r["ended"] or r["started"], reverse=True),
            "partial": capped or bool(uncovered), "uncovered": sorted(uncovered, key=str.lower), "runs_read": RUNS_READ,
            "settle": sorted(settle, key=str.lower),
            "recent": {"since": since, "runs": recent, "floors": floors},
            "running": sum(r["state"] == "running" for j in jobs for r in j["runs"][:1]),
        }  # fmt: skip

    def run_as(self, job_id: int) -> str | None:
        """Return who the job runs as (``""`` when the answer has none), or ``None`` for a job outside the bundle.

        One ``jobs.get``: the list answer does not carry it.
        """
        job = self.workspace.jobs.get(job_id=job_id)
        return str(getattr(job, "run_as_user_name", "") or "") if self._mine(job) else None

    def command_run_now(self, job_id: int) -> str:
        """Return the CLI command equivalent to :meth:`run_now`."""
        return f"databricks jobs run-now {job_id} --profile {self.profile}"

    def command_repair(self, run_id: object) -> str:
        """Return the CLI command equivalent to :meth:`repair`."""
        return f"databricks jobs repair-run {run_id} --rerun-all-failed-tasks --profile {self.profile}"

    def run_now(self, job_id: int) -> dict[str, Any]:
        """Start the job now (no waiting for the run) and return its run id with the equivalent command."""
        started = self.workspace.jobs.run_now(job_id=job_id)
        return {"job_id": job_id, "run_id": getattr(started, "run_id", None), "command": self.command_run_now(job_id)}

    def repair(self, run_id: int) -> dict[str, Any]:
        """Re-run the failed tasks of a run (no waiting) and return the repair id with the equivalent command."""
        started = self.workspace.jobs.repair_run(run_id=run_id, rerun_all_failed_tasks=True)
        return {
            "run_id": run_id, "repair_id": getattr(started, "repair_id", None), "command": self.command_repair(run_id),
        }  # fmt: skip


__all__ = [
    "ARRAY_CAP",
    "FAILURE_WINDOW",
    "JOB_CAP",
    "QUEUE_WAIT",
    "RUNS_PER_JOB",
    "RUNS_PER_PAGE",
    "RUNS_READ",
    "JobsSource",
    "Quartz",
    "bundle_name",
    "job_link",
    "job_shape",
    "next_fire",
    "run_state",
]
