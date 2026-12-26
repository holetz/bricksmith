---
type: how-to
title: "Costs in the portal"
description: "How to read the portal's Costs screen: DBU spend and list-price money of the project's jobs from the billing system tables, the failed runs that wasted spend, the monthly budget with forecast, and the cost of the portal's own reads."
resource: "src/bricksmith/portal/costs.py, src/bricksmith/portal/panels/costs.py, src/bricksmith/ops/budgets.py"
timestamp: "2026-12-05T19:00:00-03:00"
audience: both
authority: current
---

# Costs in the portal

The **Costs** panel (engineering section) answers "what do the project's jobs cost, which ones drive it, what did
failed runs waste and are we on budget". It follows the [project portal](portal.md) contract: the screen shows its data
source and the equivalent command, and every state is a word with a symbol.

## What it needs

- An explicit Databricks profile and a SQL warehouse: `[portal] profile` and `[portal] warehouse` in
  `bricksmith.toml`, or `--profile` and `--warehouse`. Without either the panel is `unknown` and says which is missing.
- `databricks-sdk` (the `portal` extra) and access to the `system.billing` and `system.lakeflow` schemas.
- The project's jobs are the bundle's (`bundle.name` in `databricks.yml`); without a name, every job the profile sees,
  capped at 50. Every statement is filtered to those job ids, and values travel as named parameters.

## What it shows

- **Key figures** of the chosen window (7, 30 or 92 days): DBU, money, failed runs and what they spent. A figure with
  no billed usage behind it is left out.
