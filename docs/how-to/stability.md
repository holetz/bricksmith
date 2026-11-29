---
type: how-to
title: "Data stability"
description: "How to declare data-stability checks on tasks and read their dashboard-ready results."
resource: "src/bricksmith/monitor/**"
timestamp: "2026-11-28T18:00:00-03:00"
audience: both
authority: current
---

# Data stability

Data stability tells you, on every run, whether a table still looks like the data it was designed and validated on.
You declare it on the task that writes the table. After the write, the shared runner profiles the table period by
period and compares each period with a baseline. It judges every metric with a traffic light, a trend check and
persistence alerts, stores the results in six dashboard-ready tables, and applies the gate you declared: warn
(the default) or fail the task and block its dependents.

It shares its statistical core with [model monitoring](monitoring.md): bins (`BinSpec`), PSI, versioned references,
and the limits, trend and persistence modules in `bricksmith.monitor`.

The [end-to-end model flow](model-flow.md) declares data stability on the feature tables a model reads, with a fixed baseline over the development closings.

## Declare it on a task

```python
from bricksmith.tasks import OverwriteTable, StabilityMonitor


class SalesMonthly(StabilityMonitor, OverwriteTable):
    schema = {"sale_id": "int", "month": "string", "channel": "string", "region": "string", "amount": "double"}
    stability_period = "month"  # required: the column that splits the table into periods
    stability_exclude = ("sale_id",)  # never monitored (period, segments and weight never are)
    stability_segments = ("channel", ("channel", "region"))
    stability_baseline = {"kind": "fixed", "start": "2026-01", "end": "2026-03"}
    stability_gate = {"fail_on": ["red"]}  # default: warn only

    def build(self, ctx): ...
```

`StabilityMonitor` is a mixin: combine it with the base that writes the table (`OverwriteTable` here, or `Task`
for a task that writes its outputs itself); it never sets the kind. Every key below is an attribute prefixed
`stability_` (`limits` is `stability_limits`), and its value must be a literal, because tasks are discovered
statically. On a task with several outputs, `stability_output` names the one to watch. The full list of keys:

