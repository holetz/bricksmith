"""The ``runs`` panel: the project's run history, the current run's progress and its plan-versus-actual timeline.

Runs come from two local sources, neither of which needs a workspace: the run log
(:mod:`bricksmith.ops.runlog`, ``<project>/.bricksmith/runlog/events.jsonl``) and the neutral execution traces any other
executor writes (:mod:`bricksmith.ops.trace`, ``<project>/.bricksmith/traces/*.json``). A run-log run becomes a trace
with each task's expected duration taken from the last earlier run where it succeeded. A trace file that does not
validate is listed as a problem and a line of the log that is not an event is counted, never fatal.

The log does not hold the plan's edges. A run-log run has a critical path and planned starts only when a plan built from
the project's files has the run's fingerprint (:mod:`bricksmith.portal.runplan`); otherwise both are ``None`` and the
read says why. Only the ``plan`` read builds that plan, once per run; every other read uses what it found.

The summary is ``attention`` while a task is stuck (running past twice its expected duration, at least an hour) or a
run ended in failure in the last 24 hours — each one an inbox item — ``running`` while the latest run runs, ``unknown``
when a file or a line could not be read (one inbox item says so), else ``ok``. A project with no logged run and no trace
file has *no run yet*: the panel is ``unset``, so it does not count in the state of the whole.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.app.guards import Refused
from bricksmith.errors import ValidationError
from bricksmith.ops.runlog import ABANDONED, DEFAULT_PATH, FAILED, RUNNING, RunLog, RunRecord, TaskRecord, read_runs
from bricksmith.ops.trace import SKIPPED, Trace, critical_path, load_trace, progress, remaining_path
from bricksmith.portal.panel import NOT_READ, InboxItem, Panel, Partial, Summary
from bricksmith.portal.runplan import MATCHED, UNLOOKED, UNREAD, Plans, RunPlan

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from bricksmith.portal.panel import PortalContext, Read

TRACES = Path(".bricksmith") / "traces"
#: Where the runner keeps the plan a queued run opened with (``runner.fingerprint``, which loads only for a look).
RECORDS = ".bricksmith/fingerprints"
#: How many runs the history keeps from the run log, besides the older ones that failed in the last 24 hours.
HISTORY = 30
#: A running task is stuck past this many times its expected duration, and never before :data:`STUCK_FLOOR`.
STUCK_FACTOR = 2.0
STUCK_FLOOR = timedelta(hours=1)
RECENT = timedelta(hours=24)
#: How far back the runs kept for Home go: the longest day of a time zone, the one that ends summer time.
DAY = timedelta(hours=25)
#: The state of a task on the lane of a worker that lost it to another one.
TAKEN_OVER = "taken-over"
#: The state of an attempt with no end in the log, on the lane of the worker that then started the task afresh.
CLAIMED_AGAIN = "claimed-again"
#: The state of a task that a run which ended left with no end in the log.
NO_END = "no-end"
#: The plan of a trace file: the edges it holds.
OWN = RunPlan(MATCHED)


@dataclass(frozen=True)
class Entry:
    """One run of the history, from the run log or a trace file."""

    trace: Trace
    origin: str
    record: RunRecord | None = None
    #: What is known of the plan; a trace file carries its own.
    plan: RunPlan = OWN

    @property
    def unlogged(self) -> int:
        """How many tasks a running run announced and has not logged, and nothing names yet."""
        if self.record is None or self.record.state != RUNNING:
            return 0
        return max(0, (self.record.planned_tasks or 0) - len(self.trace.tasks))

    def progress(self) -> dict[str, int]:
        """Count the run's tasks by state; the ones it announced and has not logged are pending."""
        count = progress(self.trace)
        return {**count, "total": count["total"] + self.unlogged, "pending": count["pending"] + self.unlogged}

    @property
    def started(self) -> str:
        """When the run started (ISO 8601, may be empty)."""
        return self.trace.started

    @property
    def ended(self) -> str:
        """When the run ended, as far as it is recorded; else when it started."""
        if self.record is not None:
            return self.record.finished or self.started
        origin = _instant(self.started)
        last = max((t.actual_end for t in self.trace.tasks if t.actual_end is not None), default=None)
        return self.started if origin is None or last is None else (origin + timedelta(seconds=last)).isoformat()

    def state(self) -> str:
        """Return the run's state: the trace's own, else derived from its tasks."""
        if self.trace.state:
            return self.trace.state
        count = self.progress()
        if count["running"] or count["pending"]:
            return "running"
        return "failed" if count["failed"] or count["blocked"] else "succeeded"