- **Spend per day** (chart and table) and **top consumers** (the 20 costliest priced jobs, then up to 10 unpriced
  ones by DBU: DBU, money, share and failed runs' cost).
  The chart holds every day of the window, as the billing table dates them (UTC): a day with no usage billed is an empty
  place, and its words for a screen reader say how many there are. The table holds the days with usage. A job with usage
  and no price in the shown currency (also one priced only in another) never takes the place of a priced one: the table
  keeps the two apart under their own headings, and each heading says how many jobs of its part are not shown.
- **Failed runs**: runs whose result was `FAILED`, `ERROR` or `TIMED_OUT`, with the DBU and money they burned. The latest 50 are
  read, one line per run whatever the number of currencies it was billed in; past that the count reads `at least 50`, each job's failed runs' cost reads `at least`, and a job with none among
  those read shows `not known`.
- **Budget**: month to date against the limits you declare, a linear forecast for the month and the burn-down.
- **Cost of these reads**: the statements this portal issued and the warehouse's own DBU in the window.

A figure that leaves something out says so where it is read. Past 50 jobs, only 50 are read: every total, the chart and
the budget month read `at least`, in the screen and in the panel's summary. No budget reads as within its limit then, nor
a money budget over usage that is unpriced or in another currency: it reads `not known`, and the panel is `unknown`
unless a limit is already over or forecast to be. A cut list of failed runs (more than 50) reads `at least` too. The failed
runs' share of the cost and the top consumers' share column appear only when both sides are whole: the list of failed
runs is not cut, and no usage is unpriced or in another currency. Runs with no billed usage read `not billed`. Every money
cell follows one rule, for a day, a job, a job's failed runs, a run, the totals, the warehouse line and the panel's summary:
usage with no list price reads `no list price` (or `priced in` the other currency), never zero; usage priced only in part
reads `at least`. The warehouse line shows the currency that carries the most money and lists the others. A money budget
whose month has usage with nothing priced in the shown currency is not measured. The spend
of failed runs is shown in DBU when none of them has a price. A result is read whole, in as many chunks as the
warehouse splits it into; when it is truncated or a chunk cannot be read, the panel shows no figure and says why.

A refresh that fails after a good read keeps the figures and says they may be out of date.

Money is the **list price** (`system.billing.list_prices`) of each DBU, never an invoice. A usage row without a list
price counts its DBU and is flagged as unpriced; a second currency is shown apart and never added. Billing lags a run
by hours, so recent figures can still grow.

An overview is cached for five minutes per window so the tray's polling does not keep a warehouse running; **Read
again** reads past the cache. The summary is `attention` while month to date is over a declared budget or the forecast
exceeds it, and that alert is also one item of the inbox. A money limit with nothing priced to compare reads `not
measured` and the panel is `unknown`, while a DBU limit keeps its own answer. When no job of the project is found, the
summary says that nothing was read.

Every statement the screen issues is bounded to 120 seconds: past that the portal cancels it on the warehouse and the
panel is `unknown` with `billing query timed out after 120 s (cancelled); narrow the window or try again`. Pick a
shorter window, or read again once the warehouse is warm. In your own code, `SqlRunner(client, warehouse_id,
timeout_seconds=120)` gives any statement the same bound, the reading of its result included: a later chunk
that arrives after the limit is refused, while a result of one chunk that arrives late is still returned. Without
`timeout_seconds` it is unbounded, as before. `run` returns every row or raises, never a part: to read only some rows,
write a `LIMIT` in your statement and say that the figure is a part.

## One join, one set of table names

Every statement that prices usage, the portal's Costs screen and the Genie usage and cost tables, is built from
`bricksmith.billing`. `priced_usage()` renders the single join of `system.billing.usage` with
`system.billing.list_prices` (matching SKU, cloud, usage unit and the price-validity interval, with the price cast to
`DOUBLE`), so the two never show different money for the same warehouse and day. The table names are constants in
`bricksmith.billing.tables`; a test refuses any other module that spells a `system.billing.` or `system.lakeflow.`
table. A SKU priced in more than one unit now matches only the price of its own unit, so the portal's figures can
differ from earlier ones for such a SKU; the unpriced DBU stays visible.

A missing table is reported, never raised blindly. `bricksmith.billing.probe(runner, table)` runs `SELECT 1 FROM
<table> LIMIT 0` once per runner and answers `available`, `unavailable` (the error names a missing table or schema) or
`unknown` (a permission refusal or any other error, with its reason). The Genie `agent_cost` table with
`usage_sql_cost = "attributed"` probes the Beta `system.billing.attributed_cost` first: when it is `unavailable` the
duration-share estimate is used and the reason is logged.

## Declare a budget

```toml
[ops.budgets]
max_monthly_dbus = 1200
max_monthly_cost = 350.0   # list-price currency of the billing tables
```

Both are optional positive numbers. The forecast is month to date divided by the elapsed days (today counts), times the
days in the month; a limit is `over` when month to date exceeds it and `forecast` when only the forecast does. These
keys are read by the Costs screen; `bricksmith ops explain` and the runner ignore them. `max_monthly_cost` is also the
project budget of [`bricksmith costs check`](finops.md) when `[costs.budgets] monthly_cost` is absent, so a scheduled
check can fail on it.

## Declare a run cost ceiling

```toml
[ops.budgets]
max_run_cost = 40.0            # ceiling for the measured cost of one run, list-price currency
run_cost_alert_factor = 1.5    # alert above this factor of a declared estimate (greater than 1, default 1.5)
```

`bricksmith.ops.run_cost.check_run_cost(measured, budgets, estimate=...)` returns the alerts for a run: a critical
`run_cost_ceiling` alert when `measured` is above `max_run_cost`, and a warning `run_cost_over_estimate` alert when an
estimate is given and `measured` is above `estimate * run_cost_alert_factor`. The measured cost comes from the caller,
for example the usage provider below; the check never queries billing. Send the alerts through the notifier of
[operations](operations.md).

The run loop enforces the ceiling. `run_plan(..., cost_ceiling=..., measured_cost=...)` takes the ceiling and a
callable returning the run's cost so far; once the measured cost exceeds the ceiling no task starts, the pending tasks
end `not-run` with the reason `cost ceiling of N reached`, and the `run_cost_ceiling` alert is delivered through the
run's `notifier` when one is set. A ceiling without a measure, or one that is not positive, is refused before the run
starts. On the command line, `run apply --rate PER_HOUR` reads `max_run_cost` and measures the cost as elapsed time
times the rate, counted from the start of the invocation: a `--period` range spends one ceiling across all its plans, not
one per plan. A ceiling that is NaN, or a measure that returns NaN, fails closed (refused, or the run stops); see [jobs and runs](jobs-and-runs.md#stop-a-run-on-its-cost-ceiling).

The queue worker enforces it too. `run_worker(..., cost_ceiling=..., measured_cost=..., notifier=...)` checks the measured
cost before each claim; once it exceeds the ceiling the worker claims nothing more, delivers the `run_cost_ceiling` alert
through `notifier` when one is set, and returns with `WorkerSummary.stopped` set to `cost ceiling of N reached`. The rows
stay unfinished, so a restart without the ceiling (or under a higher one) continues the run, and a task already running is
not interrupted. A ceiling that is not positive, or one without a measure, is refused before any claim; a ceiling the
caller declares but gives no measure for protects nothing, so pass the measure (for example elapsed time times a rate).
Each worker of a shared queue measures with the callable it is given, so a run's total can pass the ceiling by one task per
worker; give every worker a measure that reads a queue-wide total when that matters.

## Use the usage provider in a run report

`SystemTablesUsageProvider` implements the `UsageProvider` protocol of [operations](operations.md): a task's usage is
the DBU of the project's job named like the task, or nothing. Databricks lets jobs share a name: their DBU is added up,
the answer carries `jobs`, how many have that name, and the text form of the run report says so in words. A read that
fails raises; an older answer is not given in its place.

```python
from bricksmith.monitor.stability.sql import SqlRunner
from bricksmith.portal.costs import CostSource, SystemTablesUsageProvider
from bricksmith.ops.budgets import load_ops_config

source = CostSource(SqlRunner(workspace, warehouse_id), warehouse=warehouse_id, budgets=load_ops_config(".").budgets)
usage = SystemTablesUsageProvider(source, lambda: [(job_id, "load_orders")])
print(usage.usage("load_orders"))  # {"value": 34.0, "unit": "DBU", "source": "system.billing.usage"}
```

To keep the billed usage as a table of your project, attributed to the jobs, warehouses and tags you declare, see the
[project cost table](finops.md).
