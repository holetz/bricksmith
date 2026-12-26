---
type: how-to
title: "Planning, running and replaying tasks"
description: "How to plan, run and replay tasks from a readable execution plan."
resource: "src/bricksmith/plan/**, src/bricksmith/runner/**"
timestamp: "2026-12-26T02:30:00-03:00"
audience: both
authority: current
---

# Planning, running and replaying tasks

Every run starts from a plan you can read before anything executes.

```bash
bricksmith run plan --task main.sales.order_totals --out plan.json     # executes nothing
bricksmith run apply --plan plan.json --dry-run                          # validate, list effects
bricksmith run apply --plan plan.json \
    --authorize main.sales.clean_orders:write --authorize main.sales.order_totals:merge
bricksmith run replay --plan plan.json --report-in report.json --apply  # only the undone work
```

Add `--json` for stable machine output. `--task` accepts ids or patterns, `--include`/`--exclude`
filter, `--no-upstream`/`--downstream` change the closure, `--include-static` recomputes static
tasks and `--partial` accepts an incomplete closure as warnings.

## What a plan says

Each task is `run` or `skip` with a reason (`disabled`, static output, done in a previous run), in
deterministic order, with its read bindings and its targets: physical object, declared operations and
whether it is protected. A [table base](writes.md) implies its operation; a plain `Task` declares
`operations = (...)`, and `protected = True` protects its outputs. A plan with errors (unknown root, missing or
disabled upstream, invalid graph) is shown but never starts.

## Reading what this target has not built

