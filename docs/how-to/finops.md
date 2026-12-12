---
type: how-to
title: "Project cost table and FinOps checks"
description: "How to declare a CostUsageTable that collects the workspace's billed usage at list price attributed to the project's jobs, warehouses or tags, and how to check it with the six FinOps rules, declare budgets, print the cost report and schedule the finops routine."
resource: "src/bricksmith/tasks/cost_usage.py, src/bricksmith/costs/collect.py, src/bricksmith/costs/attribution.py, src/bricksmith/costs/checks.py, src/bricksmith/costs/config.py, src/bricksmith/costs/report.py, src/bricksmith/costs/cli.py, src/bricksmith/costs/routine.py"
timestamp: "2026-12-12T03:30:00-03:00"
audience: both
authority: current
---

# Project cost table and FinOps checks

`CostUsageTable` is a built-in merge table that stores the billed usage of the workspace with each row attributed to a
resource the project declares. It reads `system.billing.usage` joined with the list prices through
`bricksmith.billing` (the same join the [portal Costs screen](costs.md) uses), so the money is the **list price**, never
an invoice.

## Declare it

`cost_usage` picks the kind. The kind fixes the schema, the merge keys and the primary key: do not declare them.

```python
from bricksmith.tasks import CostUsageTable


class ProjectCosts(CostUsageTable):
    cost_usage = "usage_daily"
    cost_days = 35
    cost_jobs = {"load_orders": "123456789"}
    cost_warehouses = {"reporting": "abcdef0123456789"}
    cost_tag_keys = ("project", "cost_center")


class WastedRuns(CostUsageTable):
    cost_usage = "wasted"
    cost_days = 35
```

| Attribute | Meaning |
|---|---|
| `cost_usage` | `usage_daily` (daily billed usage, attributed) or `wasted` (failed job runs and their cost) |
| `cost_days` | The window re-read on every run, default 35. Billing lags a run by hours, so late rows are merged, not duplicated |
| `cost_jobs` | `{declared key: job id}` of the project's jobs |
| `cost_warehouses` | `{declared key: SQL warehouse id}` of the project's warehouses |
| `cost_tag_keys` | Usage tag keys that attribute a row the declared resources do not |

Unknown or malformed options are refused when the task is declared.

## Read it

Each `usage_daily` row carries the date, SKU, unit, quantity, `list_cost`, `currency` and an `attribution`:

1. `job:<key>`: the row's job is one of `cost_jobs`.
2. `warehouse:<key>`: the row's warehouse is one of `cost_warehouses`.
3. `tag:<key>=<value>`: the row carries the first declared tag key that has a value.
4. `unattributed`: none of the above. Spend never disappears; it lands here.

A row with no list price keeps its `quantity`, has a null `list_cost` and `priced = false`. `unpriced_quantity` carries the part of the quantity with no price, so a partly priced row (a price window starting mid-day) keeps its priced `list_cost` and reports only the unpriced part to `costs report` and FO005. `effective_cost` is null:
the cost columns of `system.billing` are not confirmed yet. The `wasted` rows are runs that ended `FAILED`, `ERROR` or
`TIMED_OUT`, with the DBU and list cost they burned.

## Check it

`costs check` evaluates six rules over the rows and exits 4 when one **fails**. Every finding prints the value it measured
and the threshold it used, and every threshold is an option.

| Code | Rule | Default | Result |
|---|---|---|---|
| FO001 | Unattributed share of list cost in the window | at most 10% | fails above it; equal passes |
| FO002 | A day in the last `recent_days` (3) is above `median + k x 1.4826 x MAD` of the `baseline_days` (28) before it, per attribution, and above `min_amount` | `k = 4` | fails above the bound; equal passes. Fewer than `min_days` (14) of history is `unknown`, never `ok` |
| FO003 | Cost of failed runs over the cost of job usage | at most 5% | fails above it; `unknown` without wasted rows |
| FO004 | Budget: month to date over a limit, or the linear forecast over it | declared | month to date over fails; a forecast over alone is a warning |
| FO005 | Usage with no list price | none | fails on any unpriced quantity |
| FO006 | Attributions whose week-over-week cost grew most | top 5 | informational, never fails |

FO002 and FO006 look at **complete** days only: a day is complete once `billing_lag_days` (1) have passed. Money is
list price in the currency carrying the most of it; a second currency is reported apart and never added.

```bash
# from a file of usage_daily rows (.csv or .jsonl): no workspace
bricksmith costs check --rows usage.jsonl --wasted-rows wasted.jsonl

# or through one SQL warehouse of the explicit profile
bricksmith costs check --table analytics.ops.project_costs --warehouse <id> \
  --wasted-table analytics.ops.wasted --env free --json
```

`--table` defaults to `[costs] table`. Both sources give the same findings for the same rows.

## Declare thresholds and budgets

```toml
[costs]
table = "analytics.ops.project_costs"
wasted_table = "analytics.ops.wasted"
unattributed_max_share = 0.10
waste_max_share = 0.05
anomaly_k = 4
baseline_days = 28
recent_days = 3
min_days = 14
min_amount = 1.0
billing_lag_days = 1
window_days = 30
top = 5

[costs.budgets]
monthly_cost = 350.0            # the project
"job:load_orders" = 80.0        # one attribution
"warehouse:sales" = 120.0
```

`[ops.budgets] max_monthly_cost` is read as the project budget when `[costs.budgets] monthly_cost` is absent. The
forecast is month to date over the elapsed days times the days in the month, the same rule the [portal Costs
screen](costs.md) uses. An early-month forecast is noisy, so it is a warning and only a month to date over the limit
fails.

## Print the report

```bash
bricksmith costs report --window 30d --by attribution --rows usage.jsonl
bricksmith costs report --by day --table analytics.ops.project_costs --warehouse <id> --json
bricksmith costs report --window 30d --rows usage.jsonl --html costs.html
```

`--by` is `attribution`, `sku` or `day`. `--json` prints the stable sorted form. `--html` writes one self-contained
file (inline CSS and SVG, no script) through the [report builder](html-reports.md), with the cost columns registered as
`internal`. Usage with no list price is counted apart as `unpriced`.

## Schedule it

The `finops` routine runs the check, records the result in the routine ledger and, with `routine run --notify`, sends
its findings through the alert notifier.

```toml
[routines.finops]
every = "1d"
severity = "warning"
options = { rows = "usage.jsonl", wasted_rows = "wasted.jsonl" }   # or { warehouse = "<id>" } with [costs] table
```

| Result | When |
|---|---|
| `failed` | a rule fails (FO001, FO002, FO003, FO004 over the limit, FO005) |
| `attention` | only warnings, an unknown rule such as FO002 without enough history, or FO006 report |
| `unknown` | the table cannot be read, or has no rows |
| `ok` | every rule passed |

Reading the table needs the `warehouse` option, `[costs] table` and an explicit profile (`routine run --env ...`).

## Limits

- The task reads `system.billing` and `system.lakeflow`, so the run's identity needs access to them. The Free Edition
  profile used for the proof reported `system.billing.usage` as unreadable, so the live proof is recorded as
  unsupported there; see the [evidence](../project/evidence/cost-usage-free.md).
- Resources come from the ids you declare, not from the bundle.
