---
type: how-to
title: "Jobs and runs in the portal"
description: "How to keep a durable run log, write a neutral execution trace from any executor, and read the portal's Jobs and Runs screens: who runs a job and what it is made of, and the workers, the plan-versus-actual timeline and the critical path of a run."
resource: "src/bricksmith/ops/runlog.py, src/bricksmith/ops/trace.py, src/bricksmith/portal/jobsource.py, src/bricksmith/portal/panels/jobs.py, src/bricksmith/portal/panels/runs.py, src/bricksmith/portal/runplan.py"
timestamp: "2026-12-26T02:30:00-03:00"
audience: both
authority: current
---

# Jobs and runs in the portal

Two portal panels, both in the **engineering** section, answer "what ran, what failed, what is blocked, and how did
the run compare with the plan":

- **Jobs** lists the bundle's Databricks jobs and their recent runs through the Jobs API.
- **Runs** reads the project's local run history: the run log and any execution trace files. It needs no workspace.

Both follow the [project portal](portal.md) contract: every screen shows its data source and the equivalent command,
and every state is a word with a symbol, so colour never carries status alone.

## Keep a run log

`RunLogSink` is an event sink: pass it to the runner and every run event is appended, one JSON line each, to
`<project>/.bricksmith/runlog/events.jsonl`.

```python
from bricksmith.ops.runlog import RunLogSink, read_runs
from bricksmith.runner.execute import run_plan

sink = RunLogSink.for_project(project_root)
report = run_plan(plan, project_root=project_root, execution=context, table_io=io, events=sink)

for run in read_runs(sink.path, limit=10).runs:  # most recent first
    print(run.run_id, run.state, run.counts())
    for task in run.failures:
        print("  failed:", task.task_id, task.error["message"], "blocked:", task.blocks)
```

Each line is the event exactly as [operations](operations.md) emits it (already redacted), so the store is readable by
hand and any `JsonLinesSink` output can be read with `parse_runs`. A run with no `run_finished` reads as `running`; a
line that is not an event is skipped and counted (`RunLog.skipped`). `blocks` is the set of descendants a failure
blocked, closed transitively from each task's `blocked_by`. A store that is not there holds no run; one that is there
and cannot be opened raises its `OSError`.