| Key | Default | Meaning |
|---|---|---|
| `period` | required | Column whose text value is the period (`2026-01`, `2026-01-31`, `202601`...). Periods sort as text. |
| `columns` | `"auto"` | `"auto"` infers bins from types; or a list of names; or a mapping name → bin configuration (as in `monitor fit`). |
| `exclude` | `[]` | A list of columns never monitored. A bare string is a plan error. |
| `segments` | `[]` | Columns (or lists of columns) whose values are also checked separately. The whole table is always checked. |
| `weight` | none | Numeric column: PSI uses weight shares, and `weight_change` is reported. |
| `baseline` | `fixed` | `fixed` (`start`/`end`, default the periods the bins were fitted on), `previous` (`lag`), `rolling` (`periods`, `min_periods`). `exclude: red` (default `none`) makes `previous` and `rolling` skip a period whose `volume_change` or `psi` was red in the segment and take the next eligible one. |
| `fit_periods` | `1` | Earliest periods the bins are fitted on when no fixed range is given. |
| `limits`, `column_limits` | see below | Per metric `{green, red, direction, center}` or `null` to disable; per column overrides. |
| `trend`, `trend_metrics` | window 12, min 6 points, 2σ/3σ; `psi`, `volume_change` | Prediction-interval trend check (see the trend check under [Metrics and default limits](#metrics-and-default-limits)); `false` disables it. |
| `trend_directions` | `row_count` and `mean` both, `null_rate` and `unseen_rate` higher | Per metric `higher`, `lower` or `both`: the direction of the trend check for a metric without limits. A limit's own direction wins. |
| `persistence` | yellow 3, red 2, close after 3 greens, recurrence 12 | When an alert opens, escalates and closes; `immediate_red` opens on one red. |
| `gate` | `{fail_on: [], on_error: "warn", periods: "latest"}` | `fail_on` takes `red`, `yellow`, `critical`, `alert`; `on_error` takes `warn` or `fail`; `periods` takes `latest` or `profiled` (see [Backfills and reprocessing](#backfills-and-reprocessing)). |
| `notify` | none | Delivers opened, escalated and recurred alerts through the run's notifier: `true`, `false` or `{on, min_severity, digest, top, remind_after, material_change}`. See [Notifications](#notifications). |
| `noise` | none | A noise budget for new alerts: `{max_alerts_per_run, fdr}`. See [Incidents and the noise budget](#incidents-and-the-noise-budget). |
| `owner`, `domain`, `criticality` | none, none, `medium` | Who answers for the dataset and how much it matters (`low`, `medium`, `high`, `critical`). They are stamped on the run rows and on every alert and digest event, to [route and filter by responsibility](#downstream-suppression-ownership-and-routing). They never change a judgment. |
| `suppress_downstream` | `true` | Silences the notifications of an incident caused upstream in the same run; `false` labels it but still notifies. |
| `cadence`, `expected_by` | `none`, `0` | Expected period cadence (`day`, `week`, `month`) and the whole days after a period ends by which its data is due. See [Cadence](#cadence-late-periods-and-gaps). |
| `settle_periods`, `settle_days` | `0`, `0` | The latest N periods, or the periods ending within N days of `as_of`, are still receiving data: judged and shown, never a baseline, trend history, alert or gate input. `settle_days` needs a `cadence`. |
| `min_rows` | `30` | Below this, distribution metrics are `insufficient_volume` (volume metrics still judge). |
| `psi_limits` | `sample_size` | `sample_size` raises the PSI limits to the sampling-noise floor of the sample sizes; `fixed` judges the declared limits as they are. See [Small samples](#small-samples-and-psi). |
| `min_rows_per_bin` | `10` | A distribution metric needs `max(min_rows, min_rows_per_bin × bins)` rows, else it is `insufficient_volume`. `0` turns the per-bin rule off. |
| `psi_smoothing` | `epsilon` | `epsilon` floors empty bin shares; `laplace` adds one count to every bin of both sides before the shares are taken. |
| `refresh_periods` | `1` | The latest N periods are profiled again on every run (late or corrected data). |
| `max_periods`, `max_segments` | `36`, `50` | Computation window and the most frequent segment values kept per segment set, ranked over every period the run loads (see [Profiles](#what-happens-in-a-run)). |
| `rules` | `[]` | [Limit rules](#limit-rules): an inline list, or the path of a TOML or JSON file, that picks limits or marks segments informational per dataset, column, segment, metric and date. A rule's `metric` must be a stability metric. |
| `auto_columns` | `freeze` | With `columns: "auto"`, `freeze` keeps the monitored columns of the fitted binning and alerts on a changed schema; `extend` fits a new binning version when the table's columns or types change. See [Schema drift](#schema-drift). |
| `scope`, `prefix`, `dataset` | output's schema, `stability_`, output name | Where the tables live and how the dataset is named. |
| `epsilon` | `1e-4` | Floor of a bin share in PSI and CSI. Must be a finite number greater than 0. |
| `inference` | 10 bins, >20 distinct = numeric, 20 categories, >1000 text values skipped, exact-zero bin | Options of `"auto"`. |

**Migration: stricter declaration checks.** Three declarations used to pass plan and misbehave at run time. They
now fail plan with `invalid_stability`:

- a rule whose `metric` is not a stability metric, inline or in a rules file (for example `"PSI"` or
  `"mean_shfit"`). Such a rule never matched, so its limits never applied. The error lists the known metrics;
- an `exclude` given as a string (`stability_exclude = "sale_id"`). It was read letter by letter, so the column was
  still monitored. Write `stability_exclude = ("sale_id",)`;
- an `epsilon` of `0`, a negative value or a non-finite one. With `0`, every PSI or CSI with an empty bin failed
  at run time. Remove the key to use the default `1e-4`.

Model monitoring applies the same `epsilon` bound.

`"auto"` uses quantile bins (with a separate bin for exact zeros) for numeric columns with many distinct values.
Other numeric, text and boolean columns are categorical. Dates, timestamps, binary and complex types, constant
columns and text with very many values are skipped. The reason for each skip is stored on the binning row.

## Schema drift

The binning is frozen per configuration, so a column added later is never profiled and a dropped one used to fail
the run. Every run now stores the table schema (a JSON list of `[column, type, nullable]`, in the `schema` column of
`stability_binnings` for the schema a binning was fitted against, and of `stability_runs` for the schema each run saw)
and judges the drift of the latest period of the window:

- `schema_change` (table level, value = columns added, dropped or retyped, listed in `reason`) is compared with the
  schema the active binning was fitted on, so a frozen binning keeps reporting an unmonitored new column. The run that
  fits a new version compares with the binning it replaces. Binnings stored before this feature have no schema: the
  last run's schema is the reference until a new version is fitted. Columns in `exclude` are ignored, and nullability
  is recorded but not compared.
- `missing_column` (per column, value 1) reports a monitored column that is no longer in the table, in the pure and
  the Spark engine alike, instead of failing the run or profiling 100% nulls. The column leaves the profile of that run,
  and a run where it is back reports it once at 0 so its alert closes. A missing period, weight or segment column, or a
  table without any monitored column, still fails the run.

Both are ordinary results: default limits are `higher: 0 / 2` for `schema_change` (one or two changed columns are
yellow, more are red) and `higher: 0 / 0` for `missing_column`; override them with `limits` or `column_limits`, switch
one off with `null`, and use `gate.fail_on` to fail the task. Their alerts open on the first flagged run
(`yellow` and `red` of `persistence` do not apply to them) and close after `close_after` clean runs.

`auto_columns: extend` (only with `columns: "auto"`) hashes the table's non-excluded columns and types into the binning
fingerprint: when they change, the next run fits a new binning version on the latest `fit_periods` periods (the earliest
ones may predate the new column), unless the baseline is a fixed range. The `schema_change` result of that run says which
columns were absorbed. Like any refit, the new version profiles and judges every period of the window at once.

## Shape, duplicate keys and distinct counts

PSI floors a vanished low-share category at its epsilon and does not see a shifted tail around an unchanged mean.
Every run therefore also judges the shape of each column from the **stored bins** (no extra scan):

- `vanished_rate` (categorical): the baseline's share of rows in categories the period no longer has. Removing a 2%
  category is yellow with the default `higher: 0.01 / 0.05`.
- `js_distance` (categorical): Jensen-Shannon distance of the two share vectors, 0 to 1 (`higher: 0.10 / 0.20`).
- `p05_shift`, `p50_shift`, `p95_shift` (numeric): the quantile moved, over the baseline standard deviation
  (`both: 0.25 / 0.50`). The quantiles are interpolated from the bins, so they are approximations bounded by the bin
  width; the outer bins sit at the fitted range's edge.
- `wasserstein` (numeric): approximate Wasserstein distance of the bin shares over the baseline standard deviation
  (`higher: 0.10 / 0.25`).

Two metrics need a scan and are opt-in. Declare the grain with `keys` and the identifiers whose cardinality matters
with `distinct` (cost grows with the columns listed):

```yaml
stability:
  period: month
  keys: [order_id, line_no]
  distinct: [customer_id]
```

- `duplicate_key_rate` (table): `1 - distinct key tuples / rows` of the period (`higher: 0.01 / 0.02`). A partly
  duplicated load turns it red while `volume_change` barely moves.
- `distinct_count` (per `distinct` column, no limits) and `distinct_change` (`both: 0.20 / 0.50`): the distinct values
  against the mean of the baseline periods.

Both engines count the `keys` exactly, so `duplicate_key_rate` agrees; Spark counts each `distinct` column with
`approx_count_distinct` (relative error around 5%), so keep `distinct_change` limits above that noise. The statistics are stored as `profiles` rows whose `column` starts with `~` (`~keys`,
`~distinct:<column>`) and cover the whole population (segment `(all)`) only. Like any metric they take `limits`,
`column_limits`, `rules` and `trend_metrics`; set a limit to `null` to switch one off.

## Small samples and PSI

Between two samples of the same population, PSI is not zero: it is about `chi2(bins - 1) × (1/n + 1/m)`, with `n`
the rows of the period and `m` the rows of the baseline. A fixed limit of `0.10` or `0.25` is therefore crossed by
noise alone in small segments (in a simulation with 10 bins and no real change, 30 rows against 90 turn red most of
the time and 100 against 300 turn yellow or worse more than half of the time).

With `psi_limits: sample_size` (the default) the yellow limit of `psi` and `revision_psi` is
`max(declared, chi2(0.95, bins - 1) × (1/n + 1/m))` and the red limit uses `chi2(0.99, …)`, so a PSI is colored only
when it is both practically large and distinguishable from sampling noise. The limits that judged a row are stored
in its `green_limit` and `red_limit`. On large tables the floor is tiny and the declared limits keep applying; the
floor never lowers a limit and applies to every limit source (defaults, `column_limits` and rules).
`min_rows_per_bin` also reports `insufficient_volume` when the expected rows per bin are too few, and
`psi_smoothing: laplace` removes the inflation that empty bins cause in small samples.

**Migration.** Existing declarations get the new defaults: small segments that used to turn red by noise are now
green or `insufficient_volume`. To keep the previous behavior, declare `psi_limits: fixed` and
`min_rows_per_bin: 0`. [Model monitoring](model-monitoring.md) accepts the same three keys for its `psi`, `csi`, `grade_psi` and
`exclusion_psi`, but keeps `fixed`, `0` and `epsilon` as its defaults, so its existing results do not change.

## What happens in a run

1. **Plan.** The plan lists the five stability tables of the task as declared `merge` targets, so plan review and dry
   runs show every write. There are no hidden writes. An invalid declaration is a plan error (`invalid_stability`).
2. **Binning.** The task's output is read back through the run's table I/O. The active binning is the latest version
   fitted with the same bin-relevant configuration. Otherwise a new version is fitted once and frozen. Bins are never
   refitted per run, because moving quantiles produce false drift.
3. **Profiles.** Periods without a stored profile, plus the latest `refresh_periods`, are profiled. Each profile
   holds counts, weights and per-bin value sums and squares, per period, segment, column and bin. Older periods
   come from the stored profiles, so the table is not rescanned. The kept segments of each segment set are the
   `max_segments` most frequent values over every period the run loads (the window and the history its baseline
   reads), not only the periods it profiles, so the set does not change with `refresh_periods`. A segment that
   already has stored profiles in those periods stays kept even when it falls out of the top, so the set can exceed
   `max_segments` until its history leaves the window. A kept segment with no rows in a profiled period after its
   first period gets profile rows at zero, so a segment whose volume collapses or vanishes is still judged
   (`volume_change` down to -1). A segment that newly enters the top starts with `no_baseline`; its earlier periods
   are not profiled again.
4. **Results.** Every period of the window is judged against its baseline. Results are written for new periods, or
   for the whole window when limits, baseline, trend or persistence changed.
5. **Alerts.** Status histories are replayed into alerts. A replay produces the same `alert_id`, an open alert whose
   opening left the window, or opened inside it before the window's red run, is carried (see Persistence), a closed alert
   stays closed while the judgment is unchanged, and other stored alerts it no longer produces become `superseded`.
6. **Gate.** The gate is evaluated on the latest period (or on every period profiled in the run with `gate.periods`). A failing gate marks the task `failed` with error code
   `stability_gate`, and its dependents become `blocked`. The output itself is already published: the gate protects
   downstream tasks, it does not roll back. The task result (`--json` reports and `task_finished` events) carries a
   `stability` summary, and the text summary prints one line per checked output.

Dry runs and failed tasks skip the check. Stability writes to a shared table are serialized per process and retried
on concurrent-modification conflicts.

## Cadence, late periods and gaps

Without a `cadence`, periods are whatever text values the table holds, and a latest period that never arrives is
invisible. Declare `cadence` (`day`, `week` or `month`) and the check reads the periods as dates (the same formats as
`period_date`; a table whose periods are not dates is refused) and compares them with the calendar:

- A period is due once `as_of` is after its end plus `expected_by` days. `as_of` is the `as_of` argument of the check
  (`bricksmith stability check --as-of 2026-04-10`), by default the date of the run.
- `period_missing`: a due period between the first data period and the expected latest one has no rows. It is
  written in the text format of the data (`2026-02`, `202602`, `2026-02-01`).
- `period_late`: the expected latest period has no rows. It becomes the check's latest period, so the gate counts it.
- Both are table-level results (`segment` and `column` empty), value `1`, red. Limits can be overridden under
  `limits` like any metric. When the period arrives later, its stored result is rewritten green.
- Results carry `baseline_gap`: the number of calendar periods without rows between the earliest baseline period and
  the judged period. `previous` and `rolling` baselines already pick among the periods that exist, so they skip the
  gap; `baseline_gap` says that they did.
- Results carry `settling`. A settling period is judged and shown, but is never a baseline period, never enters a
  trend history, opens no alert and is not counted by the gate. `settle_periods` marks the latest N periods and
  `settle_days` the periods ending within N days of `as_of`.

```python
stability_period = "month"
stability_cadence = "month"
stability_expected_by = 5
stability_settle_periods = 1
```

The quality freshness check stays the tool for row-level timestamps.

## Notifications

Stored alerts can also be delivered through an [`AlertNotifier`](operations.md). Pass the notifier to the run:

```python
run_plan(plan, ..., notifier=AlertNotifier([my_adapter]), notify=True)
```

`notify` on `run_plan` is the project default; a task's `stability.notify` replaces it (`false` turns it off for
that task). Both take `true` (every transition), `false`, or `{on: [opened, escalated, recurred], min_severity:
warning|critical}`. With a notifier but no `notify` anywhere, nothing is sent.

Each alert that **opened**, **escalated** from warning to critical or **recurred** becomes one `statistical_alert`
event whose dedup key is `stability:<dataset>:<alert_id>:<transition>`. Events are derived by comparing the replayed
alerts with the ones stored before the run, so replaying unchanged data sends nothing, and a sliding window that
drops the opening period of an open alert keeps its `alert_id` and sends nothing either. Delivery happens after the
rows are stored, never raises, and cannot fail the task or change the gate; `bricksmith stability check` does not
deliver.

### Digest and re-notification

`notify: {digest: true, top: 5}` sends **one** `statistical_alert` per dataset run instead of one per alert: it lists
the run's incident and its `top` causes, and carries the per-alert dedup keys in `details.alert_keys`. The digest key,
`stability:<dataset>:digest:<hash of those keys>`, is stable, so replaying unchanged data sends nothing. Per-alert
delivery stays the default; the digest is opt-in.

An open alert that did not change is never sent again. Two options re-notify one that stays open, both off by
default: `remind_after: N` sends a `reminded` event each time the alert's flagged periods reach a multiple of `N`,
and `material_change: R` sends a `changed` event when its last value moved by at least the relative amount `R`
since the stored open row. Escalation always counts.

## Incidents and the noise budget

One bad load turns many columns and segments red at once. Every check derives an **incident** per dataset and period
from the alerts still open: `CheckResult.incident` (and the `incident_id` of the run summary) holds the alerts ranked
by severity and by how far their series is beyond its red limit (or, for a trend alert, beyond its red deviation),
the segments and columns ranked by their summed scores, and the bins of the latest period ranked by the stored
`contribution`. Incidents are derived, not stored: the per-alert rows stay the source of truth.

`noise: {max_alerts_per_run: N, fdr: Q}` limits the alerts that **open** in one run (stored open alerts are never
filtered). With `fdr`, a new warning-severity trend alert opens only when Benjamini-Hochberg at level `Q`, over the
two-sided or one-sided normal p-values of every trend deviation of the latest period, counts its series as a
discovery; critical alerts are never filtered. `max_alerts_per_run` then keeps the new alerts with the highest
severity and score. The run summary reports how many alerts the budget suppressed. Declaring `noise` changes which
alerts exist, so it re-judges the window like any other judgment change.

When alerts were closed with a typed resolution, the run summary and the incident also report the **false-positive
rate per rule** (`false_positive` closures over all closures of the rule's series) to drive limit tuning.

## Downstream suppression, ownership and routing

A broken source turns every table derived from it red. Inside one run the runner remembers, per task, the red
incident it left (an open incident with a red result in its latest period) and the dataset where the problem
began. A task that reads from such a task, directly or through other tasks, and has an incident of the **same
period** gets that incident labeled `upstream:<dataset>` (`CheckResult.incident.upstream`, `upstream` on the
outcome, the run row and the alert rows). With `suppress_downstream` (the default) its per-alert and digest
notifications are not sent and the run message says how many were silenced; results, alerts and the incident stay
stored and visible, and the gate is unchanged. The label never drops anything: an independent problem of the
downstream table is still an alert, only its notification is held. Only tasks of the same plan and run are known:
nothing is read across runs. Set `suppress_downstream: false` on a task to keep notifying while labeling.

Each incident also carries a **severity score** for ranking, stored as `severity_score` on the incident and the run
row: the summed exceedance of its causes, times the largest number of flagged periods of an open alert, times the
criticality weight (`low` 1, `medium` 2, `high` 3, `critical` 4), times the number of distinct alerted columns.

`owner`, `domain` and `criticality` ride in the `details` of every alert and digest event, and the
`stability_datasets` view lists the latest of each per dataset, so dashboards can filter by responsibility. To route
alerts, give the notifier routes:

```python
from bricksmith.ops.notify import AlertNotifier, AlertRoute

notifier = AlertNotifier(
    [slack, pager],
    routes=[AlertRoute("slack", owners=("sales",)), AlertRoute("pager", min_criticality="high")],
)
```

An adapter named by at least one route receives only the alerts one of its routes matches (a route with no `owners`
or `domains` matches any; `min_criticality` is a floor). An adapter without a route receives everything, as before.

## Backfills and reprocessing

A backfill or a correction of an older period is invisible to a run: only periods without a stored profile and the
latest `refresh_periods` are profiled, so the stored profile, results and alerts of the older period stay stale.
Name the rewritten periods instead of raising `refresh_periods` for every run (which rescans the table each time):

```bash
bricksmith stability reprocess --config stability.json --table catalog.schema.sales --dataset sales \
  --periods 2026-01..2026-03 --state stability-state.json   # a list (a,b) or an inclusive first..last range
```

`check(data, config, store, dataset=..., run_id=..., reprocess=["2026-01..2026-03"])` is the same input in the API.
The named periods are profiled again together with the declared refresh range, the whole window is judged again
and the alerts are replayed (an alert the new data no longer produces becomes `superseded`; notifications still
fire only for real transitions). A period that is not in the data, or lies outside the `max_periods` window, is an
error: the window bounds how much of the table a reprocess may rescan, and the run message reports how many periods
were profiled. With `revision` on, each reprocessed period is compared with its first publication like any
re-profiled period.

When the runner rewrites a range, pass it to the run and every task that declares `stability` profiles again the
periods it has (the ones it lacks are ignored, so one request can serve several datasets):

```python
run_plan(plan, project_root=root, execution=execution, table_io=io, reprocess=["2026-01..2026-03"])
```

`gate.periods: profiled` makes the gate count the red (and yellow) results of every period profiled in this run,
not only the latest, so a reprocessed older period that turns red fails the task. The default `latest` is
unchanged. `stability_runs.periods_reprocessed` records the reprocessed periods of a run (empty when none).

## Judgment history

The results, alerts and runs tables are merged on their keys: a reprocess, a refresh or a judgment change
overwrites what was reported before. To answer "what did the monitor say about 2026-03 when we published it?",
declare `history: true`. Two append-only tables are added, written the same way as `stability_revisions`:

```python
stability_period = "month"
stability_history = True
stability_history_periods = 12
```

- `stability_results_history` holds, for every run, the results that run emitted, plus `judged_at` (the run's
  start), `judgment_fingerprint` (the judgment version: the declaration and the human actions that decided the
  colors) and `data_version` (the Delta version of the monitored table the run read; empty when it cannot be read).
  The key includes `run_id`, so a backfill or a limits change adds an evaluation instead of replacing one. A judgment
  is identified by period, run, judgment version and data version.
- `stability_alert_events` records alert transitions: `opened`, `escalated`, `closed`, `superseded` and
  `action_applied` (once per human action, with its `action_id` and `resolution`). A replay that changes nothing
  writes nothing, and the rows feed response-time measures next to `stability_alert_response`.

`history_periods` (default 0, every emitted period) limits each run to appending the history of the most recent N
periods of its window. It bounds the growth per run; nothing already written is deleted.

Read the judgment that stood at a date with the as-of query. A view cannot take a date, so it is generated on
demand: per period, segment, column and metric, the latest judgment made up to that date.

```python
from bricksmith.monitor.stability.tables import as_of_statement, results_as_of

sql = as_of_statement("catalog.schema", "2026-03-31")  # a date covers its whole day; a UTC datetime also works
rows = results_as_of(history_rows, "2026-03-31")  # the same rule over rows in memory
```

## Human actions

Alerts are rebuilt on every run, so what people decide about them lives in the append-only `stability_actions`
table. Record a decision with `bricksmith stability action`:

```bash
bricksmith stability action --dataset orders --alert-id <alert_id> --action risk_accepted \
  --reason "known migration drift" --author ana --valid-until 2026-12-31 --scope catalog.schema
```

The command prints the `INSERT` statement to run (or appends the row to a `--state` file). The actions are:

- `analysis` records who is looking at the alert and changes nothing else;
- `risk_accepted` keeps the alert out of the gate and out of notifications until `--valid-until` (inclusive); the day
  after, it counts again while the action stays visible;
- `closed` takes the alert out of the gate and requires a `--resolution`: `fixed`, `expected`, `new_normal` or
  `false_positive`.

The latest action of each alert wins. Stored alerts keep their automatic state; the run folds the actions into the gate
counts and the notifications on the run date, and the message reports how many alerts are accepted. Actions enter the
judgment fingerprint, so a new decision re-judges the window and a replay stays deterministic. Resolutions are stored
and counted by `stability_false_positive_rate`; their effect on baselines belongs to period marks, below.

## Period marks

Actions decide about alerts; a **mark** decides about a period: a known event (a migration, a campaign, a one-off
load) or a permanent change. Marks live in the append-only `stability_marks` table. Record one with
`bricksmith stability mark`, cancel it with `unmark` and list what is in force with `marks`:

```bash
bricksmith stability mark --dataset orders --period 2026-03 --mark excluded \
  --reason "migration backfill" --author ana --scope main.monitoring
bricksmith stability unmark --dataset orders --period 2026-03 --reason "reprocessed" --author ana --state state.json
bricksmith stability marks --state state.json --as-of 2026-04-01
```

The commands print the `INSERT` statement to run (`--scope`) or append the row to a `--state` file. The marks are:

- `accepted` keeps the period's values and colors, labels the results (`mark`, `mark_reason`) and keeps them, and the
  open alerts whose last period they cover, out of the gate and notifications. It may be narrowed with `--segment`,
  `--column` or `--metric`;
- `excluded` keeps the period out of every trend history and every `previous` or `rolling` baseline of the others;
- `regime_change` declares a new normal: the trend history is emptied at that period and a `previous` or `rolling`
  baseline never reaches before it, so the period after a level shift is judged green once `min_points` periods exist;
- `invalid` marks a period being reprocessed: its results are `informational` and it is kept out of everything, like
  `excluded`, until unmarked.

`excluded`, `regime_change` and `invalid` hold for the whole period and take no selector. `--valid-until` (inclusive)
bounds any mark; a reason and an author are required, so an `accepted` mark cannot hide a problem silently. The latest
row of each selector wins; the run reads the marks of the periods it loads and enters the marks in force into the
judgment fingerprint, so a new mark, an `unmark` or an expiry re-judges the window and a replay stays deterministic
(`backtest` reads them too). `stability_active_marks` lists the marks in force for dashboards.

## Revision reliability

Re-published history (late loads, corrections) silently changes numbers that were already reported. Declare
`revision: true` to compare each period with its **first publication**, the profile the monitor stored the first
time it saw the period:

```python
stability_period = "month"
stability_revision = True
stability_refresh_periods = 3
```

The first publication goes to one extra table, `stability_revisions`, written once per period and never rewritten.
Periods that already had stored profiles when `revision` was switched on are snapshotted from those stored rows. At
every run, each period of the window that was re-profiled is compared with its snapshot, per segment, and the results
join `stability_results` with `baseline_kind = revision` and `baseline_label = first publication`. They are judged by
`limits`, `column_limits`, rules, `min_rows`, persistence alerts and the gate exactly like the other metrics.

A revision is visible only while the period is re-profiled. `refresh_periods` (default 1) must cover how far back
history can be republished, or a late change to an older period goes unseen. Snapshots belong to one binning
version, so a refit compares from its own first observation.

A period that was published and then **emptied** is a revision too. When a period with a first-publication snapshot
lies inside the refresh range (the `refresh_periods` most recent periods of stored history, the latest included
even if it vanished) and the data no longer has rows for it, each snapshotted segment gets
`revision_row_change = -1.0`, judged by the configured limits like any revision result, and the period's current
profile is replaced by zero-count rows of the run. When the vanished period is the newest one, it is the latest
period of the run, so its red results count for the gate. Periods older than the refresh range are not judged.

The revision run **reports** the emptied period in full: `row_count` is 0 and its other metrics are recomputed, so
`stability_results`, the `latest` view and `dataset_status` never keep the stale first-publication count. Its
zero-count profile is **never a baseline** for another period under the `previous` and `rolling` baselines: they skip
it and take the next eligible period, so an untouched period is judged the same with `revision` on or off. The
`fixed` baseline is unchanged. The check reads stored profiles, not the Delta history
of the table, so it works on every engine.

## Metrics and default limits

| Metric | Per | Value | Default limits |
|---|---|---|---|
| `psi` | column | Σ (q − p) ln(q / p) over bins, shares floored at 1e-4 | higher: 0.10 / 0.25 |
| `null_rate`, `null_rate_delta` | column | share of nulls; difference from baseline | delta higher: 0.05 / 0.15 |
| `unseen_rate`, `unseen_rate_delta` | column | share outside the fitted bins (new categories, values below/above the range) | delta higher: 0.05 / 0.15 |
| `mean`, `mean_shift` | numeric column | mean of non-null values; (mean − baseline mean) / baseline std | shift both: 0.25 / 0.50 |
| `row_count` | table | rows in the period | none |
| `volume_change` | table | rows / mean baseline rows per period − 1 | both: 0.20 / 0.50 |
| `weight_change` | table | same, with the weight column | both: 0.20 / 0.50 |
| `revision_row_change` | table | rows now / rows at first publication − 1 (only with `revision`) | both: 0.01 / 0.05 |
| `revision_psi` | column | PSI of the period's bin shares against its first publication | higher: 0.05 / 0.10 |
| `schema_change` | table | columns added, dropped or retyped since the binning was fitted | higher: 0 / 2 |
| `missing_column` | column | 1 while a monitored column is absent (0 when it returned) | higher: 0 / 0 |
| `revision_mean_shift` | numeric column | (mean − first-publication mean) / first-publication std | both: 0.10 / 0.25 |
| `vanished_rate` | categorical column | baseline share of rows in categories absent from the period | higher: 0.01 / 0.05 |
| `js_distance` | categorical column | Jensen-Shannon distance between the bin shares | higher: 0.10 / 0.20 |
| `p05_shift`, `p50_shift`, `p95_shift` | numeric column | quantile (interpolated from bins) minus baseline, over baseline std | both: 0.25 / 0.50 |
| `wasserstein` | numeric column | approximate Wasserstein distance over baseline std | higher: 0.10 / 0.25 |
| `duplicate_key_rate` | table | 1 − distinct `keys` tuples / rows (only with `keys`) | higher: 0.01 / 0.02 |
| `distinct_count`, `distinct_change` | `distinct` column | distinct values; change against the baseline mean | change both: 0.20 / 0.50 |

Bounds are inclusive. With `higher`, a value up to `green` is green, up to `red` is yellow, and above `red` is red.
`lower` mirrors this, and `both` judges the distance from `center`. Values that cannot be judged get an explicit
state instead of a color: `no_data`, `insufficient_volume`, `no_baseline` or `no_rule`. Their rank is -1, so they
never count as green.

**Trend check.** The trend check fits a least-squares line through the last `window` colored values of a series (at least
`min_points`) and extrapolates it one period. The current value is standardized by the **prediction standard error**
`s * sqrt(1 + 1/k + (k - x̄)² / Sxx)`, which carries the uncertainty of the fitted line itself, and judged against
**Student-t quantiles** with `k - 2` degrees of freedom. `yellow` and `red` stay sigma-equivalents (default 2 and 3):
each is the normal tail probability it implies (about 95.4% and 99.7% two-sided), turned into the t quantile for the
window at hand, so pure noise flags at the nominal rate for any window size.

| Key | Default | Meaning |
| --- | --- | --- |
| `min_abs_change` | `0` | A departure at most this large (original scale) is never yellow or red. |
| `min_rel_change` | `0.01` | A departure at most this fraction of the expected value is never yellow or red. |
| `transform` | `none` | `log` fits `log1p` of the values, so multiplicative growth is a straight line. |
| `fit` | `ols` | `theil_sen` (median of the pairwise slopes) or `huber` (Huber-weighted least squares) resist outliers in the history; both are computed in the library without extra dependencies. `theil_sen` is the recommended robust choice. |
| `scale` | `std` | `mad` uses 1.4826 times the median absolute deviation of the residuals instead of their standard deviation, so one past spike does not widen the band. |
| `exclude` | `red` | Which judged values stay out of the trend history: `red` drops periods whose light or trend was red, `flagged` also yellow, `none` keeps all. The values are still stored and reported. |
| `season` | `0` (off) | A season length `>= 2` (12 for monthly, 7 for daily). The line and additive seasonal effects (mean of the detrended values of each phase, median for a robust `fit`) are fitted together and the expectation adds the effect of the phase being judged; `transform: log` makes it multiplicative. It needs two observations in every phase: below that the plain line is used and `trend_model` says `line:insufficient_history`. The history read is `max(window, 2 * season)` periods; use `window` of three cycles to survive an excluded period. |
| `per` | `period` | `business_day` trends `row_count` divided by the number of business days of its period (day or month periods), so a short month with the same per-day volume is green. |
| `calendar` | Saturday and Sunday, no holidays | With `per: business_day`: `{"weekend": [5, 6], "holidays": ["2025-12-25"]}`, weekday numbers from Monday 0 and ISO dates. The library ships no holiday list. |
| `drift` | `none` | `cusum` (Page, k = 0.5, h = 5) or `ewma` (lambda = 0.2, 3-sigma limit) over the standardized deviations of every judged period, in the direction the metric calls worse (both sides for `both`). Fills `drift_status` (`green` or `red`) next to the point check. |
| `change_point` | `false` | Searches the same deviations for a level shift (an exact penalized least-squares segmentation, BIC penalty). `change_point_suggested` is true while the latest change point leaves at least two periods and moves the level in the worse direction: confirm it as a regime change instead of living with alerts for a whole window. |

A flat history has no spread: the deviation is stored empty (never infinite) and the point is red only when it
exceeds the floor. The result also carries `trend_sigma` (the prediction standard error in the fitted scale) and
`trend_lower` / `trend_upper` (the red-level interval, in the original scale) so a dashboard can draw the band.
The trend history of a period at the start of a rewritten window is seeded from the stored results of the `window`
periods before it, so a re-judged window gives the same trend status as the first judgment.

**Seasonality, calendar and sustained shifts.** A straight line flags every seasonal peak: with `season: 12` the expected
December of a monthly table is green and a real December break is red, and `trend_model` records what was fitted
(`line`, `seasonal` or `line:insufficient_history`, with `+business_day` when `row_count` was divided by business
days; `trend_expected` is then per business day). While the history is shorter than two cycles a peak judged by the
fallback line never excludes its period from the history (only its light does), so the first cycles do not hide the
seasonal pattern from the model. A series with a gap (a segment absent in some period) should be contiguous, because the
phase is the position in the series. `drift` and `change_point` are reported, not alerted: they never open an alert by
themselves. A point rule needs about 44 periods on average to signal a 1σ shift; CUSUM and EWMA need about 10 at a
similar in-control run length. The detectors read deviations from the adaptive line, so they flag a sustained
departure the line keeps lagging (accelerating growth, a repeated same-sign miss); a step the line absorbs within a few
periods is what `change_point_suggested` is for. `per`, `drift` and `change_point` belong to the stability monitor; the
model monitor takes `season` and rejects the others.

**Anomalous periods.** With `exclude: red` a red spike no longer enters the history, so it cannot mask a later jump
(a clean history flagging a 5.3σ jump kept reporting it green after one earlier spike). The caveat: a genuine permanent
level shift stays red until a human declares a regime change, because the new level is never added to the history. The
same rule runs for the stored history that seeds a rewritten window, and for the model monitor's trend.
`baseline.exclude: red` applies the idea to `previous` and `rolling` baselines. Periods marked by a human (a separate
capability) plug into the same path through the `excluded` input of `compute`.

**Migration note.** The trend judgment changed, so the judgment fingerprint changes: the first run after upgrading
re-judges the whole window once, supersedes the alerts the old statistic opened, and adds the three band columns
to `stability_results` through table evolution. Expect fewer `trend` alerts.

The trend needs a direction but not traffic-light limits. A metric with limits is trended in the direction of its
limits; any other metric in `trend_metrics` (`row_count`, `mean`, `null_rate`, `unseen_rate`) is trended in its
`trend_directions` entry or default. Its light stays `no_rule`, its `trend_status` is filled and a red trend opens a
`trend` alert (never a persistence alert). A `trend_metrics` entry with no direction is a plan error. Absolute counts
are the natural series for a trend, since a fixed limit does not generalize across tables. With a `fixed` baseline the
trend on `volume_change` equals the trend on `row_count` (the change is an affine function of the count), so prefer
`row_count` with a `rolling` or `previous` baseline.

**Persistence.** `yellow` consecutive yellow-or-worse periods open a warning. `red` consecutive reds open a
critical alert, or escalate an open warning to critical. Severity never goes down. `close_after` greens close the
alert, and suppressed periods neither count nor break a run. An alert that reopens within `recurrence` periods is
flagged. A red trend check opens a `trend` alert.

An open alert whose opening period has left the window is carried: the replay resumes it before the first period of
the window, so it keeps its `alert_id`, escalates and closes on the window's statuses even when the window alone would
not open it. Because the replay only sees the window, keep `close_after` and `red` at or below `max_periods`: a longer
streak can never complete inside the window, and a carried alert would then stay open.

The same holds for an open alert that opened inside the window when its red run began before the window and the
window alone no longer reproduces it (a sliding window of `red` reds): it is carried from its opening period instead
of being superseded, so it closes after `close_after` greens.

A closed alert whose opening period has left the window stays closed, and so does any closed alert while the
judgment (limits, baseline, trend or persistence) is unchanged: the replay can no longer re-judge it, so it is
never marked `superseded` and stays in the open and closed alerts. A changed judgment re-judges the window. Recurrence spans the window too: an alert that
opens within `recurrence` periods of the last stored close of the same metric, column, segment and kind is flagged
and notified as `recurred`. The distance counts the periods of the checked table between that close and the window,
so pass the whole table, not only the window.

## Limit rules

`limits` and `column_limits` give one set of limits per metric (and column). When a segment is informational, a
column is naturally volatile or one dataset needs stricter bounds, declare **rules** instead of scattering overrides
in code. Rules are reviewable data: an inline `rules` list, or the path of a project file that git versions.

```toml
# monitoring/rules.toml
[[rules]]
id = "sales-psi-strict"      # reported on every result row it judges
version = 2                  # the highest version wins a tie
dataset = "sales_monthly"    # selectors: dataset, column, segment, metric (absent = any)
metric = "psi"
valid_from = "2026-01-01"    # inclusive ISO dates, compared with the period's date
limits = { green = 0.05, red = 0.10 }

[[rules]]
id = "pilot-channels"
informational_segments = ["channel=pilot"]   # or controlled_segments = [...]: every other segment is informational
```

```python
stability_period = "month"
stability_segments = ("channel",)
stability_rules = "monitoring/rules.toml"
```

- **Path base.** A relative rules file path resolves against the project root (the `--project` of the plan and run
  commands), not the working directory, so plan build and a worker running elsewhere read the same file. An absolute
  path is used as given. Without a project root (the standalone `stability check` command) it resolves against the
  working directory.
- **Specificity.** Among the rules that match a result, the highest score wins: a set `dataset` scores 4, `segment` 2
  and `column` 1. Equal scores go to the highest `version`, then to the smallest `id`. `metric` is a required filter of
  limits rules. With no matching rule, `column_limits`, `limits` and the defaults apply as before.
- **Validity.** `valid_from` and `valid_to` are inclusive. A rule with a bound never matches a period whose text is
  not a date, so a time-boxed rule cannot judge an undated period by accident. `limits = null` disables the
  judgment (`no_rule`).
- **Informational segments.** `informational_segments` lists segment values (`channel=pilot`: the canonical segment
  key) that are computed and stored with the status `informational`: never a color, never in a trend, persistence
  or alert, never counted by the gate. `controlled_segments` lists the segments that stay controlled and makes
  every other segment informational. The whole table is never informational. The most specific informational rule
  decides alone. Informational rows show their value on the dashboards, with empty limits.
- **Audit.** Every result row carries `rule_id` and `rule_version` (empty and `0` without a rule); an informational
  row carries the informational rule's. Changing a rule rewrites the window's results like any limits change.
- Stability rules use `absolute` limits only, like `limits`. A table created before the rule columns gains them
  through the `evolution` write option.

### Rules read from a Delta table

`rules: {table: catalog.schema.stability_rules}` reads the rules from a Delta table at run time, with the same
validation as an inline list; the run replaces the declaration's rules with them, so a changed row re-judges the window
like any rule change (the rules are part of the judgment fingerprint). The table is append-only data, so it is also the
audit trail:

| Column | Holds |
| --- | --- |
| `rule_id`, `version` | the rule's identity, the pair is unique |
| `body` | the rule mapping as JSON, the exact shape of a rules file entry |
| `author`, `created_at` | who appended the row and when |

For a repeated `(rule_id, version)` the latest `created_at` wins and every earlier row stays readable. A table that
cannot be read, or a row whose body is not JSON or is not a valid rule, fails the check naming it.
`bricksmith.monitor.stability.rulestable.rule_row(body, author=..., created_at=...)` builds a validated row to append.

See [decision 0021](../decisions/0021-limit-rules-selectors.md).

### Parameters kept as data

`settings: {table: catalog.schema.monitoring_settings}` keeps some parameters of the monitor in one append-only Delta
table that both monitors share, changed from the [monitoring workspace app](#the-monitoring-workspace-app) with four
eyes. A stability run reads it after the declaration and its rules: the `rule` rows (keyed by the rule id; a `null`
body removes the rule) replace or add rules, and the `persistence`, `owner` and `notify` rows replace those keys. The
body of every row has the exact shape of the declaration key, and it is validated with the run's own parser when it is
written, so a row the run would refuse is never stored.

| Column | Holds |
| --- | --- |
| `change_id` | the row's identity |
| `monitor`, `entity` | `stability` and the dataset (`catalog.schema.table`), or `model` and the model |
| `kind`, `key` | the parameter: `rule` (key: the rule id), `persistence`, `owner`, `notify` |
| `body` | the value as JSON |
| `effective_from` | the first date the run uses it (today or later) |
| `state`, `direction`, `refers_to` | `applied`, `proposed`, `approved` or `rejected`; `tighten` or `relax`; the proposal an approval or rejection decides |
| `author`, `reason`, `created_at` | who wrote the row, why and when |

A change is classified against the value in effect. It **tightens** only when that is provable: narrower bands, an
alert that opens sooner or closes later, more notifications, a higher criticality. It is stored `applied` and judges
from its `effective_from`. Anything else **relaxes**, including a first value with nothing in effect to compare with:
it is stored `proposed` and changes nothing until somebody other than its author appends an `approved` row (or a
`rejected` one closes it). The run folds the `applied` and `approved` rows, the latest per `(kind, key)` in effect on
the run's date (UTC). Nothing is updated in place, so the table is its own audit trail. A declared table that cannot
be read fails the check naming it.

Start the app with `--settings-table catalog.schema.monitoring_settings` to read and change it; the table is created
on the first change. See [changing parameters from the app](#changing-parameters-from-the-app) and
[decision 0025](../decisions/0025-monitoring-parameters-as-data.md).

## Tables

All tables are flat and typed. Reports only filter on scalar columns. `binnings.body` keeps the reference JSON,
which reports never use.

| Table | Key | Main columns |
|---|---|---|
| `stability_binnings` | dataset, version | config_fingerprint, fingerprint, period_column, fit_periods, fit_rows, columns, skipped, body, schema |
| `stability_profiles` | dataset, version, period, segment, column, bin | period_date, segment_label, bin_order, bin_label, count, weight, value_sum, value_sum_sq, share, baseline_share, contribution |
| `stability_results` | dataset, version, period, segment, column, metric | period_date, segment_label, value, current, baseline, status, status_rank, reason, green_limit, red_limit, direction, rows, baseline_rows, in_baseline, baseline_kind, baseline_label, trend_status, trend_expected, trend_deviation, trend_sigma, trend_lower, trend_upper, trend_model, drift_status, change_point_suggested, mark, mark_reason |
| `stability_alerts` | dataset, alert_id | version, kind, metric, column, segment, severity, severity_rank, state, opened_period, escalated_period, closed_period, last_period, last_status, last_value, flagged_periods, recurrence, message, upstream |
| `stability_marks` | dataset, mark_id | period, segment, column, metric, mark, reason, author, valid_until, created_at; appended by people, only read by runs |
| `stability_actions` | dataset, action_id | alert_id, action, resolution, reason, author, valid_until, created_at; appended by people, only read by runs |
| `stability_revisions` | dataset, version, period, segment, column, bin | only with `revision`: the profile columns of the first publication (count, weight, value_sum, value_sum_sq), run_id, published_at |
| `stability_results_history` | dataset, run_id, version, period, segment, column, metric | only with `history`: the judged columns of `stability_results`, run_id, judged_at, judgment_fingerprint, data_version; append-only |
| `stability_alert_events` | dataset, alert_id, event, run_id, action_id | only with `history`: period, severity, state, resolution, message, occurred_at; one row per alert transition |
| `stability_runs` | run_id, dataset | task_id, physical, version, latest_period, periods_profiled, status, gate, red, yellow, open_alerts, critical_alerts, message, judgment_fingerprint, started_at, finished_at, periods_reprocessed, schema, owner, domain, criticality, severity_score, upstream |

Table-level metrics use column `""`, and the whole population uses segment `""` (label `(all)`). Segment keys are
canonical text, `col=value,col2=value2`, with `(null)` for nulls. `period_date` is the first day the period
denotes when it can be read as a date.

## Dashboards

`bricksmith stability views --scope catalog.schema` prints the views to create next to the tables:

- `stability_latest`: results of the latest period of the latest version of each dataset;
- `stability_dataset_status`: worst status, red and yellow counts and row count per dataset and period;
- `stability_open_alerts`: alerts still open by their automatic state, with the latest human action and the
  `effective_state` it gives (`open`, `accepted` or `closed`);
- `stability_actions_latest`, `stability_alert_response` and `stability_response_summary`: the latest action per alert,
  and the days to the first action and to the closing of each alert;
- `stability_false_positive_rate`: closures typed `false_positive` against all closures, per rule;
- `stability_active_marks`: the period marks in force (not unmarked, not past `valid_until`);
- `stability_datasets`: the dataset dimension, one row per dataset: the owner, domain, criticality, severity score and
  upstream origin of the latest run (to filter by responsibility), the latest binning version and when it was fitted,
  the task and physical table of the last run, its status and gate, and the status, red and yellow counts, row count
  and open alerts of the latest period;
- `stability_series`: one row per series and period, ready to chart: `value`, the limits (`green_limit`,
  `red_limit`), the trend band (`trend_expected`, `trend_lower`, `trend_upper`), the `light` (`status`, or `no_rule`),
  the period `mark` and, when an alert was last seen on that series in that period, its `alert_id`, `severity`,
  `alert_state` and the latest human `action` and `resolution`;
- `stability_incidents`: the alerts grouped per dataset and opening period, with open and critical counts and the
  worst severity (an incident is derived from the alerts, never stored).

`views: true` in the declaration makes the run create or replace all of these in the stability scope after it
writes the tables (`CREATE OR REPLACE VIEW`, so a rerun is idempotent). It is off by default, and a view that fails
to create is reported in the run message but never fails the check. Without it, run the printed statements yourself.

### The AI/BI dashboard

`bricksmith stability dashboard [--scope catalog.schema] [--prefix stability_] [--output stability.lvdash.json]`
prints the definition of a Lakeview (AI/BI) dashboard over those views. It is generated from Python, so there is no
`.lvdash.json` to maintain; the file is only an export. Its five pages are:

- **Overview**: status, red, yellow and open alerts per dataset for the latest period, and red and yellow by period;
- **Series**: the value of one dataset, column and metric against its limits and trend band, with the judgments,
  marks and actions beside it;
- **PSI bins**: the share against the baseline share and the contribution of each bin to the PSI;
- **Alerts and actions**: the open-alerts queue with the latest action and the incidents;
- **Runs and cost**: runs, periods profiled and run status from `stability_runs`.

To deploy it with the project, reference the bundle resource in `databricks.yml` and set the variables per target:

```yaml
python:
  resources:
    - "bricksmith.monitor.stability.bundle:load_resources"
variables:
  dataset_catalog: {}
  dataset_schema: {}
  warehouse_id: {}
```

The dashboard queries unqualified view names and takes its catalog and schema from `dataset_catalog` and
`dataset_schema`, so the same definition deploys to every target. For other choices (a prefix, a key, a folder,
permissions), call `bricksmith.monitor.stability.bundle.stability_dashboard(...)` from a resource function of your own.
The Lakeview widget versions it uses are pinned in `bricksmith.monitor.stability.dashboard.LVDASH_VERSION`, covered by
a structural test; the format is validated by the workspace on deploy.

A BI model on these tables works as a star:

- **Facts.** `stability_results` (one row per metric judgment), `stability_profiles` (bin detail),
  `stability_alerts` and `stability_runs`; `stability_series` is the denormalized fact for series charts.
- **Dimensions.** Use `stability_datasets` for the dataset (it carries the task, physical table, last run and latest
  status) and derive the rest from the facts: period (`period`, `period_date`; relate it to a
  calendar on `period_date`), segment (`segment`, `segment_label`), column (`dataset`, `column`) and metric
  (`metric`, `direction`, `green_limit`, `red_limit`).
- **Relationships.** Results and profiles join on dataset, version, period, segment and column. Alerts join results
  on dataset, version, segment, column and metric, with `last_period` as the period.
- **Suggested measures.** Worst status (`max(status_rank)`), count of red and yellow results, open alerts by
  severity, PSI over time per column with `green_limit` and `red_limit` as reference lines, and the bin-share
  comparison of `share` against `baseline_share` with `contribution` explaining a PSI jump.

## Operate from the workspace

The verbs below run through the Statement Execution API on one declared SQL warehouse and the Jobs API, with the
explicit profile of `--profile` or `--env` (never `DEFAULT`). They need the `sdk` extra. Every value travels as a named
statement parameter; only the validated table names are part of the statement text. Pass `--warehouse` and `--scope`
(`catalog.schema` of the stability tables; `--prefix` when it is not `stability_`).

```bash
bricksmith --profile free stability status --warehouse <id> --scope main.monitoring
bricksmith --profile free stability series --warehouse <id> --scope main.monitoring --dataset sales --metric psi
bricksmith --profile free stability mark --warehouse <id> --scope main.monitoring --dataset sales \
  --period 2026-03 --mark excluded --reason "migration" --author ana
bricksmith --profile free stability marks --warehouse <id> --scope main.monitoring --dataset sales
bricksmith --profile free stability actions --warehouse <id> --scope main.monitoring --queue
bricksmith --profile free stability reprocess --job <job id> --periods 2026-01..2026-03 \
  --warehouse <id> --scope main.monitoring
```

- `status` lists the datasets, worst first, with the latest period, last run and open alerts (the `stability_datasets`
  view; create the views with `views: true`). `series` lists the points of a dataset's series with limits, trend band,
  light, mark and action (`stability_series`). `actions` lists the actions on alerts, or with `--queue` the open
  alerts with their latest action.
- `mark`, `unmark` and `action` with `--warehouse` append the same validated rows as their offline forms and write
  them; without it they keep printing the `INSERT` or updating a `--state` file. `marks` lists the marks in force.
- `reprocess --job` starts a run of the job with the job parameter `reprocess`; the job's runner task passes it on as
  the entrypoint option `--reprocess 2026-01..2026-03` (a list or ranges), which becomes `run_plan(reprocess=...)`.
  Without `--job` the command keeps its offline form.

### The serving tables

`serving: true` in the declaration makes the run end by replacing four small tables in the stability scope, each
selected from the views above (so their counts match the views by construction), after creating those views:

- `stability_serving_status`: one row per dataset, the columns of `stability_datasets`;
- `stability_serving_alerts`: the open alerts with their latest action, the columns of `stability_open_alerts` plus
  `metric`, `column`, `last_period`, `opened_period` and `last_value`;
- `stability_serving_series_index`: one row per series (dataset, version, segment, column, metric) with its point
  count, first and latest period and latest status, so a reader lists series without scanning them;
- `stability_serving_incidents`: the columns of `stability_incidents`.

Every row also carries `serving_version` (the contract version, bumped when a column set changes), `run_id` and
`served_at`; the column sets are `bricksmith.monitor.stability.serving.SERVING_COLUMNS`. The key is off by default and
does not change the binning fingerprint; a statement that fails is reported in the run message and never fails the
check. `Operations(..., serving=True)` and `bricksmith app --serving` read `status` and `alerts` from these tables and
add `incidents` and `series_index`.

### The monitoring workspace app

`bricksmith app` serves the monitoring workspace, a web app over those verbs and over the model monitoring
operations, and nothing else: an overview of datasets and models with their status, a detail page with the series
chart, its trend band and marks, the alert queue with its actions, the run history and, for datasets, the marks in
force, mark and unmark and a reprocess button. It needs the `app` extra (`pip install 'bricksmith[app]'`: FastAPI,
uvicorn and the SDK).

```bash
bricksmith --profile free app --warehouse <id> --scope main.monitoring --job <job id>
bricksmith --profile free app --warehouse <id> --scope main.monitoring --monitor stability
```

It binds `127.0.0.1:8765` (`--host`, `--port`), serves both monitors unless `--monitor` names one, and reads the
tables with the prefixes `stability_` and `model_monitoring_` (`--stability-prefix`, `--model-prefix`). It answers
only requests whose `Host` is the local address. A change is accepted only as `POST` with
`Content-Type: application/json`, and a browser `Origin` from another site is refused, so a page elsewhere cannot mark
a period. Every write appends the same row as the matching verb. The author of a decision is never a form field: it is
the `x-forwarded-email` identity, and an `author` sent in the body is ignored. A local run has no proxy, so start it
with `--author <name>` to sign its writes; without one a write is refused until a field names the author.

As a Databricks App, start it with `--on-behalf-of --allow-host <host the proxy forwards>`: it listens on
`DATABRICKS_APP_PORT`, reads the caller's token from `x-forwarded-access-token` on every request and builds the
workspace client from it, so Unity Catalog grants on the monitoring tables decide who can read, mark or act: a
statement the warehouse refuses for missing privileges is answered `403`. A write without `x-forwarded-email` is
refused `401`.

App roles sit on top of the grants. `--role-group <role>=<group>[,<group>]` (repeatable) maps workspace groups to
`viewer` (reads), `operator` (every write: actions, marks, reprocess) and `approver` (reserved for approvals); a
caller earns the highest role of their groups, read with their own token, and a caller below the needed role, or in no
mapped group, gets `403` naming the role. Without `--role-group` the role gate is off and the grants are the only
floor. Every write and every refusal logs one line on the `bricksmith.app.audit` logger (user, role, route, outcome).
Declaring the app as a bundle resource is not covered yet.

#### Caching the reads

The app keeps the answers of its reads in memory, so a click answered a few seconds ago costs no warehouse time. The
cache is per user: the key is the forwarded email, the monitor, the read and its query, so a user never receives
another user's rows, and a user the grants refuse is refused whatever is cached. Each entry is stamped with a cheap
data version (`version()` of the operations: the latest finished run, or serving stamp with `--serving`, and the
latest decision or mark), probed at most every `--cache-probe-seconds` (default 5) for each user and monitor. When the
version moves, the old answer is served once for up to `--cache-stale-seconds` (default 60) while it refreshes
(stale-while-revalidate); an entry also expires after five minutes. A decision or a mark drops exactly the cached
reads it can change (the entity's alerts and actions, or marks and series, the monitor's status and the overview), for
every user, so the page shows the write at once. The cache holds at most `--cache-size` reads (default 512, least
recently used first), and `--no-cache` turns it off.

A cached read carries an `ETag` (`304` for a matching `If-None-Match`) and `x-cache: hit|stale|miss`;
`GET /api/cache` reports hits, stale hits, misses, evictions and the hit rate.

#### Deciding from the app

The decision form writes the same action rows as the `act` verbs; it adds no kind of row:

- **ignore** is a `risk_accepted` with an end date. The date is pre-filled with the project default (7 days) and may
  be moved up to the project maximum (90 days); a missing date, a date before today or one past the maximum is
  refused. Set the window per project with `--ignore-days` and `--ignore-max-days` (at most 90); a plain
  `risk_accepted` sent to the API obeys the same window.
- **snooze** is a short `risk_accepted`, ending at most 3 days from today, whose reason starts with `snooze: `.
- **close** takes the typed resolution (`fixed`, `expected`, `new_normal`, `false_positive`) on stability alerts; model
  closures take none, as `model-monitoring act`.
- **analysis** records that someone is looking, with no date.

Tick several alerts in the queue to apply one decision to all of them (`POST /api/<monitor>/actions`, at most 200
targets): every target is validated and version-checked before the first row is appended, so one bad target writes
nothing. Every row is still signed by the forwarded identity.

Writes are idempotent and refuse stale versions. Each alert in the queue carries `seen`, the id of its latest
decision, and the page sends it back: a decision equal to the latest one is not appended again (a retried click is
one row), and a decision over one the user did not see is refused `409` with the newer row, which the page then shows.
Marks work the same way per selector (period, segment, column, metric).

Until the next run folds a decision, the queue shows it at once: decisions written after the latest finished run are
folded with the shared action rule on today's date and flagged `pending`. For model monitoring, the detail page offers
a replay preview (`GET /api/model/replay?name=<model>&as_of=<date>`: the alerts a run would rebuild from the stored
results, runs and decisions, writing nothing) and a rerun button that starts the `--job` run (`POST /api/model/rerun`),
which re-judges the models and folds the decisions; stability keeps its reprocess button.

#### Changing parameters from the app

With `--settings-table catalog.schema.monitoring_settings` the detail page shows the
[parameters kept as data](#parameters-kept-as-data) of the open dataset or model: the values in effect, the proposals
waiting for approval and the history. An `operator` changes one parameter: **Preview** (`POST /api/settings/preview`)
shows the value in effect, whether the change tightens or relaxes, the diff, and a replay of the stored results under
both values (the colors that change and the alerts it would open or close; `owner` and `notify` color nothing), writing
nothing. **Propose** (`POST /api/settings/propose`) appends the row: `applied` when it tightens, `proposed` when it
relaxes. An `approver` who is not the author approves or rejects a proposal (`POST /api/settings/approve`, `/reject`);
the author approving their own proposal is refused `403`. Like decisions, a change over a newer one than the preview
saw, or the approval of a proposal a newer change superseded, is refused `409`. Reads need only `SELECT` on the table;
`GET /api/settings?monitor=<monitor>&name=<entity>` returns the same lists. Without `--settings-table` the panel is
hidden and the routes answer `404`.

## Backtest a change

Changing limits, trend, baseline, rules or persistence re-judges the whole window on the next run and can fail the
gate. `bricksmith stability backtest` replays a candidate declaration over the stored profiles first: the judgment is
pure over them, so it reads no table and never writes (the stability tables, the state file and the store stay as
they were).

```bash
bricksmith stability backtest --config candidate.json --dataset sales --state stability-state.json --json
bricksmith stability backtest --config candidate.json --dataset sales --state stability-state.json \
  --periods 2026-01..2026-03 --noise 200 --seed 7
```

It mirrors a real run: the window is the last `max_periods` stored periods, the trend is seeded with the stored
values before it, the stored alerts are carried and the human actions are folded in. The report lists, per metric and
series, the red and yellow counts and open alerts before (stored) and after (replayed); every result whose color or
trend color would change; the alerts that would open or close; and the gate outcome per period (the candidate's gate
applied to both sides). `--json` prints it whole, so a configuration change can be reviewed in a PR; the command
exits 0 whatever the replay finds. Backtesting the current declaration reports zero differences, and tightening a
limit reports exactly the new reds the next real run produces. `--periods` narrows what is reported, not what is
replayed.

A change that alters the bins (`columns`, `exclude`, `fit_periods`, `inference`, `period`, a fixed baseline range)
needs a new fit: the report says `requires refit` and compares nothing, because the backtest never re-profiles.

`--noise RUNS` adds a synthetic-noise estimate: each trended series is replaced, `RUNS` times, by independent
Gaussian noise with its own length, mean and standard deviation, and the candidate trend check runs over it period by
period. The report gives the share of judged periods flagged (yellow or red) and red, per series and overall, from a
seeded generator (`--seed`), so a configuration can be sized against its false-alarm rate. The same replay is the
`bricksmith.monitor.stability.backtest` API over any `Store`.

## Outside a project

```bash
bricksmith stability check --config stability.json --data sales.csv --state stability-state.json
bricksmith --json stability check --config stability.json --table catalog.schema.sales   # exit 4 when the gate fails
```

`check(data, config, store, dataset=..., run_id=...)` in `bricksmith.monitor.stability` runs the same engine on row
lists or a Spark DataFrame. It returns the rows to write per table and the outcome. `MemoryStore` holds the history
in memory.

## Example

`examples/shared_schema/catalogs/demo/ml/stability.py` declares stability on `sales_monthly` with a fixed
January–March baseline and `fail_on: ["red"]`. `sales_report` reads it. Run with the parameter
`stability_drift=yes` to shift the last month: amount PSI and the `channel=app` volume turn red, `sales_monthly`
fails with `stability_gate`, and `sales_report` is blocked.

## Limits

- Fitting collects one small row per distinct value of each column. Above 100,000 distinct values, the Spark engine
  uses approximate percentiles instead.
- Computing results collects the stored profiles of the window and of the history its baseline reads, for the active
  binning version only: periods × segment values × columns × bins rows. The filters on version and period run in the
  storage read, so older periods and other versions are never collected. Open and closed alerts of the dataset and the
  runs of the active version are read as well. Keep `max_periods`, `max_segments` and the column list proportionate.
- Distribution results compare periods within one binning version. Changing the bin-relevant configuration fits a new
  version in the next run, which profiles and judges every period of the window at once (the first run of a version is
  not quiet, and the gate can fail in it). Column alerts of the previous version are marked `superseded`.
- The table-level metrics (`row_count`, `volume_change`, `weight_change`, `schema_change`) do not depend on bins, so
  their series continue across versions of the same period column: the baseline, the trend history and the alerts read
  the totals of the earlier versions too, including periods the table no longer holds, within the horizon of
  `max_periods` and the baseline's reach. A table-level alert keeps its `alert_id` through a refit instead of being
  superseded. Reading them collects, per earlier version, the profile rows of one column. A version fitted with another
  period column is left out.
- Revision reliability compares stored profiles, not rows: it says that a period changed and by how much, not which
  keys changed, and it does not read the Delta history of the table.
- The monitoring workspace app and the workspace verbs are covered with injected clients, and the deployed app is
  proven live on the free environment: an ignore, a mark and a reprocess made through the app are honored by the
  next run (see [evidence](../project/evidence/monitoring-app-free.md)). The page itself was not driven in a browser.