A dev run often reads an upstream table it has not built itself. When the active target declares
`read_fallback` ([physical names per target](bundles-and-jobs.md#physical-names-per-target)), `run plan` and
`run apply` (without `--plan`) check each data read whose producer does not run in the plan. They try the
target's own table first, then each fallback target in order, and bind the read to the first table that exists:

```bash
BRICKSMITH_USER=ana bricksmith run plan --target dev --task core.sales.totals --no-upstream
#   <- core_shared.sales.orders (read from shared)
```

- The plan JSON shows the choice on the read binding (`"level": "shared"`) and in `selection.fallback`. A read
  bound this way satisfies the closure, so no `missing_upstream` error is reported for its producer.
- If no level has the table, the read stays on the target's own name and the plan carries a
  `fallback_unresolved` warning.
- Writes never fall back. Targets always use the active target's names, and a fallback for an output that a task
  of the plan writes is a `fallback_produced` error.
- The check uses the workspace's Unity Catalog `tables.exists` (extra `sdk`) with the explicit context. In
  Python, `resolve_read_fallback(plan, graph, inspector)` takes any `TableInspector`; `StaticInspector`
  checks a fixed set of names offline.
- A reviewed plan keeps the chosen levels, so `run apply --plan` checks nothing again. Changed names for a
  level make the plan stale.

## Processing periods

`--period` sets the reference date of [period tasks](writes.md#processing-periods) on `run plan`, `run apply`
and the deployed entrypoint; tasks without `period` ignore it.

```bash
bricksmith run apply --task demo.ml.plan_spend_monthly                            # last completed period per task
bricksmith run apply --task demo.ml.plan_spend_monthly --period 2026-03-15        # month end 2026-03-31
bricksmith run apply --task demo.ml.plan_spend_monthly --period 2026-01-01..2026-03-31
```

- Without `--period` (or with an empty value) the reference is today and each task goes back its own `lag`.
  `--today DATE` replaces today for that run; a deployed job passes `--today {{job.start_time.iso_date}}`, so
  every task of one run resolves the same periods.
- A date is normalised to each task's period end; `lag` is not applied.
- A range `first..last` (both included) runs once per period end of the project's period types in the range,
  oldest first: one plan and one apply per period, stopping at the first run that does not succeed. In each run a
  period task whose period does not end on that date is skipped, and tasks without `period` run every time.

The plan records the reference (`period`, or the `today` it was resolved from), so applying a reviewed plan the
next day still writes the period that was reviewed. Every plan entry, dry-run line and report result shows its
resolved period. A range prints one plan per period (`--json` gives a list); `--out` and `--report` keep one
period at a time, and a reviewed `--plan` already carries its period, so it takes no `--period`.

### Backfill controls

Three options and one command make a long range cheaper and safer to run:

```bash
bricksmith run plan --period 2026-01-01..2026-12-31 --skip-present        # periods that already have rows are skipped
bricksmith run plan --period 2026-01-01..2026-12-31 --skip-present --force  # plan every period anyway
bricksmith run apply --period 2026-01-01..2026-12-31 --batch 4            # three plans of up to four periods
bricksmith run gaps --period 2026-01-01..2026-12-31                       # list the periods with no rows
```

- `--skip-present` reads each period task's table (nothing is written) and plans a period whose slice already has at
  least one row as `skip`, with the reason `period <end> already has rows`. `--force` plans them anyway. The skipped
  periods are recorded in the plan's selection, so a reviewed plan applied later is not stale. The backend must be
  able to inspect tables: the default Spark backend does; a fake without `has_rows` is refused. A reviewed `--plan`
  takes neither option.
- `--batch N` (with a `first..last` range) groups the range's period ends into `ceil(periods / N)` plans of up to `N`
  periods each. Inside a batch plan a period task appears once per period as `<task id>@<period end>` (a batch of one
  keeps the plain id), waits for its previous period so periods run oldest first, and tasks without `period` appear
  once. Plans apply in order and stop at the first that does not succeed; `--report` still keeps one run.
- A task's `period_start` (an ISO date, see [writes](writes.md#processing-periods)) refuses periods that end before it
  with `period_before_start`.
- `run gaps --period FIRST..LAST [--task PATTERN]` lists, per period task and oldest first, the periods ending in the
  range whose slice holds no rows, ignoring periods before `period_start` (`--json` gives `{"gaps": [...]}`). It only
  reads, and exits `0` whether or not it finds gaps.

### Load sheets

`--skip-present` knows only whether a period has rows. A load sheet also asks whether those rows are still current,
what building the rest costs, and whether to build it at all:

```bash
bricksmith run plan --period 2026-01-01..2026-12-31 --sheet --budget 3600 --out sheet.json
bricksmith run apply --sheet sheet.json
```

- `run plan --sheet` lists per task the periods asked, fresh and to build, each period with its reason, then the
  estimate, the ceiling and a verdict (`--json` gives the whole sheet; `--out` saves it). It reads table rows, the
  Delta history of the tables and Git; it writes nothing, and needs the Spark backend of the explicit context.
- A period is **fresh** only when its table has rows for it and the partial ledger does not list it; the newest write
  of that task for that period is in the table's history and covered the whole slice; that write's code revision is a
  clean commit and the task's file has not changed since (`git diff <revision> -- <task file>`); no table the task
  reads changed rows after it; and no upstream task of the same plan is to be built. Anything else is built, with the
  first reason that failed. A period without history is built. Every runner write records its `period` and `slice`
  beside the task, run, plan and revision, in the commit metadata and the `bricksmith.last_write.*` properties.
- Code the task file imports from elsewhere is not diffed; after changing a shared helper, rebuild with a plain plan.
  A sliced write never makes its period fresh.
- The **estimate** is the task's median duration in the run log (`.bricksmith/runlog/events.jsonl`) times the
  periods it builds, summed over the tasks; a task without a measure is listed as `unmeasured`. The **ceiling** is
  the estimate times `--margin` (default `2.0`, at least 60 seconds), capped by `--budget`; with an unmeasured task
  it is the budget alone, and without either there is none.
- The **verdict** is `do-not-run` when nothing is to be built or one period of every task already exceeds the budget;
  `reduce` when an unmeasured task would build more than one period (build one first, to measure it) or the estimate
  exceeds the budget (`fits` says how many periods fit); `run` otherwise.
- `run apply --sheet FILE` runs the saved plans, in which every fresh period is a `skip`, only when the verdict is
  `run` (else it exits `4` with the reason). Each plan is validated against the current graph like a reviewed plan.
  The ceiling bounds the whole sequence: once it has passed no task starts, the pending ones end `not-run` with
  `ceiling of N s reached` and the command fails; a running task is not interrupted. The sheet's `timeout_seconds`
  carries the same ceiling for a job launcher. `--sheet` does not combine with `--plan`, `--period`, `--today`,
  `--skip-present`, `--batch` or `--segment`.

### Submitting a load as a one-off job

A heavy load can run on Databricks instead of the local process: `run submit` turns a saved load sheet into a
one-off job run (Jobs `runs/submit`) against a project already deployed with `bundle apply`.

```bash
bricksmith run submit --sheet sheet.json --target dev --root /Workspace/Users/me/.bundle/demo/dev/files --rate 4
bricksmith run submit --sheet sheet.json --target dev --root /Workspace/Users/me/.bundle/demo/dev/files --apply
```

- It **previews by default**: the run name, the compute, the tasks it builds, the estimate, the ceiling, the cost
  and the request body (`--json`). It changes nothing, and it exits `4` listing what `--apply` would refuse.
- `--compute NAME` picks the compute: `serverless` (default) or a cluster declared under `[bundle.clusters.<name>]`
  (see [Bundles and jobs](bundles-and-jobs.md)). With `--apply` the target's compute policy checks it first
  (`serverless` or `job-cluster:<name>`), and a refused compute submits nothing.
- The sheet's ceiling is the run's `timeout_seconds`. `--apply` refuses a sheet whose verdict is not `run` or that
  has no ceiling: plan the load with measured tasks or a `--budget`.
- `--rate PER_HOUR` is what an hour of the compute costs, in whatever unit the project uses; the preview prints the
  estimate times the rate and the most the ceiling allows. Without it the cost is not priced.
- `--root` is the workspace path the project was deployed to (a bundle's `${workspace.file_path}`). With `--apply`
  the sheet is uploaded there under `.bricksmith/submit/` and the run's one task calls the deployed entrypoint,
  `bricksmith-run --sheet <file>`, which runs the sheet's plans under the ceiling as `run apply --sheet` does.
  `--wheel` names the wheel or requirement that carries bricksmith (default: `[bundle] wheel`); it must be an
  absolute workspace or volume path or a requirement, never a relative path or a glob.
- One run per target: the run is named `bricksmith-submit <target> <digest>`, the digest covering the bundle target
  and the tasks the sheet builds. While a run with that name is active, `--apply` exits `4` as `duplicate_run` and
  uploads nothing.

### The proof ladder before a paid load

A run on paid compute (any environment other than `free`) climbs a ladder first: a **plan proof**, then a
**small-slice proof**, then the load. `run apply` and `run submit --apply` refuse (exit `4`, `proof_ladder_incomplete`)
until both rungs are proved for the same code revision, and the message names the command that records each:

```bash
bricksmith run apply --env corp --target prod --task main.sales.order_totals --dry-run     # plan proof
bricksmith run apply --env corp --target prod --task main.sales.order_totals --slice east   # slice proof
bricksmith run apply --env corp --target prod --task main.sales.order_totals --slice all    # the load
```

- A **plan proof** is a `--dry-run` that validated the selection without error. A **slice proof** is a real run
  with `--slice` narrower than `all` that succeeded; with the plan proved, a sliced real run is allowed, and it is
  itself the slice rung.
- A proof names a clean Git commit and a bundle target. A dirty tree or a project outside Git records nothing and
  proves nothing, and a new commit starts the ladder again. Proofs live in `.bricksmith/proofs/ledger.json`; keep that
  file out of Git (a tracked ledger would dirty the tree each time it records a proof). A project generated from the
  template already ignores `.bricksmith/` (local run state, the ledger included); a ledger committed before that
  stays tracked until `git rm --cached .bricksmith/proofs/ledger.json`.
- `--waive-proof REASON` runs without the proofs. The reason, the revision and the date are appended to the ledger,
  and the run prints a `proof` line and carries `proof` (`proved`, `missing`, `revision`, `waiver`) in `--json` and
  in the `--report` file.
- Free runs never need a proof, and the deployed entrypoint does not check: a submitted run was checked when it was
  submitted.

### Segment reruns

`--segment DIMENSION=VALUE[,VALUE]` (on `run plan`, `run apply`, `run validate-plan` and the deployed entrypoint)
rebuilds only some values of a period, for example one region whose source was corrected:

```bash
bricksmith run plan --period 2026-04-15 --task '*.daily_visits' --segment region=north,south
bricksmith run apply --period 2026-04-15 --task '*.daily_visits' --segment region=north,south
```

- Each period task that runs replaces only the rows of its period whose columns hold the selected values: its slice
  lists one `{period column, dimension}` pair per value (repeat `--segment` for another dimension; the slices are
  every combination). Each such task must declare every dimension in its schema, else the plan has the error
  `segment_column_missing`; a selection that runs no period task is `segment_without_period_task`. Tasks without a
  period run as usual. The plan records the segments, so a reviewed `--plan` takes no `--segment`, and
  `--skip-present` does not combine with it.
- The task builds only those rows. `ctx.read(name, segmented=True)` reads an input filtered to the selected values
  on the dimensions the input carries (an input with none of them is refused); in a full run it reads every row.
  `ctx.segments` gives the values. The write still checks that every built row lies in the listed slices.
- After a run that is not `--dry-run`, each period a segment rerun rebuilt is recorded as partial, with the values
  rebuilt so far, in `.bricksmith/periods/partial.json` under the project. The run summary prints a `partial` line for
  it, `run gaps` lists it (`partial` in `--json`) and `--skip-present` plans it again. A successful run of that task
  and period without `--segment` clears it. A `--stage` run never changes the ledger, because it writes only
  staging tables, and `--segment` does not combine with `--stage`. By default the ledger belongs to the project directory, like the run
  log: a full run made from another checkout or a deployed job does not clear a local entry.
- To share the ledger between deployed jobs and local runs, name a table in `bricksmith.toml`:

  ```toml
  [periods]
  partial_ledger = "ops.state.partial_periods"   # logical catalog.schema.table
  ```

  The name resolves through the run's target naming, like a task output, so every run of one target uses the same
  table. `run apply` creates it on the first partial period (columns `task_id`, `period`, `physical`, `segments`,
  all strings; `segments` is JSON) and then inserts, updates or deletes only the rows of the periods it ran;
  `run gaps` and `--skip-present` read it, and `run gaps --json` names the ledger in `ledger`. Entries already in
  the JSON file are not moved. Two segment reruns of the same task and period running at once can lose one run's
  values; a full run of that period clears the row either way.

## Execution slices

An execution slice runs a project on part of its data, such as a few regions, so a development run reads and writes a
fraction of what a full run does. Declare the dimension once in `bricksmith.toml`, with the column that holds it in
each table:

```toml
[slice]
dimension = "region"

[slice.tables]                 # a read reference, an output name, a target name or a physical name -> its column
raw_orders = "region_code"
daily_orders = "region"

[slice.defaults]               # optional: the selection a target runs with when none is given
dev = "@pilot"
prod = "all"

[slice.sets]                   # optional: named value lists for selections too long to type
pilot = ["north", "south"]
```

Choose the slice with `--slice` on `run apply`, `run replay --apply` and the deployed entrypoint:

```bash
bricksmith run apply --task '*.daily_orders' --slice north,south
bricksmith run apply --task '*.daily_orders' --slice @pilot
bricksmith run apply --task '*.daily_orders' --slice all
```

- A selection is a list of values (`north,south`), a declared set (`@pilot`) or `all`, which is the only way to run
  everything. `--slice` wins over `BRICKSMITH_SLICE`, which wins over the target's `[slice.defaults]` entry.
- An empty selection is an error, and so is a run of a project that declares `[slice]` when no layer selects one:
  nothing selected never means a full run. `--slice` on a project without `[slice]` is refused.
- Reads of a declared table are filtered to the selected values, through the same path as
  `ctx.read(name, segmented=True)`; a declared table without the column is refused. Undeclared tables, and every
  table under `all`, are read whole. `ctx.slice` gives the slice (`dimension`, `values`, `selection`) to task code.
- Writes to a declared table replace only the slice's rows: `overwrite` and `static_refresh` become
  `INSERT INTO … REPLACE WHERE <column> IN (…)`, `replace_partitions` adds the slice to its own predicate, and every
  table write first checks that each input row lies in the slice, writing nothing when one does not.
- Every write to a declared table records its scope as table properties: `bricksmith.slice.dimension`,
  `bricksmith.slice.column`, `bricksmith.slice.values` (`all` or the values) and `bricksmith.slice.selection`. A
  run with `all` resets them, so the table always says what its last write covered.
- The run summary names the slice on a `slice` line. The plan does not change with the slice: the same reviewed
  `--plan` can run with any selection.
- A value literally named `all` can only be selected through a set.

### How a task behaves under a slice

A project that declares `[slice]` must say, on every enabled task, how the task behaves under it, with the
`slice_mode` attribute:

```python
class DailyOrders(OverwriteTable):
    slice_mode = "sliceable"  # or "combines-partitions" or "not-applicable"
```

- `sliceable`: the task works on the slice's rows; its reads of declared tables are filtered and its writes narrowed,
  as above.
- `combines-partitions`: the task needs every partition (a grand total, a ranking across regions). Under a slice it
  reads its declared tables unfiltered and its writes are not narrowed or tagged with the slice's scope, and a
  succeeded result is marked `representative: false` in the report (`--report` JSON) and flagged `not representative`
  in the run summary, because its numbers do not describe the slice. Under `all` nothing is marked.
- `not-applicable`: the task does not depend on the slice dimension (a calendar, a static lookup). It reads and writes
  as if no slice were set, and its result stays representative.

A task without the attribute fails graph validation with `slice_undeclared`, naming the task, before any run starts;
a project without `[slice]` validates nothing. `run plan` shows the declared mode on each task's line (`slice
combines-partitions`), and the mode is part of the plan, so a task whose declaration changes after planning is
refused as drifted. The mode is declared, never inferred from the task's code.

## Staged runs

A staged run processes exactly as a normal run but leaves every consumed table as it was: each table a running task
writes goes to a staging name instead, and later tasks of the same run read the staging tables of the tasks that ran
before them. Consumers see nothing until the staged tables are published, which is a separate step.

```bash
bricksmith run plan  --task '*.daily_orders' --stage      # preview the staging names; writes nothing
bricksmith run apply --task '*.daily_orders' --stage      # write staging tables only
```

The staging name comes from each table's consumed physical name, after the target's naming. By default the schema
gets the suffix `_staging` (`core.sales.orders` becomes `core.sales_staging.orders`); `bricksmith.toml` can change
the suffix or put every staging table in one catalog:

```toml
[staging]
schema_suffix = "_staging"   # [a-z0-9_]+
catalog = ""                 # empty: the consumed table's catalog
```

- `--stage` works on `run plan`, `run apply`, `run validate-plan` and the deployed entrypoint. The plan records the
  rule and, on every staged target, the consumed name it stands for (`staged_from`); `run plan` shows
  `-> core.sales_staging.orders (overwrite)  stages core.sales.orders` and each staged read as
  `<- … (staged)`. A reviewed `--plan` keeps its staging, so `--stage` together with `--plan` is refused, and a
  reviewed staged plan is stale once `[staging]` changes. A load sheet whose plans are staged is stale once
  `[staging]` changes too: `run apply --sheet`, the entrypoint's `--sheet` and `run submit` refuse it with
  `stale_plan` before any write, and `--stage` together with `--sheet` is refused.
- Only data reads of a table written in the same run move to staging. A read whose producer does not run, an external
  read and `ctx.read_state` stay on the consumed table. Code that names a physical table directly instead of reading
  through the plan bypasses staging.
- Before a staged task first runs, each of its staging tables becomes a copy of the consumed table (Spark:
  `CREATE SCHEMA IF NOT EXISTS`, then `CREATE OR REPLACE TABLE … DEEP CLONE …`; a staging table whose consumed table
  does not exist yet is dropped instead). Merges, appends and period or slice replaces therefore apply to a full
  table, and a new staged run never inherits an earlier staged run's leftovers. A deep clone copies the data: a staged
  run of a large table pays that copy in time and storage.
- A seed that fails, or a table backend without `stage`, fails the task with `staging failed` and blocks its
  dependents. `--dry-run` lists the staging names and seeds nothing.
- Protection does not change: a staged target of a protected task keeps `protected`, so `--authorize` names the
  staging table shown by `run plan --stage`, and the declared origins of a protected deploy target still apply.
- Monitoring tables a task declares (`stability`, model monitoring) are staged like its outputs. Execution slices
  combine with staging; `[slice.tables]` entries written with consumed physical names still match.
- A real staged run's summary lists one `staged     <consumed> -> <staging>` line per table a succeeded task wrote.
  Staging tables stay in place after the run; publishing or discarding them is outside `run apply`.

## Validating a task's schema before running it

`run apply --dry-run` imports no task module, so it cannot see what a table will build. `run validate-plan` does,
without running Spark actions and without writing:

```bash
bricksmith run validate-plan --task main.sales.order_totals                 # one line per table task
bricksmith run validate-plan --task main.sales.order_totals --timeout 30 --json
```

It takes the selection options of `run plan` and validates the tasks the selection names (every task without
`--task`). For each table task it imports the module and calls `build(ctx)` with a context that reads the bound
tables and refuses every write, then reads the returned frame's column types (Spark resolves them by analysis, no
job). It reports:

- `ok`: the built columns match the declared `schema` and, when the target table exists, the live table (the columns
  a strategy generates, such as SCD2 validity columns, are ignored on the live side; an absent table is noted).
- `mismatch`: the `missing`, `wrong type` and `extra` columns against the declared schema and against the live table,
  in the same words a write's schema check uses.
- `slow`: building the plan took longer than `--timeout` seconds (default `60`), a sign that `build` does real work
  such as a `collect` or `count` while planning.
- `failed` (import error, `build` raised, a write was attempted, or no DataFrame came back) and `skipped` (a task that
  is not a table).

It exits `0` when every task is `ok` or `skipped` and `4` otherwise. Validation trusts `build` to read only through
`ctx`; a `build` that reaches Spark directly is not stopped from doing work, only flagged by the timeout.

## Authorization and stale plans

Protected targets need an explicit `OBJECT:OPERATION` grant per object; authorizing an output does not
authorize its upstream. Grants are stamped with the plan fingerprint. If the graph, physical names or
targets changed since review, `apply` fails with `stale_plan`; plan again.

## Results

Task states are `succeeded`, `failed`, `blocked` (a dependency did not succeed), `skipped` and
`not-run`. Independent branches keep running; `--fail-fast` stops new work. `--retries N` retries
failing tasks (not `BricksmithError`s). `--concurrency` bounds parallel tasks. The report
(`--report FILE`) is JSON; replay plans only failed, blocked and not-run tasks and needs new grants.
A replay keeps the plan's periods: a dated plan replays the same `--period` (or `--today`), and a batch
plan replays its period ends, running only the periods that did not succeed.

## Scheduling order and weights

When the project keeps a [run log](jobs-and-runs.md) (`<project>/.bricksmith/runlog/events.jsonl`), `apply`
estimates each task's duration as the median of its successful runs among the 10 most recent, and starts the ready
task with the longest remaining path first (its own estimate plus the longest chain of dependents after it). A task
the log does not know takes the median of the known estimates. Without a log, ready tasks start in plan order. The
order changes only how long a run takes, never what it does.

A task may declare a weight in its sizes, `ops = {"weight": 2}` (an integer of at least 1, default 1).
`--max-weight N` keeps the total weight of running tasks within `N`, beside `--concurrency`; a lighter ready task
may start while a heavier one waits for room, and a task heavier than `N` runs alone. From Python, pass
`durations=` (for example `bricksmith.runner.schedule.durations_from_runs(read_runs(path))`) and `max_weight=` to
`run_plan`. A project described by another engine can pass the same estimates from its
[project description](project-description.md): `durations_from_description(load_description(path))` reads each
task's `history` (or its `duration_seconds`) and gives what the run log would.

## Sharing a run between workers

`run_plan` runs a plan in one process. To spread one run over several worker processes, or machines, that can
stop and come back, freeze the plan into a durable queue and start workers on it:

```python
from bricksmith.runner.queue import freeze_plan, queue_report, run_worker
from bricksmith.runner.queue_delta import DeltaQueueStore, SparkStatements

store = DeltaQueueStore(SparkStatements(spark), "main.ops.task_queue")  # or delta.`/absolute/path`
freeze_plan(plan, store, run_id, durations=durations)  # once; again with the same plan is a no-op
summary = run_worker(plan, store, run_id=run_id, project_root=root, execution=ctx, table_io=io)
report = queue_report(plan, store, run_id)
```

A path on a local disk serves one process at a time. Delta Lake's
[storage configuration](https://docs.delta.io/latest/delta-storage.html) says that a local file system may not
support concurrent transactional writes. Several workers need storage that refuses a second commit of a version, or a
catalog table (`catalog.schema.table`) that is not kept on that local disk.

The queue holds one row per plan entry with its dependencies, plan position and priority (the longest remaining
path when `durations` are given; see the section above). Each worker claims the ready task with the highest
priority under a lease (default 300 seconds), runs it exactly as `run_plan` would (retries, input guard, events),
and stores its result. While the task runs a heartbeat renews the lease every third of it. A worker that dies
leaves its task claimed; once the lease expires another worker takes it over, and the dead worker's result, should
it ever arrive, is refused because the claim carries a fresh token each time. A failed task blocks its dependents.
A worker returns when nothing is pending or claimed, so restarting workers on the same `run_id` continues the run
without redoing finished tasks; freezing another plan under that `run_id` is refused.

`DeltaQueueStore` keeps the rows in a Delta table and works over any runner with `run(statement, params)` that
returns rows, such as a Spark session with Delta through `SparkStatements` or a SQL warehouse runner; it uses named
parameters only. Claims are conditional updates confirmed by reading the row back: on storage that refuses a second
commit of a version, two workers never both own a task. A conflicting concurrent update is retried up to 20 times,
with a random wait of at most 10 seconds before each try, and then raises `QueueConflictError`. Any other error of the
table, such as a file that cannot be read, is raised at once. `MemoryQueueStore` keeps the rows in process, for threads.

### The preflight before a queue opens

A schema that no longer matches its table, or an external connection the run identity cannot use, is found from
metadata alone. Pass a preflight to `freeze_plan` and such a plan never opens a queue:

```python
from bricksmith.runner.queue_preflight import QueuePreflight
from bricksmith.runner.queue_preflight_uc import connect
from bricksmith.runner.validate import reader_for

preflight = QueuePreflight(reader=reader_for(io), access=connect(ctx))
freeze_plan(plan, store, run_id, preflight=preflight)  # raises QueuePreflightError, writes no row
```

For every entry the plan runs (skipped entries are ignored), the preflight compares each declared output `schema`
with the existing table: a missing column, a column of another type or a column the declaration lacks is a finding
that names the task, the table and the column; a table that does not exist yet passes, and the columns a strategy
generates (the validity columns of an SCD2 table) are not counted as extra. For every external read in a foreign
catalog it checks that the run identity owns the catalog's connection or holds `USE_CONNECTION` (or
`ALL_PRIVILEGES`) on it; a denial names the identity, the connection and the cause. It only reads grants; fixing
them is yours. No task is imported or built and no table is scanned: the schema comes from the catalog. A side with
nothing to read it (no Spark session, no workspace) is reported as not checked, never as passed.

The preflight runs only when the queue is new, before any row is written, so no worker can start on a refused plan.
Freezing the same plan again to resume a queue does not run it again. Without `preflight=` the queue opens as before.

Run the same checks beforehand from the command line; it takes the selection options of `run plan` and writes
nothing:

```bash
bricksmith run preflight --task main.sales.order_totals          # one line per finding, or ok
bricksmith run preflight --json                                  # {"ok", "findings", "not_checked"}
```

It exits 0 when nothing refuses the open and 4 on findings. The connection check over Unity Catalog grants is
covered by tests against an SDK-shaped double; it is not yet proven against a live foreign connection.

### Task ceilings and a single writer after a timeout

Pass `ceilings` to `run_worker` and every attempt of a task gets a time ceiling measured from the run log:

```python
from bricksmith.ops.runlog import read_runs
from bricksmith.runner.ceiling import CeilingPolicy, TaskCeilings
from bricksmith.runner.schedule import history_from_runs

ceilings = TaskCeilings.from_history(history_from_runs(read_runs(log_path)), CeilingPolicy())
summary = run_worker(
    plan, store, run_id=run_id, project_root=root, execution=ctx, table_io=io, ceilings=ceilings, cancel=stop_task
)  # stop_task(task_id): your cancellation, optional
```

A task with at least `min_samples` (3) successful durations in the log gets the 95th percentile (nearest rank)
times `factor` (3), never less than `minimum_seconds` (60). A task with fewer samples gets the intermediate
`floor_seconds` (1800), never the lane's maximum: one slow sample does not set a ceiling. Every claim of a row is an
attempt, and each further attempt multiplies the ceiling by `escalation` (2), so the retry after a timeout always
has more time than the attempt it replaces. Every value is a field of `CeilingPolicy`.

The task runs on a thread of its own while the heartbeat keeps its lease. Past its ceiling the worker calls
`cancel(task_id)` (when given; for instance cancelling a Spark job group the task sets for itself) and waits up to
`stop_grace_seconds` (60) for the task to end:

- **It ended**: its late result is discarded. Before `max_attempts` (3) the claim is released and the next attempt,
  with the larger ceiling, starts in this worker or another. On the last attempt the task fails with the error code
  `task_timeout` and its dependents are blocked.
- **It is still running**: the worker exits its process with `EXIT_TASK_STILL_RUNNING` (75) without storing anything.
  The process takes the task's threads with it, the lease stops being renewed and, once it expires, a worker in
  another process takes the next attempt. Restart workers that exit with 75. The worker never starts a second attempt
  in a process where the first one may still write (pass `exit_process=` to replace `os._exit`; should it return,
  the worker raises `TaskStillRunningError` instead of claiming again).

A claim beyond `max_attempts` fails `task_timeout` without running. Without `ceilings` a worker behaves as before:
no ceiling, the task runs on the worker's own thread.

What remains: a worker without ceilings still cannot interrupt a task that stalls past its lease, so that task may
run twice (only one result is stored); with ceilings this is closed as long as each worker runs in its own process
and the lease stays well above `stop_grace_seconds` plus any pause a worker may take. The queue also cannot agree on
time without the workers' clocks agreeing. Not yet proven on a Databricks SQL warehouse or a Unity Catalog table; the
ceilings are proven with synthetic tasks on the in-process store, and the local proof of the queue uses two worker
processes on local Spark with Delta.

### Resolving a task outside the queue and reopening a subtree

A failed task is often fixed outside the queue: rerun on a larger cluster, written by hand, or judged not needed
this period. Record that on the open queue instead of opening a new one, then restart workers on the same `run_id`:

```python
from bricksmith.runner.queue_delta import SparkStatements
from bricksmith.runner.queue_marks import StatementHistory, mark_excluded, mark_outside, reopen

history = StatementHistory(SparkStatements(spark))
preview = mark_outside(plan, store, run_id, task_id, reason="rerun on a larger cluster", history=history)
print("\n".join(preview.lines()))  # what would change, and the proof
mark_outside(plan, store, run_id, task_id, reason="rerun on a larger cluster", history=history, apply=True)
mark_excluded(plan, store, run_id, other_id, reason="not needed this period", apply=True)
reopen(plan, store, run_id, upstream_id, apply=True)  # the task and its finished descendants run again
```

Each call returns a `QueueMark` listing every row it changes (`to_dict()`, `lines()`) and writes only with
`apply=True`. A refusal raises `QueueMarkError` and writes nothing.

- **`mark_outside`** records a pending, failed or blocked task as `succeeded` with the origin `outside`. It needs a
  reason and a proof: every table the task writes must have, in its Delta history, a write (`WRITE`, `MERGE`,
  `UPDATE`, `DELETE`, a table created or replaced from a query, ...) after the queue opened. The queue opened when
  `freeze_plan` wrote its rows (the wall clock, or its `now=`); a queue frozen before rows recorded that time needs
  `since=` in epoch seconds. The reason and the commit that proves it are kept in the task's result.
- **`mark_excluded`** records such a task as `skipped` with the origin `excluded` and the reason; no proof. Like a
  task the plan skips, it does not block its dependents.
- Both return the task's blocked descendants to pending. Restarted workers run them and leave the marked task alone;
  a descendant still blocked by another failed task is blocked again.
- **`reopen`** returns a finished task (succeeded, failed, blocked or excluded) and every finished descendant to
  pending, with claims, results and origin cleared, so they run again; pending descendants are left as they are. It
  is refused while the task or one of its descendants is claimed.

The states do not change: the origin (`queue`, `outside` or `excluded`) is an attribute of the row and of the task's
result, so `queue_report` and its JSON show which results came from outside the queue. Every change is one
conditional update, applied only while the row is still as it was read; a row that changed meanwhile, for instance
claimed by a worker, refuses the mark and names what was already written. Nothing detects an outside write on its
own: the mark is an operator's act, and the history is its proof. A write older than the table's log retention can
prove nothing, so rerun or reopen the task instead. `DeltaQueueStore.ensure` adds the `origin` and `opened` columns
to a queue table created by an older version. The marks are proven with synthetic tasks on the in-process store and
a history double; there is no `bricksmith` command for them yet.

### Deterministic failures, suspect tasks and attempt budgets

Some failures are the same on every attempt: a permission the run identity lacks, a column that does not resolve, a
null in a not-null column, a value too long for its column. Retrying them only spends compute, so the retry loop
(in `run_plan` and in every queue worker) fails such a task on its first attempt with the error code
`deterministic_error`, naming the condition, and writes no `task_retry` event. The condition is read from the
engine's error (`getCondition()` or `getErrorClass()`, else a leading `[CONDITION]` in the message) and matched
against `DETERMINISTIC_CONDITIONS` in `bricksmith.runner.retry_class`; an entry also matches its sub-conditions
(`UNRESOLVED_COLUMN` matches `UNRESOLVED_COLUMN.WITH_SUGGESTION`). A project adds its own conditions in
`bricksmith.toml`, and `bricksmith run` uses the extended list:

```toml
[run]
deterministic_errors = ["DELTA_SCHEMA_CHANGE_DETECTED"]
```

Any other error keeps the retry policy. A worker that dies while running a task is different: the task may be what
kills it. A row whose claim was taken over once after its lease expired is taken over again as usual; when its claim
is lost a second time the row goes to the state `suspect` instead. A suspect runs **alone, once**: no worker claims
another row while a suspect waits for the live claims to end or runs, and a suspect whose claim is lost again fails
with the error code `suspect_lost` and blocks its dependents. A claim released by a ceiling for its next attempt
(see above) goes back to pending and does not count as a lost claim. `DeltaQueueStore.ensure` adds the `reclaims`
and `suspect` columns to an older queue table.

Pass `budget` to `run_worker` to bound the attempts of a run (both default to unbounded):

```python
from bricksmith.runner.queue import AttemptBudget

summary = run_worker(
    plan, store, run_id=run_id, project_root=root, execution=ctx, table_io=io, budget=AttemptBudget(task=3, queue=200)
)
```

A claim beyond `task` fails the task with the error code `attempts_exhausted` without running it. Once the claims of
all the run's rows reach `queue`, the worker claims nothing more and returns with `summary.exhausted` set, leaving
the remaining tasks pending for an operator to look at.

### What a queue worker logs

Given `events`, a worker emits `task_started` and `task_finished` for each task it runs. It also emits one `task_finished`
for a task the queue ends itself:

| The queue ends a task because | State | Error code |
| --- | --- | --- |
| an upstream task failed or was blocked | `blocked` | none; `blocked_by` names the upstream tasks |
| its claims are past the `budget` | `failed` | `attempts_exhausted` |
| it was a suspect and its claim was lost again | `failed` | `suspect_lost` |
| it exceeded its ceiling on the last attempt | `failed` | `task_timeout` |

The worker writes the row first, reads it back and emits the event only when the store holds its own write. So on storage
that refuses a second commit of a version, or a catalog table (see [above](#sharing-a-run-between-workers)), two
workers that settle one task log it once. A write that is not confirmed is not logged. A worker that dies between the two
leaves the task without its event. `settled_by` names the worker when no attempt ran in it, and the event then has no
`seconds`. A task that ends during the grace of its ceiling has logged an end of its own; the queue's comes after it, and
the last one counts. The reaper has no event sink: a suspect it fails is not in the log.

### Reaping dead workers and the queue commands

A worker that died leaves its row claimed and its run record `running` in the run log. `run_started` and
`task_started` events carry the emitting `process` (`<host>-<pid>`), and the reaper uses it:

```python
from bricksmith.ops.runlog import DEFAULT_PATH
from bricksmith.runner.queue_reap import queue_status, reap_queue

reap = reap_queue(store, run_id, runlog=root / DEFAULT_PATH)  # a preview
reap_queue(store, run_id, runlog=root / DEFAULT_PATH, apply=True)
```

A claim is dead when its lease expired, or when its owner is a process of this host that no longer exists; a process
of another host cannot be probed and relies on its lease. Each dead claim goes to `suspect` (a suspect already lost
fails `suspect_lost`). With a run log the reaper also closes, with one `run_finished` event of the state
`abandoned`, the run's record when no claim of its queue stays live, and every other running record whose processes
are all known to have ended. A later start of the same run returns its record to `running`. Every row change is a
conditional update, so a heartbeat that arrives meanwhile wins. `freeze_plan` runs the reaper, applied, when a queue
opens and when a restart adopts it (pass `runlog=` to close run records too).

From the command line, over the queue table through a SQL warehouse (`--warehouse`) or the context's Spark session:

```bash
bricksmith queue status --table main.ops.task_queue --run-id "$RUN"            # counts, live claims, suspects, the reap it would apply
bricksmith queue status --table main.ops.task_queue --run-id "$RUN" --reap     # apply the reap, then report
bricksmith queue reopen --table main.ops.task_queue --run-id "$RUN" --failed --blocked          # preview
bricksmith queue reopen --table main.ops.task_queue --run-id "$RUN" --failed --blocked --apply  # back to pending
```

`queue status` writes nothing without `--reap`; `--budget CLAIMS` shows the run's claims against a queue budget and
`--project` names the project whose run log the reaper closes records in. `queue reopen` returns every failed and/or
blocked task to pending, with claims, reclaims, the suspect flag and results cleared (`reopen_states` in
`bricksmith.runner.queue_marks`), and writes only with `--apply`. Both take `--json`. These behaviors are proven with
synthetic tasks on the in-process store, SQL-shape tests of the Delta statements and two worker processes on local
Spark with Delta. On a Databricks workspace (Free Edition, serverless) two worker processes shared a queue on a Unity
Catalog table, one through a SQL warehouse and one through Databricks Connect: each task ran exactly once, a killed
worker's task was taken over after its lease expired, and the dead worker's token could neither renew nor finish the
row (see the [evidence](../project/evidence/queue-workspace-free.md)). Workers running as Databricks jobs and classic
clusters are not proven there.

### Code revisions and deploys during a run

A deploy during a long run changes the code that later workers start with. Record the revision the queue opens
with, and declare what a worker on another revision does:

```python
from bricksmith.runner.queue_revision import PinnedRevision, RevisionPolicy
from bricksmith.storage.provenance import code_revision

freeze_plan(plan, store, run_id, revision=code_revision(str(root)))  # or the version of the deployed artifact
policy = RevisionPolicy("adopt-if-compatible")  # or "refuse" (the default), or "pin" with an artifact resolver
summary = run_worker(plan, store, run_id=run_id, project_root=root, execution=ctx, table_io=io, revision_policy=policy)
print(summary.revision.action)  # same, legacy, adopted, pinned or refused
```

`freeze_plan(revision=...)` stamps the revision on every row of a new queue; resuming the queue keeps the stored one,
so the opening revision never changes. Without it the queue's revision is unrecorded and no policy applies, as for a
queue opened by an earlier version (the `revision` column of an older Delta table is added and read as empty).

Before it claims anything, each worker compares its own revision (the `revision` it is given, else the Git commit of
`project_root`) with the queue's. The same revision runs as before; a worker whose plan differs from the frozen one
is still refused, as without a policy. On another revision (an `unknown` or `+dirty` revision counts as another), the
policy decides:

- `refuse` (the default): the worker returns at once, with no claim and nothing written.
- `adopt-if-compatible`: the worker runs the frozen tasks with its own plan and code when the frozen entries and
  their edges are contained in its plan: every frozen task is still there, still run (or still skipped), with
  exactly the same dependencies. Tasks the new plan adds are allowed but not queued; the queue stays frozen. A
  missing task, a changed dependency (including a new one on an added task) or a changed action refuses the worker,
  naming the task. One run then mixes revisions by design, and each write's provenance records the revision that
  wrote it.
- `pin`: `RevisionPolicy("pin", artifact=resolve)`, where `resolve(revision)` returns
  `PinnedRevision(plan, root)`: the opening revision's plan and the directory its task code loads from (an unpacked
  versioned wheel or a checkout of that commit). The worker runs the frozen tasks from that code and records the
  opening revision as provenance. The pin is refused when the opening revision is `unknown` or `+dirty` (it names no
  code), when `resolve` raises, or when the pinned plan is not the frozen one. Pass the sink itself as `events`: a
  `RunEvents` built from your own, different plan is refused before the first claim.

Each worker logs its decision once on the `bricksmith.runner.queue` logger (a warning when refused) and returns it on
`WorkerSummary.revision`, with the opening revision, its own, the policy and the reason. Open production queues from a
clean commit or an artifact version: two `+dirty` revisions compare equal even when their code differs. Building the
versioned artifact per deployment unit is not part of this; the resolver is yours. These behaviors are proven with
synthetic tasks on the in-process store and SQL-shape tests of the Delta column; they are not yet proven on a
Databricks workspace.

### Milestones that open the stages of a periodic run

The stages of a periodic close (inputs accepted, figures reviewed, results published, ...) are opened by people. A
milestone ledger records each opening: the period, the milestone, who declared it, when, and the evidence. The ledger
is append-only: a mistaken declaration is cancelled by appending an `undo` entry that names it, never by changing or
deleting a row. Milestone names are the project's own; the library treats them as opaque strings.

```python
from bricksmith.runner.milestones import MilestoneGate, declare, undo
from bricksmith.runner.milestones_delta import DeltaMilestoneLedger
from bricksmith.runner.queue_delta import SparkStatements

ledger = DeltaMilestoneLedger(SparkStatements(spark), "main.ops.milestones")  # or delta.`/absolute/path`
declare(ledger, "2026-11", "inputs-ready", author=me, evidence="every input landed", apply=True)
undo(ledger, "2026-11", "inputs-ready", author=me, reason="a late file", apply=True)  # appends; stops counting

gate = MilestoneGate(ledger, "2026-11", ("inputs-ready", "reviewed"))
freeze_plan(plan, store, run_id, milestones=gate)  # raises MilestonesMissingError, writes no row
run_plan(plan, project_root=root, execution=ctx, table_io=io, milestones=gate)  # same refusal, no task runs
```

A path on a local disk serves one process at a time. Delta Lake's
[storage configuration](https://docs.delta.io/latest/delta-storage.html) says that a local file system may not
support concurrent transactional writes. Writers in several processes need storage that refuses a second commit of a
version, or a catalog table (`catalog.schema.table`) that is not kept on that local disk.

`declare` and `undo` return the entry they would append and write it only with `apply=True`. Declaring a milestone
that already stands, or undoing one that does not, is refused (`MilestoneError`, exit 4 on the command line). A
milestone may be declared again after an undo. An undo cancels the declaration it names, whatever the clocks of the
two people say.

`MilestoneGate.require()` raises `MilestonesMissingError` with every required milestone that does not stand for the
period (`missing`). `freeze_plan` checks it only when the queue is new, before the preflight and before any row is
written; a restart of an open queue does not check again. `run_plan` checks it before any task runs; a dry run is
not gated.

`DeltaMilestoneLedger.ensure` creates the table with `delta.appendOnly = true`, so Delta itself rejects every `UPDATE`
and `DELETE` on it, and refuses an existing table without that property (`ConfigError`) instead of adopting it.
`MemoryMilestoneLedger` keeps the entries in process and has no way to change or remove one.

From the command line, over the ledger table through a SQL warehouse (`--warehouse`) or the context's Spark session:

```bash
bricksmith milestone declare --table main.ops.milestones --period 2026-11 --milestone inputs-ready \
  --evidence "every input landed"            # preview
bricksmith milestone declare ... --apply     # append
bricksmith milestone undo --table main.ops.milestones --period 2026-11 --milestone inputs-ready \
  --reason "a late file" --apply
bricksmith milestone status --table main.ops.milestones --period 2026-11 --require inputs-ready --require reviewed
```

The author defaults to the workspace identity of the selected context; `--author` names another. `milestone status`
lists the period's entries and the milestones that stand, and exits 4 naming every `--require` that is missing, so a
script can gate a stage on it. All three take `--json`. The ledger is proven with synthetic entries on the in-process
store, SQL-shape tests of the Delta statements, and a local Spark session with Delta that shows `UPDATE` and `DELETE`
rejected; it is not yet proven on a Databricks workspace.

### Input fingerprints and the minimal rerun

A source table rewritten after a run read it leaves the run's results stale. Record what the run's external inputs
looked like when its queue opened, and a later comparison lists only the work that read them. The external inputs are
the tables the run's entries read that no run entry writes (a table a skipped entry would have written counts).

```python
from bricksmith.runner.fingerprint import FileFingerprintStore, FingerprintRecorder, DEFAULT_DIR
from bricksmith.runner.fingerprint_spark import SparkFingerprintSource

recorder = FingerprintRecorder(SparkFingerprintSource(spark), FileFingerprintStore(root / DEFAULT_DIR))
freeze_plan(plan, store, run_id, fingerprints=recorder)  # taken once, when the queue is new; a restart keeps the record
```

Each input is recorded with its version (the timestamp of the newest Delta data commit), the row count of each value of
its partition column when it has exactly one with at most 400 values, and a state: `ok`, `missing` or `unreadable`. A
source that fails is recorded `unreadable` and never keeps the queue from opening. The record also keeps the plan the
run opened with, in `<dir>/<run id>.json` (default `.bricksmith/fingerprints` in the project).

```bash
bricksmith run stale "$RUN" --project .                  # lists the rewritten inputs and the work to rerun
bricksmith run stale "$RUN" --project . --out rerun.json  # also writes the rerun plan
bricksmith run apply --plan rerun.json --authorize OBJECT:OP   # review it, then run it with your grants
```

`run stale` reads the current state through the context's Spark session and writes nothing but `--out`. An input is
rewritten when its version differs, its state changed or either side was unreadable. The rerun lists the entries that
read a rewritten input and every entry that depends on them; for a period task whose input has partition counts, only
the periods holding a changed partition value are listed (a rewrite that cannot be placed in a period lists them all),
and segments ride along. The plan is built as `run replay` builds one: a fresh plan with no grants, so applying it
needs its own `--authorize`. Nothing reruns automatically. Exit code 4 means something is stale (so a scheduler can
branch on it), 0 means nothing is; a run with no record is a usage error. A staged run is not re-planned.

This is proven with synthetic plans and inputs, a fake Spark session and an in-process queue; a live Free-profile proof
is not recorded.

### Simulating a queue run

Before changing how many workers a queue gets, or how work is dispatched, replay a recorded run and see what the
change does to wall time and idle workers. The simulation executes nothing and writes nothing.

```bash
bricksmith run plan --out plan.json                     # the plan the run was queued from
bricksmith run simulate --plan plan.json --project .    # replays the most recent run of the run log
bricksmith run simulate --plan plan.json --run "$RUN" --workers 6 --rate 2.5 --json
```

It reads the project's run log (`--log` for another store) and replays one run (`--run`, default the most recent)
over the plan's dependencies; a run recorded from another plan is refused. Each task keeps its recorded outcome and
span, from its first start to its last finish, so retries count. A failed task blocks its dependents at once, as in
the queue, and they never run. A task the run did not record runs on its estimate and is listed as estimated.

There is no hindsight: which ready task starts first follows the queue's rule, the longest remaining path over the
estimates the queue opens with (the median durations of the log's *other* runs, see
[Scheduling order and weights](#scheduling-order-and-weights)), never the replayed spans. A recorded span only decides
when a started task ends, and its outcome is known only then.

Workers belong to a class, the task's `ops = {"worker_class": "big"}` (default `default`), and each class has its own
pool: `--workers [CLASS=]N` (default: the workers the run recorded for that class). A recorded worker arrives when it
started its first task; a worker beyond the recorded ones arrives at their median, and `--startup SECONDS` replaces
every arrival. Every worker lives until the run ends, as a queue worker does. `--max-weight N` applies the weight limit
per class; a task heavier than `N` runs alone, so the run always progresses.

The output gives the simulated wall time and, per class, the workers, worker hours, startup hours (waiting to
arrive), busy hours, idle hours and, with `--rate [CLASS=]PER_HOUR`, the cost. It compares the wall time with the
recorded one: a simulation within 10% (`TOLERANCE`) reproduces its run. From Python, `bricksmith.runner.simulate`
gives `observe`, `estimates` and `simulate`.

The recorded arrival includes any wait for ready work, so it is an upper bound of a worker's startup. Tasks run on
threads of one process count as one worker. This is proven with synthetic plans and run logs.

### Launching workers elastically

A fixed pool keeps every worker until the run ends, idle or not. The elastic launcher decides, cycle by cycle and per
worker class, how many workers the queue needs, and never lets their cost per hour exceed a ceiling you declare:

- **Start.** The backlog of a class is the expected seconds of its ready tasks that no idle or starting worker will
  take. One more worker starts only while the backlog divided by (alive + starting + 1) workers exceeds the class's
  startup: ten ready five-second tasks with a one-minute startup run on one worker. A class's `max_workers` caps it.
- **Critical path.** A ready task on the critical path (the longest remaining path among unfinished tasks) starts a
  worker even below that threshold when no worker serves the critical path.
- **Holds.** A pending task is imminent when every unfinished dependency is running, none has overrun its estimate
  and the latest is expected to end within the class's startup. Imminent tasks are covered first by starting
  workers, then by busy workers expected to finish before them, then by idle workers held for them; one imminent
  task and four idle workers hold one and stop three. Holds are recomputed every cycle, so a hold expires as soon as
  a dependency overruns its estimate. Every other idle worker stops.
- **Ceiling.** The cost per hour is each class's rate times its alive and starting workers. A start is admitted only
  within the ceiling, critical-path starts first. A busy or starting worker is never stopped; when a lowered ceiling
  is already exceeded, held workers stop too and the cycle reports that it stays over the ceiling.

Expected seconds are the run log's medians (`durations_from_runs`), which keep every successful record, quick ones
included, so a quick task never inherits a long estimate.

Validate the launcher on a recorded run before using it. `--elastic` replays the run with the launcher and with the
fixed pool (sized by `--max-workers`, or `--workers`) and prints both, with the wall-time and idle-hour differences
and the highest cost per hour reached:

```bash
bricksmith run simulate --plan plan.json --elastic --ceiling 12 --rate 2.5 --max-workers 6
bricksmith run simulate --plan plan.json --elastic --ceiling 12 --rate big=8 --rate 2.5 --startup 90 --json
```

Each class's startup is the median arrival of its recorded workers (`--startup` replaces it); a class without a rate
costs nothing. A ceiling that admits no worker while work is pending is refused.

From Python, `decide` returns one cycle for a snapshot of the queue, and `run_launcher` drives a worker pool over a
frozen queue until every row is terminal, logging each cycle (its starts, holds and stops with their reasons, and the
cost per hour) on the `bricksmith.runner.launcher` logger and, given an event sink as `events`, as a `launcher_cycle` event
with the cycle's number, from 1:

```python
from bricksmith.runner.launcher import ClassPolicy, LauncherSettings, ThreadWorkerPool, run_launcher, stoppable_wait
from bricksmith.runner.queue import run_worker


def work(worker_id, stopped):
    return run_worker(
        plan,
        store,
        run_id=run_id,
        project_root=root,
        execution=ctx,
        table_io=io,
        worker_id=worker_id,
        wait=stoppable_wait(stopped),
    )


settings = LauncherSettings(12.0, {"default": ClassPolicy(startup_seconds=90, rate_per_hour=2.5, max_workers=6)})
run_launcher(plan, store, ThreadWorkerPool(work), run_id=run_id, settings=settings, durations=durations)
```

The pool is a port (`workers`, `start`, `stop`): `ThreadWorkerPool` runs workers on threads of this process and
stops an idle one through its `wait`. A worker counts as starting until it claims a task or its startup elapsed. A
pool that submits workers as serverless jobs is not shipped yet; the launcher is proven with synthetic queues and in
the simulator, not on a workspace.

### Measuring worker startup by phase

A worker costs time before its first task, and every worker of a run pays it. The launcher decides on a class's startup
(`ClassPolicy.startup_seconds`), and the replay in `run simulate` takes the arrival of a worker's first task, which also
includes any wait for ready work. To know what startup really is, and where it goes, record it by phase.

A worker passes four instants, in epoch seconds: **submit** (the submitter handed it to compute), **compute ready** (its
process began), **environment installed** (imports and dependencies done) and **first claim** (its first successful
claim on the queue). The submitter and the entrypoint know the first three; the queue worker stamps the last:

```python
from bricksmith.ops.runlog import RunLogSink
from bricksmith.runner.queue import default_worker_id, run_worker
from bricksmith.runner.startup import WorkerStartup

worker_id = default_worker_id()
startup = WorkerStartup.from_environ(os.environ, worker_id=worker_id, worker_class="default")
summary = run_worker(
    plan, store, run_id=run_id, ..., worker_id=worker_id, startup=startup, events=RunLogSink.for_project(root)
)
```

`events` is the sink itself: the worker adds the run id, the plan fingerprint and the environment to every event. The
Runs screen puts a worker's class on its lane when the worker id starts with the host and process id, as the default one
does. A sink that raises never stops a task: `summary.sink_failures` counts the events it raised on, and one warning on
the `bricksmith.events` logger gives the first reason.

`from_environ` reads `BRICKSMITH_WORKER_SUBMITTED`, `BRICKSMITH_WORKER_COMPUTE_READY` and
`BRICKSMITH_WORKER_ENV_INSTALLED` (set by whoever knows each instant; an unset or malformed one is unknown). At its
first claim the worker emits one `worker_started` event into the run log with the record, and returns it on
`WorkerSummary.startup`. A worker that claims nothing emits nothing. An instant nobody recorded leaves the phases
that need it out; it is never guessed.

```bash
bricksmith run startup --project .            # every run in the run log
bricksmith run startup --run "$RUN" --json
```

The report reads only the run log, so it reproduces from it. Per worker class it gives, for `submit_to_ready`
(allocating compute), `ready_to_installed` (installing the environment), `installed_to_claim` (opening the queue and
finding a first ready task) and `total`, the workers measured, the median and the 90th percentile (nearest rank, so an
observed value). A negative interval means the clocks of the submitter and the worker disagree; it is left out and
counted. The in-process `ThreadWorkerPool` has no allocation or install, so only a real submitter measures them, and
that is not proven on a workspace here.

#### Choosing a startup option

Measure first; the phase that dominates decides which option can pay. For each option the saving is the seconds it
removes from a phase, times the workers per run, times the runs; the cost is what it holds while idle.

| Option | Removes | Idle cost | Compute |
| --- | --- | --- | --- |
| Reduced dependencies | part of `ready_to_installed` | none | serverless and classic |
| Prebuilt environment (wheels or an environment version that already carries the dependencies) | most of `ready_to_installed` | none beyond storing the artifact | serverless and classic |
| Prebuilt container image | `ready_to_installed` | none beyond storing the image | classic only |
| Instance pool | most of `submit_to_ready` | idle instances bill the cloud provider's rate for the hours they sit ready | classic only |

It pays when `runs x workers per run x seconds saved` exceeds what the option costs to hold: for a pool, the idle
instance-hours times the instance rate. Take the seconds saved from the report's medians (the 90th percentile tells what
the slowest workers would also save) and the rates from your own workspace's price list; this guide gives no figure
of its own because none transfers between workspaces. Take reduced dependencies first (it costs nothing), then a prebuilt
environment; weigh a pool or an image only when `submit_to_ready` or `ready_to_installed` is still large.

Serverless has no instance pools and no custom container image: only reduced dependencies and a prebuilt environment
apply to it. A pool and an image need classic compute, which per-job classic compute (spec 327) decides, and creating
either is a workspace change a person makes, never this tool. Confirm what each platform offers against the
workspace's current documentation before relying on it.

### A multi-node class for tasks that do not fit one node

A task that runs out of memory on a single-node worker fails at once, without a retry on the same compute (see
[Deterministic failures, suspect tasks and attempt budgets](#deterministic-failures-suspect-tasks-and-attempt-budgets));
its diagnosis names the way out: a larger size, a smaller slice, or a multi-node worker class. Such a class has one
on-demand driver and executor nodes, and runs one task at a time alone on all of them: a worker of the class is one
cluster with one queue worker, which claims one task at a time.

Route the task to the class by its declaration, as for any class:

```python
class Rebuild(Task):
    outputs = "rebuilt"
    ops = {"worker_class": "wide"}
```

Declare the class with the rates per node hour your project pays; bricksmith knows no price. Its cost per hour is the
driver's rate plus each executor's, and that sum enters the launcher's ceiling and the simulator:

```python
from bricksmith.runner.compute_class import MultiNodeClass, simulation_rates, with_classes
from bricksmith.runner.launcher import ClassPolicy, LauncherSettings
from bricksmith.runner.simulate import Settings, simulate

wide = MultiNodeClass("wide", executors=4, driver_rate_per_hour=2.0, executor_rate_per_hour=1.5, startup_seconds=300)
wide.cost_per_hour  # 8.0
settings = with_classes(LauncherSettings(20.0, {"default": ClassPolicy(90, 2.5, 6)}), [wide])
rates = simulation_rates({"default": 2.5}, [wide])  # {"default": 2.5, "wide": 8.0}
fixed = simulate(plan, observed, durations, Settings({"default": 6, "wide": 1}, rates=rates))
grown = simulate(plan, observed, durations, launcher=settings)
```

`MultiNodeClass.from_cluster("wide", cluster, driver_rate_per_hour=..., executor_rate_per_hour=...)` sizes the class
from a declared classic cluster (`load_settings(root).clusters["big"]`): its `num_workers` executors, or `max_workers`
for an autoscale range, since the ceiling must hold at the largest size. A single-node cluster has no executor and is
refused. Declare `spot_executors` on that cluster to keep the driver on demand and run the executors on spot capacity
(see [Classic job clusters](bundles-and-jobs.md#classic-job-clusters)).

The class is exclusive: `LauncherSettings` refuses a ceiling below the cost per hour of one of its workers, naming the
class and both numbers, since not one worker could ever start. Other classes keep their behavior; a ceiling too low for
them is refused only by the simulator, when no worker can start while work is pending.

A worker routes too: `run_worker(..., worker_class="wide")` claims only the tasks whose class is `wide`, and returns
once none of them is left unfinished, so a multi-node worker never takes a light task and a light worker never takes
the exclusive one. A worker without `worker_class` claims any task, as before, so give every worker its class when a
plan has a multi-node class. `ThreadWorkerPool(work, with_class=True)` calls `work(worker_id, stopped, worker_class)`
so the body can pass it on.

Free Edition has no classic compute: the class, its routing and its ceiling are proven with synthetic queues and in
the simulator, the cluster attributes against the bundle schema; a run on a multi-node cluster is **unproven** until
someone runs it on a workspace that has one.

### Routing a task to an accelerated engine only when it pays

An accelerated engine is a worker class that costs a multiple of the standard class's rate per hour. A task runs faster
on it only sometimes, so route by measurement, not by hand. Run a small, representative slice of the task on each class
(one recorded run per class, for example with `run apply` on each class's workers), then ask for the proposal:

```bash
bricksmith run engine-routing --standard-run "$STD" --accelerated-run "$ACC" --factor 2 --rate 3.6
bricksmith run engine-routing --standard-run "$STD" --accelerated-run "$ACC" --factor 2 --rate 3.6 --out routing.json
```

`--factor` is the accelerated class's rate per hour divided by the standard class's, and `--rate` is the standard
class's cost per hour: declare both from what your project pays, since bricksmith knows no price. The output is a table
with, per task, both durations, both costs and the decision.

* A task is proposed when the accelerated cost is below the standard cost, that is when the gain (standard seconds over
  accelerated seconds) exceeds the cost factor. Equal is not a gain.
* **Ceiling exception.** A task whose standard run exceeded its ceiling (measured from the other runs of the log, see
  [Task ceilings](#task-ceilings-and-a-single-writer-after-a-timeout)) and whose accelerated run finished within its own
  is proposed whatever the ratio, since the standard class cannot finish it. When both exceeded, nothing is proposed.
* A task that did not succeed in both runs is left out, with the reason.

The routing is a **reviewed declaration, never automatic**. The command previews by default; `--out FILE` writes the
proposal file and never overwrites one, and no task, plan or bundle is edited. To adopt a routing, put the printed line
into the task yourself, like any class routing:

```python
class Rebuild(Task):
    outputs = "rebuilt"
    ops = {"worker_class": "accelerated"}
```

With `--ceiling PER_HOUR --run RUN_ID --plan plan.json` the command also replays that recorded run in the elastic
simulator with and without the routing (the routed tasks take their measured seconds on the accelerated class, at the
standard rate times the factor) and says whether the routed replay costs no more. From Python,
`bricksmith.runner.engine_routing` gives `measure` (runs a slice through an executor you provide and starts no compute),
`from_runs`, `decide` and `compare`.

A small slice can mislead: measure a representative one, repeat it when the durations vary, and review the table before
declaring a class. This is proven with synthetic run logs; a measurement on a real accelerated engine is **unproven**
here.

## Per-task Spark resource metrics

`--spark-metrics` (or `run_plan(spark_metrics=SparkMetrics(spark))` from `bricksmith.runner.metrics`) gives each task
run a Spark job group of its own for all its attempts and adds one `spark` row to its report entry and its
`task_finished` event: task and run id, job group, attempts, seconds, executor `cpu_seconds` and `run_seconds`,
`input_bytes`, `output_bytes`, `shuffle_read_bytes`, `shuffle_write_bytes`, `memory_spill_bytes`, `disk_spill_bytes`,
and the `jobs` and `stages` that ran (skipped stages excluded). Concurrent tasks never mix their numbers: PySpark gives
each worker thread its own job group. A run log keeps the rows beside the durations the scheduler estimates from;
`rows_from_runs(read_runs(path))` reads them back, one per task run.

The numbers come from the driver's status tracker and its Spark UI REST API, so they need a classic `SparkContext`
with the UI on. On serverless compute or Spark Connect, or with the UI disabled, the row says `available: false` with
the reason in `note` and carries no numbers; collecting never changes a task's state. Jobs a task starts from threads
it creates itself are not attributed to it.

## In a task and in a job

A task receives a context with `read`, `read_external`, `read_state`, `write(name, data,
operation=None)` and, for a period task, `period`; writes go only to the task's own targets. A job task runs
`python -m bricksmith.runner.entrypoint --task <id> --no-upstream --env <name>`, with the same options
and the same explicit context as the CLI. A bundle job that holds a period task gets a `period` job parameter
(default empty: derive from today, each task's `lag`) and passes `--period {{job.parameters.period}}` to each of
its bricksmith tasks; run the job with `period=2026-03-31` or a `first..last` range to reprocess. The Spark/Delta table backend and the write strategies are described in [writes](writes.md).