A queue worker logs the end of every task: the tasks it ran, and the ones the queue ended without running them (see
[queue events](running.md#what-a-queue-worker-logs)). A launcher numbers its `launcher_cycle` events from 1 in the
`cycle` field, so a run whose first cycle is above 1 lost its start: `late` and `incomplete` are true. The event
version is still 1: a reader that does not know the field ignores it, and a log with no numbers says nothing of its
start.

To keep a copy in a Delta table as well, give the sink a mirror. Any object with `run(statement, params)` works (the
monitoring `SqlRunner` fits); values travel as named parameters only, and the table name must be three plain
identifiers. Creating the table is yours:

```python
from bricksmith.ops.runlog import DeltaEvents, RunLogSink

sink = RunLogSink.for_project(project_root, delta=DeltaEvents(sql_runner, "main.ops.run_events"))
# columns: run_id, time, kind, task_id, state, attempt, seconds, payload (the JSON line)
```

A failing sink never fails a run: the runner counts sink errors and carries on. The store only grows; rotate the file
when it gets large (the Runs screen lists the 30 most recent runs and any older one that failed in the last 24 hours).

## Write an execution trace from another executor

A project's own queue, a Databricks job or any script can feed the timeline by writing one JSON file per run under
`<project>/.bricksmith/traces/`:

```json
{
  "run_id": "nightly-2026-03-04",
  "source": "project queue",
  "started": "2026-03-04T02:00:00+00:00",
  "state": "running",
  "tasks": [
    {"id": "extract", "lane": "ingest", "depends_on": [], "planned_start": 0, "planned_seconds": 600,
     "actual_start": 5, "actual_end": 640, "state": "succeeded", "attempts": 1, "error": ""},
    {"id": "score", "lane": "model", "depends_on": ["extract"], "planned_start": 600, "planned_seconds": 900,
     "actual_start": 650, "actual_end": null, "state": "running", "attempts": 1, "error": ""}
  ]
}
```

Offsets are seconds from `started`, so lanes from different clocks line up; `actual_start`/`actual_end` are `null`
until they happen. A task may say where its planned duration comes from in `planned_from` (`history`, `run`, `file`,
`default` or `skip`); without it, a duration the file gives is `file` and a missing one is `default`. States are `pending`, `running`, `succeeded`, `failed`, `blocked`, `skipped` and `not-run`.
`bricksmith.ops.trace` validates a file (`load_trace`), derives a trace from a run-log run (`Trace.from_run`, with the
planned start of each task scheduled from its dependencies and expected durations), and answers `critical_path` (the
longest planned chain), `remaining_path` (what is left of it for a running run) and `progress` (done, total, failed, blocked, running, pending). A trace file that does not
validate is listed on the Runs screen with the reason; it never breaks the screen.

## The Runs screen

`#/runs` shows the latest run, `#/runs/<run_id>` a chosen one:

- **Head**: the run id, its state, the tasks that ran (succeeded or failed) of the total with the others by
  state, the elapsed time, origin and start, and the run picker.
- **Figures**: the number of tasks in each state. Stuck tasks are called out below them.
- **Workers** (*By worker*): one lane per process that ran a task, with the class its queue worker declared, its tasks on
  a time axis and its idle time, which is the gaps between its first and its last task. A lane reads *class not recorded*
  when no worker event names its process. A task that another worker took over is on both lanes: the first part is an
  outline that ends where the second one starts, because the log does not say when the first worker stopped. An attempt
  with no end in the log, which the same worker then started again, is an outline up to the new start. A task that the
  queue gave up, because its worker was lost, is an outline up to that moment, and its actual duration is *at most* the
  time until then. A task
  that an ended run left with no end in the log is an outline up to the end of the run. Idle time is then *at least*,
  and it is *at most* when some task has no worker in the log, or a time there that cannot be read; the card counts each
  of the two. The view is there when the log names the process of a task; without one, and for a trace file, the card
  says why and shows the plan.
- **Plan versus actual** (*Against the plan*): one row per task; the planned interval is drawn as a dashed outline and the
  actual one as a filled bar. Tasks on the critical path are marked `◆` on the axis and in the table. The legend names the
  state of each colour.
- **Tasks**: a table filtered by state and by task id or lane, with attempts, actual and planned duration and the start
  against the plan. When the run's plan is known it also has the worker class and the weight each task declares; that
  column is not shown in a window of 1100 px or less. For a running run its head says what is left of the critical path.
  The chosen task's side detail has where its planned duration comes from, its weight and worker class, the class of the
  worker that ran it, what it depends on and what it releases (both from the plan's edges), what its failure stopped when
  the log says so, and its error. The class of the worker is *not known* when no worker that held the task recorded one,
  and when the log may be incomplete and holds no start of the task; a complete log shows *—* for a task that never
  started. What a failure stopped starts with *at least* when the log may be incomplete.
  Without the plan, *depends on* and *releases* say *at least* what the log shows a failure left behind, or *not known*.
- **Attempts** are the starts the log holds for the task, over every claim of it. They are *at least* that many when the
  log starts late, holds a line nobody could read, or has an attempt number with no start for it. When
  such a log holds none, the attempts and the actual start are a dash with *the log may be missing lines*. A dash alone
  under the actual start is a task that never started.
- **The time axis** has one decimal in a run shorter than six seconds, so that no two labels read the same.

### Where the critical path comes from

The run log does not hold the dependencies of a run, only the fingerprint of its plan, on every event. The screen first
reads the plan the run opened with from its saved record, `.bricksmith/fingerprints/<run_id>.json`, which a queue writes
when it is opened with a [fingerprint recorder](running.md#input-fingerprints-and-the-minimal-rerun). It holds the run of a part of the project as it was. Without
a usable record the screen builds the plan again from the project's files, for the process's target, for no target and
for each target of `bricksmith.toml`, on the day the run started. It uses the dependencies of either only when the
fingerprint is the same as the run's. Then the path is written above the timeline, and the detail shows planned starts,
weights and classes. In any other case the path and the planned starts are *not known*, with the reason: what is wrong
with the record (none saved, unreadable with the type of the error, of another version, of another plan) and why the rebuild did not serve (the
tasks or the settings changed since, the run was of a part of the project, or the project cannot be read), or that the
log holds no fingerprint or more than one, or lost a task of the plan. A trace file carries its own dependencies, so its
path is always known.

The plan is built once per run, by a read of its own when a person opens the run. It takes about 2.4 ms per task for each
target tried, measured once on a shared machine. The periodic refresh, Home and the notifications never build it: when a
refresh brings a new latest run whose plan was not found before, or when the read of the plan failed, the screen says so
and waits. **Read again** looks for the plan of that run, and once more for a plan that did not match.

What is left of the path counts nothing for a finished task, the plan less the time so far for a running one and the whole
plan for a pending one. It is *at least* while a task runs past its plan, it leaves out the tasks behind a failure and
counts them, and it says how many of its tasks use the default of one minute.

For a run-log run, each task's planned duration is the one it took in the last earlier run where it succeeded; with no
such run, the one it took in this run; with neither, one minute. A task the plan skips takes none. A trace file gives its
own, or one minute when it gives none.

The summary is `attention` while a run ended in failure in the last 24 hours, however many runs came after it, or a task
is **stuck** — running for more than twice its expected duration and at least an hour — and each of those is an inbox
item; `running` while the latest run runs; `unknown` when a trace file or a line of the log could not be read, which is
one inbox item; `ok` otherwise. A run log that is there and cannot be opened makes the panel `unknown`, with *the run
log could not be read* and the type of the error. A project with no logged run and no trace file has *no run yet*, and the panel does not
count in the state of the tray, the bell or Home. Its text counts the latest run as the screen does: the tasks that
ran (succeeded or failed) of the total, then the failed and the blocked ones when there are any. The equivalent command is
`bricksmith portal panels --panel runs --project <dir>`.

## The Jobs screen

The Jobs panel needs the `portal` extra and one explicit profile (`[portal] profile` in `bricksmith.toml`, or
`--profile`); without either it is `unknown` and says why. A job belongs to the bundle when its deployment metadata
path holds `/.bundle/<name>/`, the name read from `bundle.name` in `databricks.yml`; without a bundle name the screen
lists every job the profile sees, at most 50, and says so.

One table lists each job's last run, its five most recent runs as bars (height is the duration; a run with none is a ring), the last duration and
the **next run**, computed from the Quartz cron expression (seconds, minutes, hours, day of month, month and day of week
with `*`, `?`, lists, ranges and steps; an expression using `L`, `W` or `#` is reported as not evaluated rather than
shown with a wrong time; a paused schedule has no next run). Chips filter it: all, failed in the last 24 hours,
running, scheduled, paused. The chosen job's side detail has the schedule with its time zone, the equivalent command and
its recent runs; a run that failed in the last 24 hours shows its message, the repair command and **Diagnose**, and each
such failure is an inbox item.

`#/jobs/<job_id>` opens one job: a failure's notice, a job on Home and a job found by the search lead there, and picking a
row writes it. An address whose id is not in the list says so and selects no job. A filter that leaves the named job out
drops the id from the address.

A job with no run listed says *No run in the period the platform keeps*: Databricks removes
a run after 60 days, so an empty list does not prove that the job never ran.

### What "failed in the last 24 hours" covers

A failure counts by when the run **ended**. The runs API lists runs by start, 25 per call, so each job is read newest first
until its runs prove that nothing older ended inside the window. For most jobs that is one call. A job that starts runs
more often is read on, up to 100 runs. A job whose `max_concurrent_runs` is above one never gives that proof, so it is
read to the end of its list or to the 100 runs.

A **timeout** on the job settles what the 100 runs do not: the job counts as read whole when the oldest run read, among
those with a start time, started longer ago than the 24 hours plus the job's `timeout_seconds`, plus 48 hours for the
time a run can wait in the queue
([queued for up to 48 hours](https://docs.databricks.com/aws/en/jobs/advanced)). Only `queue.enabled: false` leaves the
48 hours out. A timeout of `0` or none settles nothing; where one short enough would, the screen names the job. The
timeout is the one the job has now: a run started under a longer one is not accounted for.

When the window is not covered, or when only the first 50 jobs are listed, the screen names the reason, counts are written
*at least* and a count of none is left out. The panel is then `unknown` unless a failure was read or a job is running, with
one inbox item. To cover more, set `bundle.name` so that only the project's jobs are read.

A repair changes the end of a run and not its start. A run repaired after it left the runs that are read is not seen: an
older run repaired later is not covered, and the summary of no failure says so.

Each job carries its equivalent command, for example:

```bash
databricks jobs run-now 123 --profile my-profile
databricks jobs repair-run 456 --rerun-all-failed-tasks --profile my-profile
```

When the portal offers **Run now** and **Repair** buttons (role `operator`, never in a read-only portal), each asks for
confirmation showing the exact command above before it starts anything, and the run starts without the portal
waiting for it.

### What a job is and what it spends

The list shows each job's number of tasks and its compute; the chosen job adds who it runs as, who created it, its
parameters with their defaults and its DBU of the last 30 days.

- **Tasks and compute** come from the list call, which carries the first 100 tasks: past them the count reads *at least
  100*. Compute is what the tasks name: `serverless`, `job cluster`, `existing cluster` or `mixed`. A task on a SQL
  warehouse or a pipeline, or with no compute of its own, names none and is counted apart.
- **Run as** takes a `jobs.get` of the opened job, asked when it is opened and on *Read again*. The list itself asks for
  no job one by one, so a job over 100 tasks or one you may not read in full does not add requests or break the list.
- **DBU** is read from the answer the Costs panel keeps, with the time it was read. Opening Jobs starts no billing
  statement. Every job that read covered shows its own DBU, also one that Costs does not list.
- **A parameter** whose name looks like a secret shows its name only, on the screen and in the panel's answer, and a
  secret recognised inside another default is masked, by the [redaction rule](operations.md) events follow.

## Retries and out-of-memory failures

`--retries N` (see [running](running.md#results)) repeats a failing task, but not every error is worth a repeat. A task
that fails with an out-of-memory error (`MemoryError`, `java.lang.OutOfMemoryError`, a container killed with exit code
137, or an `out of memory` message, also when it is the cause of the raised error) is **not** retried: it would meet the
same limit on the same compute. The task ends `failed` with the reason `out of memory` and the error code
`out_of_memory`; the message names the compute and the attempt, and no `task_retry` event is written. Raise the compute
size or reduce the slice, then replay. Other errors keep the retry policy.

## Stop a run on its cost ceiling

With `max_run_cost` declared under `[ops.budgets]` (see [costs](costs.md#declare-a-run-cost-ceiling)), give
`run apply` (and `run replay --apply` or the deployed entrypoint) the cost per hour of the compute:

```bash
bricksmith run apply --project . --rate 12.5
```

The run's cost is measured as elapsed time times the rate. Once it exceeds the ceiling no task starts: the tasks still
pending end `not-run` with the reason `cost ceiling of N reached`, a running task is not interrupted, and the command
exits with the run-failed code. Without `--rate` the ceiling has nothing to measure against: the run goes on and stderr
says `max_run_cost N declared but not enforced`. A rate that is not positive is a usage error.