def _instant(when: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(when) if when else None
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment is not None and moment.tzinfo is None else moment


def _utc(when: str) -> datetime | None:
    """Return the instant in UTC; ``None`` too for one that falls outside the calendar there (year 0 or 10000)."""
    moment = _instant(when)
    try:
        return None if moment is None else moment.astimezone(UTC)
    except OverflowError:
        return None


def _seconds(moment: datetime | None) -> str:
    return "" if moment is None else moment.isoformat(timespec="seconds")


def _expected(record: RunRecord, earlier: list[RunRecord]) -> dict[str, float]:
    """Each task's seconds in the latest earlier run where it succeeded."""
    found: dict[str, float] = {}
    for old in earlier:
        for tid, task in old.tasks.items():
            if tid in record.tasks and tid not in found and task.state == "succeeded" and task.seconds is not None:
                found[tid] = float(task.seconds)
    return found


def _with_plan(record: RunRecord, plan: RunPlan) -> tuple[RunRecord, RunPlan]:
    """Return the record with the planned tasks it has not logged, and what is then known of its plan.

    A running run logs a task when it starts, and an abandoned one never logs the rest. Any other run logs every task
    when it ends, so one that is missing is a line that was lost, and the path through it is not known.
    """
    missing = [tid for tid in plan.edges if tid not in record.tasks]
    if not missing:
        return record, plan
    if record.state not in (RUNNING, ABANDONED):
        return record, RunPlan(UNREAD, f"the run log holds nothing about {len(missing)} of the tasks this run planned")
    state = "pending" if record.state == RUNNING else "not-run"
    # a log that may miss lines cannot say that a task it does not name never started
    named = {
        tid: TaskRecord(tid, SKIPPED if tid in plan.skips else state, at_least=record.incomplete) for tid in missing
    }
    return replace(record, tasks={**record.tasks, **named}), plan


def _ran(entry: Entry) -> str:
    """Say in the screen's words how many tasks ran (succeeded or failed), then the failed and the blocked ones."""
    count = entry.progress()
    ran = sum(t.state in ("succeeded", "failed") for t in entry.trace.tasks)
    rest = "".join(f" · {count[state]} {state}" for state in ("failed", "blocked") if count[state])
    return f"{ran} of {count['total']} tasks ran{rest}"


def _lanes(entry: Entry, elapsed: float | None) -> dict[str, Any]:
    """Return one lane per process that ran a task: its class, its tasks in order and its idle seconds between them.

    Tasks that overlap on one process sit on different ``track``s of its lane. A task another process took over ends
    where that one started it (``taken-over``: when the first one stopped is not recorded), an attempt with no end ends
    where the same process started the task afresh (``claimed-again``), and one that an ended run left without an end
    goes to the end of the run (``no-end``). ``unplaced`` counts the tasks that started with no process in the log, and
    ``untimed`` the ones that name it and have a time nobody can read.
    """
    record, origin = entry.record, _instant(entry.started)
    if record is None:
        return {"rows": [], "unplaced": 0, "untimed": 0}
    held: dict[str, list[dict[str, Any]]] = {}
    unplaced = sum(bool(t.started or t.attempts) and not t.stints for t in record.tasks.values())
    untimed: set[str] = set()
    for task in record.tasks.values():
        starts = [_since(origin, stint.started) for stint in task.stints]
        for n, (stint, start) in enumerate(zip(task.stints, starts, strict=True)):
            last = n == len(starts) - 1
            end = _since(origin, stint.finished) if stint.finished else elapsed if last else starts[n + 1]
            if start is None or end is None:
                untimed.add(task.task_id)
                continue
            open_state = task.state if entry.state() == RUNNING else NO_END
            again = CLAIMED_AGAIN if not last and task.stints[n + 1].process == stint.process else TAKEN_OVER
            state = stint.state or (open_state if last else again)
            held.setdefault(stint.process, []).append(
                {"id": task.task_id, "state": state, "start": start, "end": max(start, end)}
            )
    rows = [_lane(process, tasks, record.worker_classes(process)) for process, tasks in held.items()]
    rows.sort(key=lambda r: (r["tasks"][0]["start"], r["process"]))
    return {"rows": rows, "unplaced": unplaced, "untimed": len(untimed)}


def _ran_on(record: RunRecord) -> dict[str, list[str]]:
    """Return per task the classes recorded for the processes that held it, where the log has any."""
    found = {
        tid: sorted({c for stint in task.stints for c in record.worker_classes(stint.process)})
        for tid, task in record.tasks.items()
    }
    return {tid: classes for tid, classes in found.items() if classes}


def _since(origin: datetime | None, when: str) -> float | None:
    moment = _instant(when)
    return None if origin is None or moment is None else max(0.0, (moment - origin).total_seconds())


def _lane(process: str, tasks: list[dict[str, Any]], classes: list[str]) -> dict[str, Any]:
    """Return one process's lane: its tasks by start, each on the first track that is free, and the gaps between."""
    tasks = sorted(tasks, key=lambda t: (t["start"], t["end"]))
    tracks: list[float] = []
    idle, busy_until = 0.0, tasks[0]["start"]
    for task in tasks:
        free = next((n for n, until in enumerate(tracks) if until <= task["start"]), len(tracks))
        tracks[free : free + 1] = [task["end"]]
        task["track"] = free
        idle += max(0.0, task["start"] - busy_until)
        busy_until = max(busy_until, task["end"])
    return {
        "process": process, "worker_class": ", ".join(classes), "tracks": len(tracks), "idle": idle, "tasks": tasks,
    }  # fmt: skip


def _unread(problems: list[dict[str, str]], skipped: int) -> str:
    """Say how many trace files and log lines could not be read, or return an empty string."""
    parts = [(len(problems), "trace file"), (skipped, "run log line")]
    said = " and ".join(f"{n} {what}{'s' if n != 1 else ''}" for n, what in parts if n)
    return f"{said} could not be read" if said else ""


def _run_log(project: Path) -> RunLog:
    """Return the project's run log; one that is there and cannot be opened is said, never read as "no run"."""
    from bricksmith.portal.registry import Unavailable  # noqa: PLC0415 - the registry imports the panels

    try:
        return read_runs(project / DEFAULT_PATH)
    except OSError as error:  # its text holds the path
        msg = f"the run log could not be read ({type(error).__name__})"
        raise Unavailable(msg) from None


class Runs(Panel):
    """The run history from the run log and the trace files."""

    id = "runs"
    title = "Runs"
    section = "engineering"
    order = 40
    icon = "queue"
    screen = Path(__file__).parent.parent / "static" / "screens" / "runs.js"
    source = f"{DEFAULT_PATH.as_posix()}, {TRACES.as_posix()}/*.json and {RECORDS}/*.json"
    cli = "bricksmith portal panels --panel runs --project {project}"

    def __init__(self, now: Callable[[], datetime] | None = None) -> None:
        """Keep the clock (tests pin it)."""
        self._now = now or (lambda: datetime.now(UTC))
        self.plans = Plans()

    def history(self, project: Path) -> tuple[list[Entry], list[dict[str, str]], int]:
        """Return the runs, most recent first, the trace files that did not validate and how many log lines did not.

        The log gives its newest :data:`HISTORY` runs and every older one that failed in the last 24 hours.
        """
        entries, problems, log = self._history(project)
        return entries, problems, log.skipped

    def _history(self, project: Path) -> tuple[list[Entry], list[dict[str, str]], RunLog]:
        """Return the entries and the problems of :meth:`history` with the whole run log behind them."""
        log = _run_log(project)
        records = log.runs
        entries = [
            self._logged(project, r, records[n + 1 :])
            for n, r in enumerate(records)
            if n < HISTORY or (r.state == FAILED and self._recent(r.finished or r.started))
        ]
        problems: list[dict[str, str]] = []
        try:
            files = sorted(f for f in (project / TRACES).iterdir() if f.suffix == ".json")
        except (FileNotFoundError, NotADirectoryError):
            files = []
        except OSError as error:
            files = []
            problems.append(
                {"file": TRACES.as_posix(), "error": f"the folder could not be listed ({type(error).__name__})"}
            )
        for file in files:
            try:
                entries.append(Entry(load_trace(file), f"trace {file.name}"))
            except ValidationError:  # its text quotes the file or the path
                problems.append({"file": file.name, "error": "it could not be read as a trace"})
        entries.sort(key=lambda e: _instant(e.started) or datetime.min.replace(tzinfo=UTC), reverse=True)
        return entries, problems, log

    def _read(self, ctx: PortalContext) -> tuple[list[Entry], list[dict[str, str]], int]:
        """Return :meth:`history` and keep the day's runs for Home."""
        found: list[Any] = []

        def read() -> dict[str, Any]:
            found.extend(self._history(ctx.project))
            return self._day(*found)

        ctx.answers.run(self.id, ctx.identity, read)
        entries, problems, log = found
        return entries, problems, log.skipped

    def _day(self, entries: list[Entry], problems: list[dict[str, str]], log: RunLog) -> dict[str, Any]:
        """Return every run of the last :data:`DAY`, from the whole log, and what of the sources was not read.

        ``late`` says that the log does not hold the run's start, so ``started`` is its first line. ``untimed`` counts
        the runs whose start or end is a time nobody can read.
        """
        rows = [
            {
                "run_id": r.run_id, "state": r.state, "started": r.started, "ended": r.finished, "late": bool(r.late),
            }
            for r in log.runs
        ]  # fmt: skip
        rows += [
            {
                "run_id": e.trace.run_id, "state": e.state(), "started": e.started,
                "ended": "" if e.state() == RUNNING or e.ended == e.started else e.ended, "late": False,
            }
            for e in entries if e.record is None
        ]  # fmt: skip
        since = self._now() - DAY
        runs, untimed = [], 0
        for row in rows:
            started, ended = _utc(row["started"]), _utc(row["ended"])
            untimed += started is None or (ended is None and bool(row["ended"]))
            if row["state"] == RUNNING or max(m for m in (started, ended, since) if m is not None) > since:
                runs.append({**row, "started": _seconds(started), "ended": _seconds(ended)})
        return {"runs": runs, "untimed": untimed, "unread": _unread(problems, log.skipped)}

    def _logged(self, project: Path, record: RunRecord, earlier: list[RunRecord]) -> Entry:
        """Return one run of the log with the plan looked up for it before, if any."""
        whole, plan = _with_plan(record, self.plans.peek(project, record))
        trace = Trace.from_run(whole, _expected(whole, earlier), plan.edges if plan.known else None)
        return Entry(trace, "run log", whole, plan)

    def stuck(self, entry: Entry) -> list[dict[str, Any]]:
        """Return the running tasks of a running run that overran (twice the expected duration, at least an hour)."""
        origin = _instant(entry.started)
        if origin is None or entry.state() != "running":
            return []
        elapsed = (self._now() - origin).total_seconds()
        found = []
        for task in entry.trace.tasks:
            if task.state != "running" or task.actual_start is None:
                continue
            running = elapsed - task.actual_start
            limit = max(task.planned_seconds * STUCK_FACTOR, STUCK_FLOOR.total_seconds())
            if running > limit:
                found.append({"run_id": entry.trace.run_id, "task_id": task.id, "running_seconds": round(running),
                              "expected_seconds": task.planned_seconds})  # fmt: skip
        return found

    def _elapsed(self, entry: Entry, origin: datetime | None) -> float | None:
        """Return seconds since the start of a running run, or the duration of a finished one."""
        if origin is None:
            return None
        if entry.state() == "running":
            return max(0.0, (self._now() - origin).total_seconds())
        finished = _instant(entry.record.finished) if entry.record else None
        if finished is not None:
            return max(0.0, (finished - origin).total_seconds())
        return max((t.actual_end for t in entry.trace.tasks if t.actual_end is not None), default=None)

    def _recent(self, when: str) -> bool:
        """Tell whether ``when`` is in the last 24 hours; a time nobody can read may be."""
        since = self._now() - RECENT
        return (_instant(when) or since) >= since

    def _recent_failures(self, entries: list[Entry]) -> list[Entry]:
        return [e for e in entries if e.state() == FAILED and self._recent(e.ended)]

    def summary(self, ctx: PortalContext) -> Summary:
        """``attention`` for stuck tasks or recent failures, ``running`` while the latest run runs, else ``ok``.

        With no run and everything read it is ``unset``: there is nothing of this project to judge yet.
        """
        entries, problems, skipped = self._read(ctx)
        unread = _unread(problems, skipped)
        waiting = sum(item.kind != NOT_READ for item in self._items(entries, unread))
        if not entries and not unread:
            return Summary("unknown", text="no run yet", source=self.source, unset=True)
        if not entries:
            return Summary("unknown", waiting, f"no run could be read: {unread}", self.source, partial=True)
        latest = entries[0]
        line = f"latest {latest.trace.run_id}: {latest.state()} · {_ran(latest)}"
        line += f" · {unread}" if unread else ""
        if waiting:
            return Summary("attention", waiting, line, self.source, partial=bool(unread))
        if latest.state() == "running":
            return Summary("running", waiting, line, self.source, partial=bool(unread))
        return Summary("unknown" if unread else "ok", waiting, line, self.source, partial=bool(unread))

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        """Return the runs that failed in the last 24 hours, the stuck tasks and one item for what was not read."""
        entries, problems, skipped = self._read(ctx)
        return self._items(entries, _unread(problems, skipped))

    def _items(self, entries: list[Entry], unread: str) -> list[InboxItem]:
        items = [
            InboxItem(
                "runs",
                f"run-{e.trace.run_id}",
                f"Run {e.trace.run_id} failed",
                "attention",
                f"#/runs/{e.trace.run_id}",
                e.ended,
                "failed-run",
            )
            for e in self._recent_failures(entries)
        ]
        for entry in entries:
            items.extend(
                InboxItem(
                    "runs",
                    f"stuck-{s['run_id']}-{s['task_id']}",
                    f"Task {s['task_id']} is stuck",
                    "attention",
                    f"#/runs/{s['run_id']}",
                    entry.started,
                    "stuck-task",
                )
                for s in self.stuck(entry)
            )
        if unread:
            items.append(InboxItem("runs", "unread-runs", f"Runs: {unread}", "unknown", "#/runs", "", NOT_READ))
        return items

    def reads(self) -> Mapping[str, Read]:
        """Return ``runs`` (the history), ``run`` (one run whole) and ``plan`` (look for the plan a run had)."""
        return {"runs": self.read_runs, "run": self.read_run, "plan": self.read_plan}

    def read_runs(self, ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the history, newest first, the trace files that did not validate and the log lines ``skipped``."""
        entries, problems, skipped = self._read(ctx)
        return {
            "runs": [
                {
                    "run_id": e.trace.run_id,
                    "origin": e.origin,
                    "state": e.state(),
                    "started": e.started,
                    "progress": e.progress(),
                }
                for e in entries
            ],
            "problems": problems,
            "skipped": skipped,
        }

    def _chosen(self, ctx: PortalContext, query: Mapping[str, str]) -> Entry:
        """Return the run ``?run_id=`` names (default: the latest); refuse one that is not recorded."""
        entries, _, _ = self.history(ctx.project)
        wanted = (query.get("run_id") or "").strip()
        entry = next((e for e in entries if e.trace.run_id == wanted), None) if wanted else next(iter(entries), None)
        if entry is None:
            raise Refused(404, f"no run {wanted}" if wanted else "no run recorded yet")
        return entry

    def read_plan(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Look for the plan ``?run_id=`` had, building the local one once; return the state and the reason."""
        entry = self._chosen(ctx, query)
        if entry.record is not None and entry.plan.state == UNLOOKED:
            self.plans.look(ctx.project, entry.record)
            entry = self._chosen(ctx, {"run_id": entry.trace.run_id})
        return Partial({"run_id": entry.trace.run_id, **entry.plan.payload()})

    def read_run(self, ctx: PortalContext, query: Mapping[str, str]) -> dict[str, Any]:
        """Return ``?run_id=`` (default: the latest) with its trace, progress, critical path and stuck tasks.

        ``plan`` says whether the run's own plan is known. Unless it is, ``critical_path`` and every ``planned_start``
        are ``None``, ``sizes`` is empty and ``depends_on`` holds only what the log recorded. ``remaining`` is what is
        left of the path of a running run. ``incomplete`` says that the run's log may be missing lines,
        ``attempts_at_least`` names the tasks whose attempts are a floor, and
        ``ran_on`` gives the classes recorded for the workers that held a task (none recorded: the task is absent).
        """
        self.plans.asked(str(ctx.extras.get("press") or ""))
        entry = self._chosen(ctx, query)
        origin = _instant(entry.started)
        record = entry.record
        elapsed = self._elapsed(entry, origin)
        details = {t.task_id: t for t in record.tasks.values()} if record else {}
        trace, known = entry.trace.to_dict(), entry.plan.known
        if not known:
            trace["tasks"] = [{**t, "planned_start": None} for t in trace["tasks"]]
        found = {
            "run_id": entry.trace.run_id, "origin": entry.origin, "state": entry.state(), "started": entry.started,
            "finished": record.finished if record else "",
            "elapsed": elapsed, "lanes": _lanes(entry, elapsed),
            "progress": entry.progress(), "unlogged": entry.unlogged, "plan": entry.plan.payload(),
            "critical_path": critical_path(entry.trace) if known else None,
            "remaining": remaining_path(entry.trace, elapsed).to_dict()
            if known and elapsed is not None and entry.state() == RUNNING else None,
            "sizes": {tid: dict(size) for tid, size in entry.plan.sizes.items()},
            "stuck": self.stuck(entry), "trace": trace,
            "blocks": {tid: list(t.blocks) for tid, t in details.items() if t.blocks},
            "incomplete": bool(record and record.incomplete),
            "attempts_at_least": [tid for tid, t in details.items() if t.at_least],
            "ran_on": _ran_on(record) if record else {},
        }  # fmt: skip
        return Partial(found) if entry.plan.state == UNLOOKED else found


PANEL = Runs()
